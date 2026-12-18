import AppKit

final class FixturePanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class Controller: NSObject, NSApplicationDelegate {
    var panel: FixturePanel!
    var counter: NSTextField!
    var count = 0

    func applicationDidFinishLaunching(_ notification: Notification) {
        panel = FixturePanel(
            contentRect: NSRect(x: 40, y: 40, width: 320, height: 160),
            styleMask: [.titled, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.title = "Mac Maestro Test Fixture"
        panel.hidesOnDeactivate = false
        panel.isFloatingPanel = false
        let field = NSTextField(frame: NSRect(x: 20, y: 100, width: 270, height: 24))
        field.stringValue = "before"
        field.setAccessibilityLabel("Fixture value")
        let button = NSButton(title: "Increment", target: self, action: #selector(increment))
        button.frame = NSRect(x: 20, y: 55, width: 140, height: 30)
        counter = NSTextField(labelWithString: "0")
        counter.setAccessibilityLabel("Fixture count")
        counter.frame = NSRect(x: 180, y: 55, width: 80, height: 24)
        panel.contentView?.addSubview(field)
        panel.contentView?.addSubview(button)
        panel.contentView?.addSubview(counter)
        if CommandLine.arguments.last == "--extra-labels" {
            for index in 0..<96 {
                let cell = NSTextField(labelWithString: String(index))
                cell.font = .systemFont(ofSize: 8)
                cell.setAccessibilityLabel("Benchmark cell \(index)")
                cell.frame = NSRect(x: 4 + 13 * (index % 24), y: 3 + 11 * (index / 24),
                                    width: 13, height: 11)
                panel.contentView?.addSubview(cell)
            }
        }
        if CommandLine.arguments.count >= 4,
           let left = Double(CommandLine.arguments[2]), let top = Double(CommandLine.arguments[3]) {
            panel.setFrameTopLeftPoint(NSPoint(x: left, y: top))
        }
        panel.orderBack(nil)
        let ready = "\(ProcessInfo.processInfo.processIdentifier)"
        try! ready.write(toFile: CommandLine.arguments[1], atomically: true, encoding: .utf8)
        // Outlive the 120-second controller deadline and its cleanup grace period.
        Timer.scheduledTimer(withTimeInterval: 150, repeats: false) { _ in NSApp.terminate(nil) }
    }

    @objc func increment() {
        count += 1
        counter.stringValue = String(count)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let controller = Controller()
app.delegate = controller
app.run()
