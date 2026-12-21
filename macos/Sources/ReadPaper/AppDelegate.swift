import AppKit
import WebKit

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let server = ServerController()
    private let bridge = NativeBridge()
    private lazy var webViewController = WebViewController(bridge: bridge)
    private lazy var importer = PDFImporter(server: server, webViewController: webViewController)
    private let toolsSetup = ToolsSetup()
    private var window: NSWindow!
    /// Files opened via Finder / Dock before the server was ready.
    private var pendingOpens: [URL] = []
    private var lastActivationSync = Date.distantPast

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.mainMenu = MainMenu.build(target: self)
        makeWindow()

        server.onReady = { [weak self] port in self?.serverReady(port: port) }
        server.onFailure = { [weak self] message in self?.serverFailed(message) }
        toolsSetup.searchPath = { [weak self] in self?.server.serverPath ?? ShellEnvironment.resolvedPath() }
        toolsSetup.presentingWindow = { [weak self] in self?.window }
        webViewController.showStatus(title: "Starting Read Paper…")
        server.start()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { window.makeKeyAndOrderFront(nil) }
        return true
    }

    /// Coming back to the app is when another device's changes are most likely waiting.
    func applicationDidBecomeActive(_ notification: Notification) {
        guard server.port != nil, Date().timeIntervalSince(lastActivationSync) > 30 else { return }
        lastActivationSync = Date()
        webViewController.webView.evaluateJavaScript("window.readpaperSyncNow && window.readpaperSyncNow()")
    }

    func applicationWillTerminate(_ notification: Notification) {
        server.stop()
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        window?.makeKeyAndOrderFront(nil)
        if server.port == nil {
            pendingOpens.append(contentsOf: urls)
        } else {
            importer.importFiles(urls)
        }
    }

    // MARK: - Window

    private func makeWindow() {
        window = NSWindow(contentViewController: webViewController)
        window.title = "Read Paper"
        window.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        window.titlebarAppearsTransparent = false
        window.minSize = NSSize(width: 900, height: 600)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.setContentSize(NSSize(width: 1360, height: 900))
        window.center()
        window.setFrameAutosaveName("ReadPaperMainWindow")
        window.makeKeyAndOrderFront(nil)
    }

    // MARK: - Server lifecycle

    private func serverReady(port: Int) {
        let origin = URL(string: "http://127.0.0.1:\(port)")!
        webViewController.appOrigin = origin
        var components = URLComponents(url: origin.appendingPathComponent("desktop/bootstrap"), resolvingAgainstBaseURL: false)!
        components.queryItems = [URLQueryItem(name: "token", value: server.token)]
        webViewController.load(components.url!)
        toolsSetup.ensureInstalled()  // no-op when the venv is current
        if !pendingOpens.isEmpty {
            let urls = pendingOpens
            pendingOpens.removeAll()
            // Give the page a moment to boot so its refresh hook exists.
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { self.importer.importFiles(urls) }
        }
    }

    private func serverFailed(_ message: String) {
        webViewController.appOrigin = nil
        webViewController.showStatus(title: "Read Paper could not start", detail: message, spinner: false)
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "The Read Paper server is not running"
        alert.informativeText = "\(message)\n\nDetails are in the server log."
        alert.addButton(withTitle: "Restart Server")
        alert.addButton(withTitle: "Show Server Log")
        alert.addButton(withTitle: "Quit")
        alert.beginSheetModal(for: window) { response in
            switch response {
            case .alertFirstButtonReturn: self.restartServer(nil)
            case .alertSecondButtonReturn: self.showServerLog(nil)
            default: NSApp.terminate(nil)
            }
        }
    }

    // MARK: - Menu actions

    @objc func openPDF(_ sender: Any?) {
        window.makeKeyAndOrderFront(nil)
        importer.chooseAndImport()
    }

    @objc func reloadPage(_ sender: Any?) {
        if server.port != nil { webViewController.webView.reload() }
    }

    @objc func restartServer(_ sender: Any?) {
        webViewController.appOrigin = nil
        webViewController.showStatus(title: "Restarting Read Paper…")
        server.restart()
    }

    @objc func showDataFolder(_ sender: Any?) {
        AppPaths.ensureDirectories()
        NSWorkspace.shared.activateFileViewerSelecting([AppPaths.dataDirectory])
    }

    @objc func showServerLog(_ sender: Any?) {
        AppPaths.ensureDirectories()
        let log = AppPaths.serverLog
        if FileManager.default.fileExists(atPath: log.path) {
            NSWorkspace.shared.open(log)
        } else {
            NSWorkspace.shared.activateFileViewerSelecting([AppPaths.logsDirectory])
        }
    }

    @objc func reinstallTools(_ sender: Any?) {
        toolsSetup.ensureInstalled(force: true)
    }

    @objc func syncNow(_ sender: Any?) {
        guard server.port != nil else { return }
        webViewController.webView.evaluateJavaScript("window.readpaperSyncNow && window.readpaperSyncNow()")
    }

    @objc func openSyncPanel(_ sender: Any?) {
        guard server.port != nil else { return }
        window.makeKeyAndOrderFront(nil)
        webViewController.webView.evaluateJavaScript("window.readpaperOpenSync && window.readpaperOpenSync()")
    }

    @objc func showMainWindow(_ sender: Any?) {
        window.makeKeyAndOrderFront(nil)
    }
}
