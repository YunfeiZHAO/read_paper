import Foundation
import Security

/// Launches and supervises the Python server (server_main.py) as a child process.
///
/// Contract (docs/macos-app-plan.md): we pass READPAPER_DESKTOP=1, a random per-launch token,
/// a preferred PORT and our pid; the server prints `READPAPER_READY <port>` once listening and
/// exits on its own if we die.
@MainActor
final class ServerController {
    enum State: Equatable {
        case idle, starting, ready(port: Int), failed(String)
    }

    private static let portDefaultsKey = "serverPort"
    private static let readyPrefix = "READPAPER_READY "
    private static let startupTimeout: TimeInterval = 120  // first `uv run` may sync the venv

    let token: String = ServerController.makeToken()
    private(set) var state: State = .idle
    var onReady: ((Int) -> Void)?
    var onFailure: ((String) -> Void)?

    private var process: Process?
    private var stopping = false
    private var logHandle: FileHandle?
    private var lineBuffer = Data()
    private var startupTimer: Timer?
    private var shellPath: String?

    var port: Int? {
        if case .ready(let port) = state { return port }
        return nil
    }

    var baseURL: URL? { port.map { URL(string: "http://127.0.0.1:\($0)")! } }

    /// Resolve PATH (slow: spawns a login shell) off the main thread, then launch.
    func start() {
        guard state != .starting else { return }
        state = .starting
        if let shellPath {
            launch(path: shellPath)
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            let path = ShellEnvironment.resolvedPath()
            DispatchQueue.main.async {
                self.shellPath = path
                self.launch(path: path)
            }
        }
    }

    func restart() {
        stop()
        state = .idle
        start()
    }

    /// Ask the server to exit (SIGTERM), escalating to SIGKILL after 3s.
    func stop() {
        stopping = true
        startupTimer?.invalidate()
        guard let process, process.isRunning else { return }
        process.terminate()
        let deadline = Date().addingTimeInterval(3)
        while process.isRunning && Date() < deadline { usleep(50_000) }
        if process.isRunning { kill(process.processIdentifier, SIGKILL) }
        self.process = nil
    }

    /// PATH for the server and the AI tools it spawns: bundled helpers (uv) first, then the user's.
    var serverPath: String {
        [AppPaths.bundledBin.path, shellPath ?? ShellEnvironment.resolvedPath()].joined(separator: ":")
    }

    // MARK: - Launch

    private func launch(path: String) {
        AppPaths.ensureDirectories()
        stopping = false
        lineBuffer.removeAll()

        let process = Process()
        if let repo = AppPaths.devRepository {
            // Development: run straight from the repo with uv (picked up from the user's PATH).
            process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            process.arguments = ["uv", "run", "--project", repo.path, "python", repo.appendingPathComponent("server_main.py").path]
            process.currentDirectoryURL = repo
        } else {
            process.executableURL = AppPaths.bundledServer
            process.currentDirectoryURL = AppPaths.dataDirectory
        }

        var env = ProcessInfo.processInfo.environment
        env["PATH"] = [AppPaths.bundledBin.path, path].joined(separator: ":")
        env["READPAPER_DESKTOP"] = "1"
        env["READPAPER_DESKTOP_TOKEN"] = token
        env["READPAPER_PARENT_PID"] = String(getpid())
        env["PORT"] = String(UserDefaults.standard.integer(forKey: Self.portDefaultsKey))
        env["QA_DATA_DIR"] = AppPaths.dataDirectory.path
        env["READPAPER_TOOLS_VENV"] = AppPaths.toolsVenv.path
        env["PYTHONUNBUFFERED"] = "1"
        // Encrypts the Google token and API keys at rest; kept in the Keychain, not on disk.
        if let key = Keychain.secretKey() { env["READPAPER_SECRET_KEY"] = key }
        // Google Drive sync: the OAuth "Desktop app" client baked in at build time (build.sh),
        // unless the environment / .env already provides one.
        for (plistKey, envKey) in [("ReadPaperGoogleClientID", "GOOGLE_OAUTH_CLIENT_ID"),
                                   ("ReadPaperGoogleClientSecret", "GOOGLE_OAUTH_CLIENT_SECRET")] {
            if env[envKey] == nil,
               let value = Bundle.main.object(forInfoDictionaryKey: plistKey) as? String, !value.isEmpty {
                env[envKey] = value
            }
        }
        env.removeValue(forKey: "AUTH_USERS")  // desktop mode has its own auth
        process.environment = env

        let logHandle = openLog()
        self.logHandle = logHandle
        let stdout = Pipe()
        process.standardOutput = stdout
        process.standardError = logHandle ?? FileHandle.nullDevice
        process.standardInput = FileHandle.nullDevice

        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async { self?.consume(chunk) }
        }
        process.terminationHandler = { [weak self] proc in
            let code = proc.terminationStatus
            let pid = proc.processIdentifier
            DispatchQueue.main.async { self?.processExited(pid: pid, code: code) }
        }

        do {
            try process.run()
        } catch {
            fail("Could not start the server: \(error.localizedDescription)")
            return
        }
        self.process = process
        startupTimer = Timer.scheduledTimer(withTimeInterval: Self.startupTimeout, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.state == .starting else { return }
                self.stop()
                self.fail("The server did not become ready within \(Int(Self.startupTimeout)) seconds.")
            }
        }
    }

    private func consume(_ chunk: Data) {
        logHandle?.write(chunk)
        lineBuffer.append(chunk)
        while let newline = lineBuffer.firstIndex(of: UInt8(ascii: "\n")) {
            let lineData = lineBuffer[lineBuffer.startIndex..<newline]
            lineBuffer.removeSubrange(lineBuffer.startIndex...newline)
            guard let line = String(data: lineData, encoding: .utf8)?.trimmingCharacters(in: .whitespaces),
                  line.hasPrefix(Self.readyPrefix),
                  let port = Int(line.dropFirst(Self.readyPrefix.count)) else { continue }
            serverBecameReady(port: port)
        }
    }

    private func serverBecameReady(port: Int) {
        startupTimer?.invalidate()
        // Persist the port so the web origin — and with it the page's localStorage — is stable.
        UserDefaults.standard.set(port, forKey: Self.portDefaultsKey)
        state = .ready(port: port)
        onReady?(port)
    }

    private func processExited(pid: Int32, code: Int32) {
        // Ignore a previous server instance exiting after a restart already launched a new one.
        guard let current = process, current.processIdentifier == pid else { return }
        process = nil
        startupTimer?.invalidate()
        if stopping { return }
        fail("The Read Paper server stopped unexpectedly (exit code \(code)).")
    }

    private func fail(_ message: String) {
        state = .failed(message)
        onFailure?(message)
    }

    private func openLog() -> FileHandle? {
        let url = AppPaths.serverLog
        if !FileManager.default.fileExists(atPath: url.path) {
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        // Keep the log from growing forever: start fresh past 5 MB.
        if let size = try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int, size > 5_000_000 {
            try? Data().write(to: url)
        }
        guard let handle = try? FileHandle(forWritingTo: url) else { return nil }
        handle.seekToEndOfFile()
        let banner = "\n=== Read Paper server starting \(ISO8601DateFormatter().string(from: Date())) ===\n"
        handle.write(Data(banner.utf8))
        return handle
    }

    private static func makeToken() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        precondition(status == errSecSuccess, "SecRandomCopyBytes failed")
        return bytes.map { String(format: "%02x", $0) }.joined()
    }
}
