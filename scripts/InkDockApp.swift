// InkDock.app: a native window around the local control panel. Starts the server if it is not running (python -m inkdock gui --print-url),
// then shows the page in a WKWebView. Closing the window quits only this app; the server keeps feeding the Kindle.
import Cocoa
import WebKit

final class App: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    var win: NSWindow!
    var web: WKWebView!

    func applicationDidFinishLaunching(_ n: Notification) {
        let rect = NSRect(x: 0, y: 0, width: 1140, height: 920)
        win = NSWindow(contentRect: rect, styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        win.title = "InkDock"; win.center(); win.setFrameAutosaveName("InkDockMain")
        web = WKWebView(frame: rect); web.navigationDelegate = self
        win.contentView = web; win.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
        note("Starting InkDock…")
        DispatchQueue.global().async {
            let url = self.serverURL()
            DispatchQueue.main.async {
                if let u = url { self.web.load(URLRequest(url: u)) } else { self.note("Could not start the InkDock server. See logs/server.log in the project folder.") }
            }
        }
    }

    func note(_ s: String) {
        web.loadHTMLString("<body style='font:16px -apple-system;padding:40px;color:#888;background:#f5f5f7'>\(s)</body>", baseURL: nil)
    }

    func serverURL() -> URL? {
        guard let res = Bundle.main.resourcePath,
              let cfg = try? String(contentsOfFile: res + "/launch.txt", encoding: .utf8) else { return nil }
        let lines = cfg.split(separator: "\n").map(String.init)
        guard lines.count >= 2 else { return nil }
        let p = Process(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: lines[1]); p.arguments = ["-m", "inkdock", "gui", "--print-url"]
        p.currentDirectoryURL = URL(fileURLWithPath: lines[0]); p.standardOutput = out; p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return nil }
        p.waitUntilExit()
        let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        return text.split(separator: "\n").last.flatMap { URL(string: String($0)) }
    }

    @objc func reload(_ sender: Any?) { web.reload() }   // View > Reload (⌘R): picks up a restarted server without reopening the app

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }
}

let app = NSApplication.shared
let delegate = App(); app.delegate = delegate
// Menus: without an Edit menu macOS sends no ⌘C / ⌘V / ⌘A to the page, so the settings' text fields could not be pasted into.
func submenu(_ title: String, _ items: [(String, Selector?, String)]) -> NSMenuItem {
    let top = NSMenuItem(), m = NSMenu(title: title)
    for (t, sel, key) in items {
        if t == "-" { m.addItem(.separator()); continue }
        m.addItem(withTitle: t, action: sel, keyEquivalent: key)
    }
    top.submenu = m
    return top
}
let menu = NSMenu()
menu.addItem(submenu("InkDock", [("Quit InkDock", #selector(NSApplication.terminate(_:)), "q")]))
menu.addItem(submenu("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("-", nil, ""),
                              ("Cut", #selector(NSText.cut(_:)), "x"), ("Copy", #selector(NSText.copy(_:)), "c"),
                              ("Paste", #selector(NSText.paste(_:)), "v"), ("Select All", #selector(NSText.selectAll(_:)), "a")]))
let view = submenu("View", [("Reload", #selector(App.reload(_:)), "r")])
view.submenu?.items.first?.target = delegate
menu.addItem(view)
app.mainMenu = menu
app.setActivationPolicy(.regular)
app.run()
