import Foundation

/// Apps launched from Finder/Dock get launchd's minimal PATH (/usr/bin:/bin:/usr/sbin:/sbin),
/// so `claude`, Homebrew tools, and ~/.local/bin would be invisible to the AI's shell tools.
/// Resolve the user's real login-shell PATH once at launch.
enum ShellEnvironment {
    private static let startMarker = "__READPAPER_PATH_START__"
    private static let endMarker = "__READPAPER_PATH_END__"

    static func resolvedPath() -> String {
        var parts: [String] = []
        if let shellPath = loginShellPath() {
            parts.append(contentsOf: shellPath.split(separator: ":").map(String.init))
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let fallbacks = [
            "\(home)/.local/bin", "\(home)/.claude/local", "/opt/homebrew/bin", "/opt/homebrew/sbin",
            "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin",
        ]
        parts.append(contentsOf: fallbacks)
        var seen = Set<String>()
        return parts.filter { !$0.isEmpty && seen.insert($0).inserted }.joined(separator: ":")
    }

    /// Run the user's shell as an interactive login shell (so .zprofile *and* .zshrc apply) and
    /// read $PATH between markers, ignoring anything the rc files print. Gives up after 5s.
    private static func loginShellPath() -> String? {
        let shell = ProcessInfo.processInfo.environment["SHELL"].flatMap { $0.isEmpty ? nil : $0 } ?? "/bin/zsh"
        let process = Process()
        process.executableURL = URL(fileURLWithPath: shell)
        process.arguments = ["-l", "-i", "-c", "printf '%s%s%s' '\(startMarker)' \"$PATH\" '\(endMarker)'"]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        process.standardInput = FileHandle.nullDevice
        do { try process.run() } catch { return nil }

        // Drain stdout concurrently so chatty rc files can't fill the pipe and block the shell.
        var data = Data()
        let reader = DispatchGroup()
        reader.enter()
        DispatchQueue.global().async {
            data = output.fileHandleForReading.readDataToEndOfFile()
            reader.leave()
        }
        let deadline = Date().addingTimeInterval(5)
        while process.isRunning && Date() < deadline { usleep(20_000) }
        if process.isRunning {
            process.terminate()
            return nil
        }
        guard reader.wait(timeout: .now() + 1) == .success else { return nil }
        guard let text = String(data: data, encoding: .utf8),
              let start = text.range(of: startMarker),
              let end = text.range(of: endMarker, range: start.upperBound..<text.endIndex) else { return nil }
        let path = String(text[start.upperBound..<end.lowerBound])
        return path.isEmpty ? nil : path
    }
}
