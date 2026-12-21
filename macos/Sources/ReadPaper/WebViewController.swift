import AppKit
import WebKit

/// Hosts the app's WKWebView and supplies the browser behaviors WKWebView leaves to the host:
/// JS alert/confirm/prompt, <input type=file>, downloads, external links, and popup windows.
@MainActor
final class WebViewController: NSViewController, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    let webView: WKWebView
    /// http://127.0.0.1:<port> once the server is up; requests elsewhere open in the browser.
    var appOrigin: URL?
    /// Popup windows show their page title; the main window keeps "Read Paper".
    var isPopup = false
    private var popups: [NSWindow] = []
    private var downloadDestinations: [ObjectIdentifier: URL] = [:]

    init(configuration: WKWebViewConfiguration? = nil, bridge: NativeBridge?) {
        let config = configuration ?? WebViewController.makeConfiguration(bridge: bridge)
        webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 1360, height: 900), configuration: config)
        super.init(nibName: nil, bundle: nil)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false
        webView.isInspectable = true  // Safari ▸ Develop menu can attach to the page
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not used") }

    override func loadView() { view = webView }

    static func makeConfiguration(bridge: NativeBridge?) -> WKWebViewConfiguration {
        let config = WKWebViewConfiguration()
        // Persistent store: localStorage (pane layout, zoom, theme, last route…) survives relaunch
        // as long as the origin (port) is stable — ServerController persists the port.
        config.websiteDataStore = .default()
        config.mediaTypesRequiringUserActionForPlayback = []  // pomodoro chime
        config.preferences.javaScriptCanOpenWindowsAutomatically = true
        config.preferences.isElementFullscreenEnabled = true
        if let bridge {
            config.userContentController.addScriptMessageHandler(
                bridge, contentWorld: .page, name: NativeBridge.handlerName
            )
            config.userContentController.addUserScript(NativeBridge.userScript)
        }
        #if DEBUG
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        #endif
        return config
    }

    // MARK: - Status pages

    func showStatus(title: String, detail: String = "", spinner: Bool = true) {
        let escape: (String) -> String = {
            $0.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
        }
        let html = """
        <!doctype html><meta charset="utf-8">
        <style>
          :root { color-scheme: light dark; }
          body { margin: 0; height: 100vh; display: grid; place-items: center;
                 font: 14px -apple-system, system-ui; background: Canvas; color: CanvasText; }
          .box { text-align: center; max-width: 520px; padding: 24px; }
          h1 { font-size: 17px; font-weight: 600; margin: 12px 0 6px; }
          p { opacity: .7; white-space: pre-wrap; margin: 0; }
          .spin { width: 22px; height: 22px; margin: auto; border-radius: 50%;
                  border: 2.5px solid color-mix(in srgb, CanvasText 20%, transparent);
                  border-top-color: CanvasText; animation: s .9s linear infinite; }
          @keyframes s { to { transform: rotate(360deg); } }
        </style>
        <div class="box">\(spinner ? "<div class=spin></div>" : "")<h1>\(escape(title))</h1><p>\(escape(detail))</p></div>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    func load(_ url: URL) { webView.load(URLRequest(url: url)) }

    private func isAppURL(_ url: URL?) -> Bool {
        guard let url, let origin = appOrigin else { return false }
        return url.scheme == origin.scheme && url.host == origin.host && url.port == origin.port
    }

    private func isInternalScheme(_ url: URL?) -> Bool {
        guard let scheme = url?.scheme else { return true }
        return ["about", "blob", "data", "javascript"].contains(scheme)
    }

    // MARK: - WKNavigationDelegate

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
    ) {
        if navigationAction.shouldPerformDownload {
            return decisionHandler(.download)
        }
        let url = navigationAction.request.url
        if isAppURL(url) || isInternalScheme(url) || appOrigin == nil {
            return decisionHandler(.allow)
        }
        // Anything else (paper links, docs…) belongs in the user's browser.
        if let url, ["http", "https", "mailto"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping @MainActor @Sendable (WKNavigationResponsePolicy) -> Void
    ) {
        // Export endpoints are plain navigations answered with Content-Disposition: attachment.
        let disposition = (navigationResponse.response as? HTTPURLResponse)?
            .value(forHTTPHeaderField: "Content-Disposition")?.lowercased() ?? ""
        if disposition.hasPrefix("attachment") || !navigationResponse.canShowMIMEType {
            return decisionHandler(.download)
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.reload()
    }

    // MARK: - WKDownloadDelegate

    func download(
        _ download: WKDownload,
        decideDestinationUsing response: URLResponse,
        suggestedFilename: String,
        completionHandler: @escaping @MainActor @Sendable (URL?) -> Void
    ) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        let finish: (NSApplication.ModalResponse) -> Void = { [weak self] result in
            guard result == .OK, let url = panel.url else { return completionHandler(nil) }
            // WKDownload refuses to overwrite; the save panel already confirmed replacing it.
            try? FileManager.default.removeItem(at: url)
            self?.downloadDestinations[ObjectIdentifier(download)] = url
            completionHandler(url)
        }
        if let window = view.window {
            panel.beginSheetModal(for: window, completionHandler: finish)
        } else {
            finish(panel.runModal())
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let url = downloadDestinations.removeValue(forKey: ObjectIdentifier(download)) {
            // Bounce the file into the Downloads stack like Safari does.
            DistributedNotificationCenter.default().post(
                name: Notification.Name("com.apple.DownloadFileFinished"), object: url.path
            )
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloadDestinations.removeValue(forKey: ObjectIdentifier(download))
        presentError(title: "Download failed", message: error.localizedDescription)
    }

    // MARK: - WKUIDelegate: JS dialogs

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        runSheet(alert) { _ in completionHandler() }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        runSheet(alert) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable (String?) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        runSheet(alert) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    // MARK: - WKUIDelegate: file picker

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        let finish: (NSApplication.ModalResponse) -> Void = { result in
            completionHandler(result == .OK ? panel.urls : nil)
        }
        if let window = view.window {
            panel.beginSheetModal(for: window, completionHandler: finish)
        } else {
            finish(panel.runModal())
        }
    }

    // MARK: - WKUIDelegate: window.open / target=_blank

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        let url = navigationAction.request.url
        guard isAppURL(url) || isInternalScheme(url) else {
            if let url { NSWorkspace.shared.open(url) }
            return nil
        }
        // Same-origin popups (e.g. previewing a workspace file) need the session cookie, so they
        // open in an app window sharing this web view's configuration.
        let child = WebViewController(configuration: configuration, bridge: nil)
        child.appOrigin = appOrigin
        child.isPopup = true
        let window = NSWindow(contentViewController: child)
        window.title = "Read Paper"
        window.setContentSize(NSSize(width: 1000, height: 760))
        window.isReleasedWhenClosed = false
        window.center()
        window.makeKeyAndOrderFront(nil)
        popups.append(window)
        NotificationCenter.default.addObserver(
            forName: NSWindow.willCloseNotification, object: window, queue: .main
        ) { [weak self] note in
            MainActor.assumeIsolated {
                self?.popups.removeAll { $0 === note.object as? NSWindow }
            }
        }
        return child.webView
    }

    func webViewDidClose(_ webView: WKWebView) {
        webView.window?.close()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if isPopup, let title = webView.title, !title.isEmpty {
            view.window?.title = title
        }
    }

    // MARK: - Helpers

    private func runSheet(_ alert: NSAlert, completion: @escaping (NSApplication.ModalResponse) -> Void) {
        if let window = view.window {
            alert.beginSheetModal(for: window, completionHandler: completion)
        } else {
            completion(alert.runModal())
        }
    }

    func presentError(title: String, message: String) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = title
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        runSheet(alert) { _ in }
    }
}
