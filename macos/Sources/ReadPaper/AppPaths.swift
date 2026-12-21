import Foundation

/// Where the app keeps its data, logs, and bundled resources.
enum AppPaths {
    /// Development builds (run from the repo) keep their data apart from the real app's.
    static var appName: String { devRepository == nil ? "ReadPaper" : "ReadPaper Dev" }

    /// SQLite DB, uploads, notes, AI workspace, tool venv. Override with
    /// `defaults write <bundle-id> dataDirectory /some/path`.
    static var dataDirectory: URL {
        if let custom = UserDefaults.standard.string(forKey: "dataDirectory"), !custom.isEmpty {
            return URL(fileURLWithPath: (custom as NSString).expandingTildeInPath, isDirectory: true)
        }
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent(appName, isDirectory: true)
    }

    static var logsDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/\(appName)", isDirectory: true)
    }

    static var serverLog: URL { logsDirectory.appendingPathComponent("server.log") }
    static var toolsLog: URL { logsDirectory.appendingPathComponent("tools-setup.log") }
    static var toolsVenv: URL { dataDirectory.appendingPathComponent("venv", isDirectory: true) }

    static var resources: URL { Bundle.main.resourceURL ?? Bundle.main.bundleURL }

    /// Frozen server shipped inside the bundle (release builds).
    static var bundledServer: URL {
        resources.appendingPathComponent("server/readpaper-server")
    }

    /// Bundled helper binaries (uv). Prepended to the server's PATH.
    static var bundledBin: URL { resources.appendingPathComponent("bin", isDirectory: true) }

    static var toolsRequirements: URL { resources.appendingPathComponent("tools-requirements.txt") }

    /// Development builds record the repo path in Info.plist and run the server from source.
    static var devRepository: URL? {
        guard let path = Bundle.main.object(forInfoDictionaryKey: "ReadPaperDevRepository") as? String,
              !path.isEmpty else { return nil }
        return URL(fileURLWithPath: path, isDirectory: true)
    }

    static func ensureDirectories() {
        for dir in [dataDirectory, logsDirectory] {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        }
    }
}
