import AppKit
import CryptoKit

/// Creates and maintains the Python venv the AI's shell tools use
/// (`Application Support/ReadPaper/venv`), with the packages from pyproject's `[tools]` extra.
///
/// Runs in the background on first launch and whenever the bundled requirements change (tracked
/// by a hash stamp in the venv). The app stays usable meanwhile: the server checks for the venv
/// on every AI run, so tools pick it up as soon as it exists — no restart needed.
@MainActor
final class ToolsSetup {
    private let stampName = ".readpaper-tools.sha256"
    private var panel: NSPanel?
    private var running = false
    /// PATH used to find `uv` in development builds (release builds bundle it).
    var searchPath: () -> String = { ShellEnvironment.resolvedPath() }
    var presentingWindow: () -> NSWindow? = { nil }

    private var venv: URL { AppPaths.toolsVenv }
    private var stamp: URL { venv.appendingPathComponent(stampName) }

    /// Install or update if needed. `force` reinstalls even when the stamp matches.
    func ensureInstalled(force: Bool = false) {
        guard !running else { return }
        guard let requirements = try? Data(contentsOf: AppPaths.toolsRequirements) else { return }
        let digest = SHA256.hash(data: requirements).map { String(format: "%02x", $0) }.joined()
        let python = venv.appendingPathComponent("bin/python")
        if !force,
           FileManager.default.isExecutableFile(atPath: python.path),
           (try? String(contentsOf: stamp, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) == digest {
            return
        }
        guard let uv = findUV() else {
            report(failure: "`uv` was not found. Install it (https://docs.astral.sh/uv/) or use a release build, which bundles it.")
            return
        }

        running = true
        showPanel()
        let venv = self.venv
        let stamp = self.stamp
        let requirementsURL = AppPaths.toolsRequirements
        DispatchQueue.global(qos: .utility).async {
            let result = Self.install(uv: uv, venv: venv, requirements: requirementsURL)
            if result == nil { try? digest.write(to: stamp, atomically: true, encoding: .utf8) }
            DispatchQueue.main.async {
                self.running = false
                self.hidePanel()
                if let error = result { self.report(failure: error) }
            }
        }
    }

    private func findUV() -> URL? {
        let bundled = AppPaths.bundledBin.appendingPathComponent("uv")
        if FileManager.default.isExecutableFile(atPath: bundled.path) { return bundled }
        for dir in searchPath().split(separator: ":") {
            let candidate = URL(fileURLWithPath: String(dir)).appendingPathComponent("uv")
            if FileManager.default.isExecutableFile(atPath: candidate.path) { return candidate }
        }
        return nil
    }

    /// Returns nil on success, or an error message. Runs off the main thread.
    nonisolated private static func install(uv: URL, venv: URL, requirements: URL) -> String? {
        AppPaths.ensureDirectories()
        let log = AppPaths.toolsLog
        FileManager.default.createFile(atPath: log.path, contents: nil)  // fresh log per attempt
        guard let logHandle = try? FileHandle(forWritingTo: log) else { return "cannot write \(log.path)" }
        defer { try? logHandle.close() }

        let steps: [[String]] = [
            // uv downloads a standalone CPython if no suitable one is installed (network, once).
            ["venv", "--python", "3.12", "--allow-existing", venv.path],
            ["pip", "install", "--python", venv.appendingPathComponent("bin/python").path, "-r", requirements.path],
        ]
        for args in steps {
            logHandle.write(Data("$ uv \(args.joined(separator: " "))\n".utf8))
            let process = Process()
            process.executableURL = uv
            process.arguments = args
            process.standardOutput = logHandle
            process.standardError = logHandle
            process.standardInput = FileHandle.nullDevice
            var env = ProcessInfo.processInfo.environment
            env.removeValue(forKey: "VIRTUAL_ENV")
            process.environment = env
            do { try process.run() } catch { return "could not run uv: \(error.localizedDescription)" }
            process.waitUntilExit()
            if process.terminationStatus != 0 {
                let tail = (try? String(contentsOf: log, encoding: .utf8))?.suffix(1500) ?? ""
                return "uv \(args[0]) failed (exit \(process.terminationStatus)).\n\n\(tail)"
            }
        }
        return nil
    }

    // MARK: - UI

    private func showPanel() {
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 380, height: 92),
            styleMask: [.titled, .utilityWindow, .hudWindow],
            backing: .buffered,
            defer: false
        )
        panel.title = "Setting up Python tools"
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false

        let label = NSTextField(wrappingLabelWithString:
            "Installing PDF tools for the AI (first launch only). You can keep reading meanwhile.")
        let spinner = NSProgressIndicator()
        spinner.style = .bar
        spinner.isIndeterminate = true
        spinner.startAnimation(nil)
        let stack = NSStackView(views: [label, spinner])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 16, bottom: 14, right: 16)
        spinner.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -32).isActive = true
        panel.contentView = stack

        if let window = presentingWindow() {
            let frame = window.frame
            panel.setFrameTopLeftPoint(NSPoint(x: frame.maxX - 400, y: frame.maxY - 40))
        } else {
            panel.center()
        }
        panel.orderFront(nil)
        self.panel = panel
    }

    private func hidePanel() {
        panel?.close()
        panel = nil
    }

    private func report(failure message: String) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Python tools could not be installed"
        alert.informativeText = "The app works, but the AI's shell commands won't have PDF libraries.\n\n\(message)"
        alert.addButton(withTitle: "Retry")
        alert.addButton(withTitle: "Show Log")
        alert.addButton(withTitle: "Later")
        let handle: (NSApplication.ModalResponse) -> Void = { response in
            if response == .alertFirstButtonReturn { self.ensureInstalled(force: true) }
            if response == .alertSecondButtonReturn { NSWorkspace.shared.open(AppPaths.toolsLog) }
        }
        if let window = presentingWindow() {
            alert.beginSheetModal(for: window, completionHandler: handle)
        } else {
            handle(alert.runModal())
        }
    }
}
