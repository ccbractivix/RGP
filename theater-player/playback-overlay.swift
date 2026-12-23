import AppKit
import Foundation

struct OverlayState: Decodable {
    let countdown: String?
    let promo: String?
    let updatedAt: TimeInterval?
}

final class PlaybackOverlay: NSObject, NSApplicationDelegate {
    private let statePath: URL?
    private let displayName: String
    private let testMode: Bool
    private var window: NSWindow?
    private var countdownLabel: NSTextField?
    private var promoLabel: NSTextField?
    private var timer: Timer?
    private var startTime = Date()
    private var lastDisplayError: String?

    init(statePath: URL?, displayName: String, testMode: Bool = false) {
        self.statePath = statePath
        self.displayName = displayName
        self.testMode = testMode
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        startTime = Date()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            self?.refresh()
        }
        refresh()
    }

    private func refresh() {
        if testMode {
            let elapsed = Int(Date().timeIntervalSince(startTime))
            render(countdown: "Starts in 07:30", promo: "Next showing: Saturday at 3:15 PM")
            if elapsed >= 20 {
                NSApp.terminate(nil)
            }
            return
        }
        guard let statePath = statePath,
              let data = try? Data(contentsOf: statePath),
              let state = try? JSONDecoder().decode(OverlayState.self, from: data),
              let updatedAt = state.updatedAt,
              Date().timeIntervalSince1970 - updatedAt < 45 else {
            render(countdown: nil, promo: nil)
            return
        }
        render(countdown: state.countdown, promo: state.promo)
    }

    private func render(countdown: String?, promo: String?) {
        guard countdown?.isEmpty == false || promo?.isEmpty == false else {
            window?.orderOut(nil)
            return
        }
        let screens = NSScreen.screens.filter { $0.localizedName == displayName }
        guard screens.count == 1, let screen = screens.first else {
            let message = "Expected one display named '\(displayName)', found \(screens.count)"
            if message != lastDisplayError {
                NSLog("%@", message)
                lastDisplayError = message
            }
            window?.orderOut(nil)
            return
        }
        lastDisplayError = nil
        let frame = screen.frame
        if window == nil {
            let panel = NSWindow(contentRect: frame, styleMask: [.borderless],
                                 backing: .buffered, defer: false)
            panel.backgroundColor = .clear
            panel.isOpaque = false
            panel.hasShadow = false
            panel.ignoresMouseEvents = true
            panel.level = .screenSaver
            panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
            countdownLabel = makeLabel(alignment: .left)
            promoLabel = makeLabel(alignment: .right)
            panel.contentView?.addSubview(countdownLabel!)
            panel.contentView?.addSubview(promoLabel!)
            window = panel
        }
        let margin = max(24, frame.width * 0.025)
        let labelHeight = max(56, frame.height * 0.075)
        let top = frame.height - labelHeight - max(24, frame.height * 0.04)
        let labelWidth = frame.width * 0.43
        countdownLabel?.frame = NSRect(x: margin, y: top, width: labelWidth, height: labelHeight)
        promoLabel?.frame = NSRect(x: frame.width - labelWidth - margin, y: top, width: labelWidth, height: labelHeight)
        countdownLabel?.stringValue = countdown ?? ""
        promoLabel?.stringValue = promo ?? ""
        countdownLabel?.isHidden = countdown?.isEmpty != false
        promoLabel?.isHidden = promo?.isEmpty != false
        window?.setFrame(frame, display: true)
        if window?.isVisible == false {
            window?.orderFrontRegardless()
        }
    }

    private func makeLabel(alignment: NSTextAlignment) -> NSTextField {
        let label = NSTextField(labelWithString: "")
        label.alignment = alignment
        label.textColor = .white
        label.backgroundColor = NSColor.black.withAlphaComponent(0.72)
        label.drawsBackground = true
        label.isBezeled = false
        label.font = NSFont.systemFont(ofSize: 28, weight: .semibold)
        label.lineBreakMode = .byTruncatingTail
        label.maximumNumberOfLines = 2
        return label
    }
}

let arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "--list-displays" {
    _ = NSApplication.shared
    for screen in NSScreen.screens {
        print(screen.localizedName)
    }
} else if arguments.count == 3 && arguments[1] == "--test" {
    let app = NSApplication.shared
    let delegate = PlaybackOverlay(statePath: nil, displayName: arguments[2], testMode: true)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
} else if arguments.count == 4 && arguments[1] == "--state-file" {
    let app = NSApplication.shared
    let delegate = PlaybackOverlay(statePath: URL(fileURLWithPath: arguments[2]), displayName: arguments[3])
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
} else {
    fputs("Usage: playback-overlay --list-displays | --test DISPLAY_NAME | --state-file FILE DISPLAY_NAME\n", stderr)
    exit(2)
}
