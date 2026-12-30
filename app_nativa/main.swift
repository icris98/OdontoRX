// OdontoRX: ventana nativa macOS (Cocoa + WKWebView) que lanza el motor Python local en un puerto libre.
import Cocoa
import WebKit
import Darwin
import Security

func puertoLibre(desde inicio: UInt16 = 5055) -> UInt16 {
    for p in inicio..<(inicio + 30) {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        if fd < 0 { continue }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = p.bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let conectado = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if conectado != 0 { return p }
    }
    return inicio
}

final class AppOdontoRX: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKDownloadDelegate, NSWindowDelegate {
    var win: NSWindow!
    var web: WKWebView!
    var servidor: Process?
    var destino: URL?
    let puerto: UInt16 = puertoLibre()
    var baseURL: URL { URL(string: "http://127.0.0.1:\(puerto)/")! }
    // Clave de esta sesion: solo la conocen esta app y el motor que arranca. Sin ella el motor
    // rechaza cualquier peticion (paginas web abiertas en el navegador u otros programas).
    let clave: String = {
        var b = [UInt8](repeating: 0, count: 32)
        if SecRandomCopyBytes(kSecRandomDefault, b.count, &b) != errSecSuccess {
            b = (0..<32).map { _ in UInt8.random(in: 0...255) }
        }
        return Data(b).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }()
    var entradaURL: URL { URL(string: "http://127.0.0.1:\(puerto)/?t=\(clave)")! }

    func applicationDidFinishLaunching(_ n: Notification) {
        armarMenu()
        let cfg = WKWebViewConfiguration()
        web = WKWebView(frame: .zero, configuration: cfg)
        web.uiDelegate = self
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")

        win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1460, height: 920),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        win.appearance = NSAppearance(named: .darkAqua)
        win.backgroundColor = NSColor(calibratedWhite: 0.04, alpha: 1)
        win.title = "OdontoRX"
        win.minSize = NSSize(width: 1024, height: 680)
        win.delegate = self
        win.collectionBehavior.insert(.fullScreenPrimary)
        win.contentView = web
        win.center()
        win.makeKeyAndOrderFront(nil)

        web.loadHTMLString(
            "<body style='font:600 15px -apple-system,sans-serif;background:#0A0A0A;color:#9A9A9A;display:grid;place-items:center;height:100vh;margin:0'>Iniciando OdontoRX…</body>",
            baseURL: nil
        )
        NSApp.activate(ignoringOtherApps: true)

        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(alDespertar),
            name: NSWorkspace.didWakeNotification, object: nil
        )

        DispatchQueue.global().async {
            if !self.arriba() { self.arrancarServidor() }
            for _ in 0..<250 {
                if self.arriba() { break }
                Thread.sleep(forTimeInterval: 0.08)
            }
            DispatchQueue.main.async {
                self.web.load(URLRequest(url: self.entradaURL))
            }
        }
    }

    @objc func alDespertar(_ n: Notification) {
        DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) {
            guard let u = URL(string: "http://127.0.0.1:\(self.puerto)/api/sensor/reconectar") else { return }
            var req = URLRequest(url: u)
            req.httpMethod = "POST"
            req.timeoutInterval = 5
            req.setValue(self.clave, forHTTPHeaderField: "X-RX-Token")
            URLSession.shared.dataTask(with: req).resume()
        }
    }

    func arriba() -> Bool {
        guard let u = URL(string: "http://127.0.0.1:\(puerto)/api/estado") else { return false }
        var req = URLRequest(url: u)
        req.timeoutInterval = 1
        req.setValue(clave, forHTTPHeaderField: "X-RX-Token")
        let listo = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            ok = (resp as? HTTPURLResponse)?.statusCode == 200
            listo.signal()
        }.resume()
        _ = listo.wait(timeout: .now() + 2)
        return ok
    }

    func arrancarServidor() {
        let fm = FileManager.default
        let resDir = Bundle.main.resourceURL ?? Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
        let bundledBin = resDir.appendingPathComponent("server/odonto-rx-server")

        let p = Process()
        var env = ProcessInfo.processInfo.environment
        env["RX_PUERTO"] = "\(puerto)"
        env["RX_SOLO_SERVIDOR"] = "1"
        env["RX_TOKEN"] = clave

        if fm.isExecutableFile(atPath: bundledBin.path) {
            p.executableURL = bundledBin
            p.arguments = ["--server-only"]
            p.currentDirectoryURL = resDir.appendingPathComponent("server")
        } else {
            // Modo desarrollo local junto al repositorio
            let junto = Bundle.main.bundleURL.resolvingSymlinksInPath().deletingLastPathComponent()
            let pyVenv = junto.appendingPathComponent("venv/bin/python")
            p.executableURL = fm.isExecutableFile(atPath: pyVenv.path) ? pyVenv : URL(fileURLWithPath: "/usr/bin/python3")
            p.arguments = ["launcher.py", "--server-only"]
            p.currentDirectoryURL = junto
        }
        p.environment = env

        let appSup = (fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first ?? fm.temporaryDirectory)
            .appendingPathComponent("OdontoRX", isDirectory: true)
        try? fm.createDirectory(at: appSup, withIntermediateDirectories: true)
        let logURL = appSup.appendingPathComponent("odontorx.log")
        fm.createFile(atPath: logURL.path, contents: nil)
        if let h = try? FileHandle(forWritingTo: logURL) {
            p.standardOutput = h
            p.standardError = h
        }
        try? p.run()
        servidor = p
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ n: Notification) {
        if let p = servidor, p.isRunning {
            p.terminate()
            let fin = Date().addingTimeInterval(1.5)
            while p.isRunning && Date() < fin {
                Thread.sleep(forTimeInterval: 0.05)
            }
        }
    }

    func armarMenu() {
        let m = NSMenu()
        let appItem = NSMenuItem(); m.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Acerca de OdontoRX", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Salir de OdontoRX", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let edItem = NSMenuItem(); m.addItem(edItem)
        let edMenu = NSMenu(title: "Edición")
        edMenu.addItem(withTitle: "Deshacer", action: Selector(("undo:")), keyEquivalent: "z")
        edMenu.addItem(NSMenuItem.separator())
        edMenu.addItem(withTitle: "Cortar", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edMenu.addItem(withTitle: "Copiar", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edMenu.addItem(withTitle: "Pegar", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edMenu.addItem(withTitle: "Seleccionar todo", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edItem.submenu = edMenu

        let verItem = NSMenuItem(); m.addItem(verItem)
        let verMenu = NSMenu(title: "Ver")
        let fsItem = verMenu.addItem(withTitle: "Pantalla completa de la app", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fsItem.keyEquivalentModifierMask = [.command, .control]
        let rxItem = verMenu.addItem(withTitle: "Ampliar solo radiografía", action: #selector(alternarVistaRx), keyEquivalent: "F")
        rxItem.keyEquivalentModifierMask = [.command, .shift]
        verItem.submenu = verMenu
        NSApp.mainMenu = m
    }

    @objc func alternarVistaRx() {
        web.evaluateJavaScript("window.__toggleRxFull && window.__toggleRxFull()", completionHandler: nil)
    }

    func windowDidEnterFullScreen(_ notification: Notification) {
        web.evaluateJavaScript("window.dispatchEvent(new Event('resize'))", completionHandler: nil)
    }

    func windowDidExitFullScreen(_ notification: Notification) {
        web.evaluateJavaScript("window.dispatchEvent(new Event('resize'))", completionHandler: nil)
    }

    // Enlaces externos (window.open / target="_blank", ej. «Actualizar ahora») se abren en el navegador del sistema
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let u = navigationAction.request.url {
            NSWorkspace.shared.open(u)
        }
        return nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        // Dentro de la ventana solo se navega por el motor propio (mismo host y puerto).
        if let u = navigationAction.request.url, let host = u.host,
           (host != "127.0.0.1" && host != "localhost") || (u.port.map { UInt16($0) } ?? 80) != puerto {
            NSWorkspace.shared.open(u)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = message; a.addButton(withTitle: "Aceptar"); a.runModal(); completionHandler()
    }

    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = message; a.addButton(withTitle: "Aceptar"); a.addButton(withTitle: "Cancelar")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ w: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert(); a.messageText = prompt; a.addButton(withTitle: "Aceptar"); a.addButton(withTitle: "Cancelar")
        let t = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24)); t.stringValue = defaultText ?? ""; a.accessoryView = t
        a.window.initialFirstResponder = t
        completionHandler(a.runModal() == .alertFirstButtonReturn ? t.stringValue : nil)
    }

    func webView(_ w: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let p = NSOpenPanel()
        p.allowsMultipleSelection = parameters.allowsMultipleSelection
        p.canChooseDirectories = false
        p.canChooseFiles = true
        completionHandler(p.runModal() == .OK ? p.urls : nil)
    }

    func webView(_ w: WKWebView, decidePolicyFor r: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let h = r.response as? HTTPURLResponse,
           (h.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased().contains("attachment") {
            decisionHandler(.download)
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ w: WKWebView, navigationResponse: WKNavigationResponse, didBecome d: WKDownload) {
        d.delegate = self
    }

    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let p = NSSavePanel()
        p.nameFieldStringValue = suggestedFilename
        p.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        guard p.runModal() == .OK, let u = p.url else {
            completionHandler(nil)
            return
        }
        try? FileManager.default.removeItem(at: u)
        destino = u
        completionHandler(u)
    }

    func downloadDidFinish(_ d: WKDownload) {
        if let u = destino {
            NSWorkspace.shared.activateFileViewerSelecting([u])
        }
    }
}

let app = NSApplication.shared
let delegado = AppOdontoRX()
app.delegate = delegado
app.setActivationPolicy(.regular)
app.run()
