import AppKit
import UniformTypeIdentifiers

/// Imports PDFs chosen natively (File ▸ Open PDF…, Dock-icon drops, Finder "Open With") into
/// the app's "Uploaded" inbox via POST /api/batch-upload — the same endpoint and default target
/// the page's own drop zone uses — then asks the page to refresh.
@MainActor
final class PDFImporter {
    private let server: ServerController
    private let webViewController: WebViewController

    init(server: ServerController, webViewController: WebViewController) {
        self.server = server
        self.webViewController = webViewController
    }

    func chooseAndImport() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.pdf]
        panel.message = "Choose PDFs to add to Uploaded"
        guard let window = webViewController.view.window else {
            if panel.runModal() == .OK { importFiles(panel.urls) }
            return
        }
        panel.beginSheetModal(for: window) { result in
            if result == .OK { self.importFiles(panel.urls) }
        }
    }

    func importFiles(_ urls: [URL]) {
        let pdfs = urls.filter { $0.pathExtension.lowercased() == "pdf" }
        guard !pdfs.isEmpty else { return }
        guard let base = server.baseURL else {
            webViewController.presentError(title: "Not ready", message: "The server is still starting. Try again in a moment.")
            return
        }
        let token = server.token
        Task {
            var failures: [String] = []
            for url in pdfs {
                do {
                    try await Self.upload(url, to: base.appendingPathComponent("api/batch-upload"), token: token)
                } catch {
                    failures.append("\(url.lastPathComponent): \(error.localizedDescription)")
                }
            }
            _ = try? await webViewController.webView.evaluateJavaScript(
                "window.readpaperAfterNativeUpload && window.readpaperAfterNativeUpload()"
            )
            if !failures.isEmpty {
                webViewController.presentError(title: "Some PDFs could not be imported", message: failures.joined(separator: "\n"))
            }
        }
    }

    private struct UploadError: LocalizedError {
        let errorDescription: String?
    }

    nonisolated private static func upload(_ file: URL, to endpoint: URL, token: String) async throws {
        let boundary = "ReadPaper-\(UUID().uuidString)"
        let data = try Data(contentsOf: file)
        var body = Data()
        let filename = file.lastPathComponent.replacingOccurrences(of: "\"", with: "_")
        body.append(Data("--\(boundary)\r\n".utf8))
        body.append(Data("Content-Disposition: form-data; name=\"files\"; filename=\"\(filename)\"\r\n".utf8))
        body.append(Data("Content-Type: application/pdf\r\n\r\n".utf8))
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))

        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.setValue(token, forHTTPHeaderField: "X-Desktop-Token")
        request.timeoutInterval = 300

        let (responseData, response) = try await URLSession.shared.upload(for: request, from: body)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let json = try? JSONSerialization.jsonObject(with: responseData) as? [String: Any]
        guard (200..<300).contains(status) else {
            throw UploadError(errorDescription: (json?["detail"] as? String) ?? "HTTP \(status)")
        }
        if let first = (json?["results"] as? [[String: Any]])?.first, first["status"] as? String == "failed" {
            throw UploadError(errorDescription: first["error"] as? String ?? "upload failed")
        }
    }
}
