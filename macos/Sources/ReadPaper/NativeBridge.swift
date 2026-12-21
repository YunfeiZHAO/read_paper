import Foundation
import UserNotifications
import WebKit

/// JS ⇄ native bridge, exposed to the page as `window.webkit.messageHandlers.native`.
///
/// WKWebView has no Web Notifications API, so `userScript` installs a drop-in replacement for
/// `window.Notification` that forwards to UNUserNotificationCenter. The web app's code
/// (`Notification.permission`, `Notification.requestPermission()`, `new Notification(title, {body})`)
/// keeps working unchanged, and the plain browser build is unaffected.
@MainActor
final class NativeBridge: NSObject, WKScriptMessageHandlerWithReply, UNUserNotificationCenterDelegate {
    static let handlerName = "native"

    static let userScript = WKUserScript(
        source: """
        (() => {
          const native = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.native;
          if (!native) return;
          const post = (msg) => native.postMessage(msg);
          let permission = "default";
          post({ type: "notificationPermission" }).then((p) => { permission = p; }).catch(() => {});
          class NativeNotification {
            constructor(title, options = {}) {
              this.title = String(title ?? "");
              this.body = String((options && options.body) ?? "");
              this.onclick = null;
              post({ type: "notify", title: this.title, body: this.body }).catch(() => {});
            }
            static get permission() { return permission; }
            static requestPermission(callback) {
              return post({ type: "requestNotificationPermission" }).then((p) => {
                permission = p;
                if (typeof callback === "function") callback(p);
                return p;
              });
            }
            close() {}
            addEventListener() {}
            removeEventListener() {}
          }
          window.Notification = NativeNotification;
          window.readpaperNative = { desktop: true };
        })();
        """,
        injectionTime: .atDocumentStart,
        forMainFrameOnly: true
    )

    private var center: UNUserNotificationCenter? {
        // UNUserNotificationCenter crashes outside an app bundle (e.g. a bare `swift run`).
        Bundle.main.bundleIdentifier == nil ? nil : UNUserNotificationCenter.current()
    }

    override init() {
        super.init()
        center?.delegate = self
    }

    func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage,
        replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void
    ) {
        guard let body = message.body as? [String: Any], let type = body["type"] as? String else {
            replyHandler(nil, "bad message")
            return
        }
        switch type {
        case "notificationPermission":
            permissionString { replyHandler($0, nil) }
        case "requestNotificationPermission":
            guard let center else { return replyHandler("denied", nil) }
            center.requestAuthorization(options: [.alert, .sound]) { _, _ in
                DispatchQueue.main.async { self.permissionString { replyHandler($0, nil) } }
            }
        case "notify":
            let title = body["title"] as? String ?? "Read Paper"
            let text = body["body"] as? String ?? ""
            notify(title: title, body: text)
            replyHandler(true, nil)
        default:
            replyHandler(nil, "unknown message type \(type)")
        }
    }

    private func permissionString(_ completion: @escaping @MainActor (String) -> Void) {
        guard let center else { return completion("denied") }
        center.getNotificationSettings { settings in
            let value: String
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral: value = "granted"
            case .denied: value = "denied"
            default: value = "default"
            }
            DispatchQueue.main.async { completion(value) }
        }
    }

    private func notify(title: String, body: String) {
        guard let center else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        center.add(request)
    }

    // Show banners even while the app is frontmost (the pomodoro chime is meant to be seen).
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }
}
