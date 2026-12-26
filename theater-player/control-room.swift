import AppKit
import Foundation

struct CurrentPlayback: Decodable {
    let title: String
    let kind: String
    let durationSeconds: Double?
    let startedAt: TimeInterval
    let expectedEndAt: TimeInterval?
}

struct DayEntry: Decodable {
    let title: String
    let startTime: String
    let durationSeconds: Double?
    let type: String
    let blocked: Bool
    let status: String
    let reason: String?
}

struct ControlRoomState: Decodable {
    let version: Int
    let updatedAt: TimeInterval
    let date: String
    let timezone: String
    let scheduleUpdatedAt: TimeInterval?
    let scheduleStale: Bool?
    let playerStatus: String
    let scheduleScope: String
    let current: CurrentPlayback?
    let entries: [DayEntry]
    let error: String?
    let cameraEnabled: Bool?
    let latestCameraPath: String?
}

func durationText(_ seconds: Double?) -> String {
    guard let seconds = seconds, seconds.isFinite, seconds > 0 else { return "Unknown" }
    return String(format: "%.1f min", seconds / 60)
}

final class ControlRoomWindow: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let statePath: URL?
    private let displayName: String
    private var window: NSWindow?
    private var timer: Timer?
    private var stack: NSStackView?
    private var lastError: String?
    private var lastStateData: Data?
    private var startTime = Date()

    init(statePath: URL?, displayName: String) {
        self.statePath = statePath
        self.displayName = displayName
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        startTime = Date()
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.miniaturize(nil)
        return false
    }

    private func makeWindow() -> Bool {
        let screens = NSScreen.screens.filter { $0.localizedName == displayName }
        guard screens.count == 1, let screen = screens.first else {
            report("Expected one control-room display named '\(displayName)', found \(screens.count)")
            window?.orderOut(nil)
            return false
        }
        if let window = window {
            if !window.isMiniaturized { window.orderFront(nil) }
            if !screen.frame.intersects(window.frame) {
                window.setFrame(screen.visibleFrame.insetBy(dx: 24, dy: 24), display: true)
            }
            return true
        }
        let frame = screen.visibleFrame.insetBy(dx: 24, dy: 24)
        let panel = NSWindow(contentRect: frame,
                             styleMask: [.titled, .closable, .miniaturizable, .resizable],
                             backing: .buffered, defer: false)
        panel.title = "Theater Control Room"
        panel.minSize = NSSize(width: 560, height: 400)
        panel.delegate = self
        let scroll = NSScrollView(frame: NSRect(origin: .zero, size: frame.size))
        scroll.autoresizingMask = [.width, .height]
        scroll.hasVerticalScroller = true
        let content = NSStackView()
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 12
        content.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
        content.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = content
        NSLayoutConstraint.activate([
            content.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor)
        ])
        panel.contentView = scroll
        panel.orderFront(nil)
        stack = content
        window = panel
        return true
    }

    private func label(_ text: String, size: CGFloat = 17, bold: Bool = false,
                       warning: Bool = false) -> NSTextField {
        let field = NSTextField(wrappingLabelWithString: text)
        field.font = NSFont.systemFont(ofSize: size, weight: bold ? .semibold : .regular)
        field.textColor = warning ? .systemRed : .labelColor
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return field
    }

    private func add(_ text: String, size: CGFloat = 17, bold: Bool = false, warning: Bool = false) {
        let field = label(text, size: size, bold: bold, warning: warning)
        stack?.addArrangedSubview(field)
        if let stack = stack {
            field.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40).isActive = true
        }
    }

    private func timeText(_ timestamp: TimeInterval?, timezone: String) -> String {
        guard let timestamp = timestamp else { return "Unknown" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: timezone)
        formatter.dateFormat = "MMM d, h:mm:ss a"
        return formatter.string(from: Date(timeIntervalSince1970: timestamp))
    }

    private func refresh() {
        guard makeWindow() else { return }
        do {
            let data: Data
            if let statePath = statePath {
                data = try Data(contentsOf: statePath)
            } else {
                data = Data("""
                {"version":1,"updatedAt":\(Date().timeIntervalSince1970),"date":"Preview",
                 "timezone":"America/New_York","scheduleUpdatedAt":\(Date().timeIntervalSince1970),
                 "playerStatus":"running","scheduleScope":"all",
                 "current":{"title":"Example Movie","kind":"movie","durationSeconds":7200,
                 "startedAt":\(startTime.timeIntervalSince1970),
                 "expectedEndAt":\(startTime.timeIntervalSince1970 + 7200)},
                 "entries":[
                 {"title":"Earlier Movie","startTime":"09:00:00","durationSeconds":5400,
                  "type":"movie","blocked":false,"status":"completed"},
                 {"title":"Example Movie","startTime":"11:00:00","durationSeconds":7200,
                  "type":"movie","blocked":false,"status":"playing"}]}
                """.utf8)
                if Date().timeIntervalSince(startTime) > 30 { NSApp.terminate(nil) }
            }
            let state = try JSONDecoder().decode(ControlRoomState.self, from: data)
            guard state.version == 1 else {
                throw NSError(domain: "ControlRoom", code: 1,
                              userInfo: [NSLocalizedDescriptionKey: "Unsupported status format"])
            }
            let stale = Date().timeIntervalSince1970 - state.updatedAt > 45
            if data == lastStateData && !stale { return }
            lastStateData = data
            lastError = nil
            clear()
            add("THEATER CONTROL ROOM", size: 24, bold: true)
            add("\(state.date)  |  \(state.timezone)")
            add("Last player update: \(timeText(state.updatedAt, timezone: state.timezone))", size: 14)
            if stale || state.playerStatus != "running" {
                add(stale ? "PLAYER STATUS STALE - playback is not confirmed." :
                    "Player status: \(state.playerStatus)", bold: true, warning: true)
            }
            if let error = state.error { add(error, warning: true) }
            if let current = state.current {
                add("\(stale ? "Last reported" : "Current") \(current.kind): \(current.title)",
                    size: 23, bold: true)
                add("Duration: \(durationText(current.durationSeconds))")
                add("VLC launched: \(timeText(current.startedAt, timezone: state.timezone))")
                add("Expected end: \(timeText(current.expectedEndAt, timezone: state.timezone))")
            } else {
                add("No player-owned title reported playing.", size: 21, bold: true)
            }
            add("Times are player observations and runtime estimates, not confirmation of picture or sound.",
                size: 13)
            if state.cameraEnabled == true {
                add("LATEST CAMERA SNAPSHOT", size: 21, bold: true)
                if let path = state.latestCameraPath, let image = NSImage(contentsOfFile: path) {
                    let filename = URL(fileURLWithPath: path).lastPathComponent
                    let formatter = DateFormatter()
                    formatter.locale = Locale(identifier: "en_US_POSIX")
                    formatter.dateFormat = "'snapshot_'yyyyMMdd'T'HHmmss_Z'.jpg'"
                    if let slot = formatter.date(from: filename) {
                        let age = Date().timeIntervalSince(slot)
                        add("Scheduled capture slot: \(timeText(slot.timeIntervalSince1970, timezone: state.timezone)) - not live",
                            size: 14, warning: age > 30 * 60 || age < -60)
                    } else {
                        add("Snapshot time unavailable - not live", size: 14, warning: true)
                    }
                    let view = NSImageView()
                    view.image = image
                    view.imageScaling = .scaleProportionallyUpOrDown
                    stack?.addArrangedSubview(view)
                    if let stack = stack {
                        view.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40).isActive = true
                        view.heightAnchor.constraint(equalToConstant: 260).isActive = true
                    }
                } else {
                    add("No camera snapshot is available.", warning: true)
                }
            }
            add("TODAY'S SCHEDULE", size: 21, bold: true)
            add("Schedule refreshed: \(timeText(state.scheduleUpdatedAt, timezone: state.timezone))", size: 14)
            if state.scheduleStale ?? true {
                add("SCHEDULE STALE OR UNAVAILABLE - verify with the backend.", bold: true, warning: true)
            }
            if state.scheduleScope != "all" {
                add("Movies only - full-day feed is unavailable.", warning: true)
            }
            if state.entries.isEmpty { add("No scheduled entries available for today.") }
            for entry in state.entries {
                let checkbox = NSButton(checkboxWithTitle: "", target: nil, action: nil)
                checkbox.state = entry.status == "completed" ? .on : .off
                checkbox.isEnabled = false
                checkbox.setAccessibilityLabel("Completed: \(entry.title)")
                let status = entry.blocked ? "Blocked by closure" : entry.status
                let text = label("\(entry.startTime)  |  \(durationText(entry.durationSeconds))  |  \(entry.type)\n\(entry.title)  -  \(status)",
                                 warning: entry.status == "review")
                text.toolTip = entry.reason
                let row = NSStackView(views: [checkbox, text])
                row.alignment = .top
                row.spacing = 8
                stack?.addArrangedSubview(row)
                if let stack = stack {
                    row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40).isActive = true
                }
            }
            add("Completion needs review: the player cannot yet verify a normal movie ending.", size: 13)
        } catch {
            report("Unable to read control-room status: \(error.localizedDescription)")
            clear()
            add("CONTROL ROOM UNAVAILABLE", size: 23, bold: true, warning: true)
            add("Playback continues independently. \(error.localizedDescription)")
        }
    }

    private func clear() {
        for view in stack?.arrangedSubviews ?? [] {
            stack?.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
    }

    private func report(_ message: String) {
        if message != lastError { NSLog("%@", message); lastError = message }
    }
}

let arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "--list-displays" {
    _ = NSApplication.shared
    for screen in NSScreen.screens { print(screen.localizedName) }
} else if (arguments.count == 3 && arguments[1] == "--test") ||
          (arguments.count == 4 && arguments[1] == "--state-file") {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let statePath = arguments[1] == "--state-file" ? URL(fileURLWithPath: arguments[2]) : nil
    let delegate = ControlRoomWindow(statePath: statePath, displayName: arguments.last!)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
} else {
    fputs("Usage: control-room --list-displays | --test DISPLAY_NAME | --state-file FILE DISPLAY_NAME\n", stderr)
    exit(1)
}
