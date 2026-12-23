import AppKit
import Foundation

struct Activation: Decodable {
    let id: String
    let activated_at: String
}

struct ActivationResponse: Decodable {
    let activation: Activation?
}

struct LightningState: Encodable {
    let displayName: String
    let expiresAt: TimeInterval
}

final class LightningOverlay: NSObject, NSApplicationDelegate {
    private let endpoint: URL?
    private let displayName: String
    private let testMode: Bool
    private let session: URLSession
    private var window: NSWindow?
    private var expiresAt: Date?
    private var latestID: UInt64 = 0
    private var lastPoll = Date.distantPast
    private var polling = false
    private var lastDisplayError: String?
    private var timer: Timer?
    private var publishedExpiry: Date?
    private var nextPublishAttempt = Date.distantPast
    private let stateDirectory = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Caches/RGP/TheaterPlayer/Lightning", isDirectory: true)

    init(endpoint: URL?, displayName: String, testMode: Bool = false) {
        self.endpoint = endpoint
        self.displayName = displayName
        self.testMode = testMode
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 8
        configuration.timeoutIntervalForResource = 10
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = URLSession(configuration: configuration)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        if testMode {
            expiresAt = Date().addingTimeInterval(20)
        }
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            self?.tick()
        }
        tick()
    }

    private func tick() {
        let now = Date()
        if !testMode && !polling && now.timeIntervalSince(lastPoll) >= 10 {
            lastPoll = now
            poll()
        }
        if let expiresAt = expiresAt, now < expiresAt {
            publishState(expiresAt: expiresAt, now: now)
            showBanner()
        } else {
            window?.orderOut(nil)
            if testMode {
                NSApp.terminate(nil)
            }
        }
    }

    private func publishState(expiresAt: Date, now: Date) {
        guard expiresAt != publishedExpiry, now >= nextPublishAttempt else { return }
        do {
            try FileManager.default.createDirectory(at: stateDirectory, withIntermediateDirectories: true)
            let state = LightningState(displayName: displayName, expiresAt: expiresAt.timeIntervalSince1970)
            let file = stateDirectory.appendingPathComponent(testMode ? "test.json" : "active.json")
            try JSONEncoder().encode(state).write(to: file, options: .atomic)
            publishedExpiry = expiresAt
        } catch {
            NSLog("Unable to publish lightning state: %@", error.localizedDescription)
            nextPublishAttempt = now.addingTimeInterval(30)
        }
    }

    private func poll() {
        guard let endpoint = endpoint else { return }
        polling = true
        session.dataTask(with: endpoint) { [weak self] data, response, error in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.polling = false
                if let error = error {
                    NSLog("Lightning check failed: %@", error.localizedDescription)
                    return
                }
                guard let response = response as? HTTPURLResponse, response.statusCode == 200,
                      let data = data else {
                    NSLog("Lightning check failed: invalid HTTP response")
                    return
                }
                do {
                    let result = try JSONDecoder().decode(ActivationResponse.self, from: data)
                    guard let activation = result.activation else { return }
                    guard let id = UInt64(activation.id), id > 0 else {
                        NSLog("Lightning check failed: invalid activation ID")
                        return
                    }
                    let parser = ISO8601DateFormatter()
                    parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
                    guard let activated = parser.date(from: activation.activated_at) else {
                        NSLog("Lightning check failed: invalid activation time")
                        return
                    }
                    guard id > self.latestID else { return }
                    self.latestID = id
                    self.expiresAt = activated.addingTimeInterval(360)
                    NSLog("Lightning activation %@ received; alert expires at %@", activation.id, activated.addingTimeInterval(360) as NSDate)
                    self.tick()
                } catch {
                    NSLog("Lightning check failed: %@", error.localizedDescription)
                }
            }
        }.resume()
    }

    private func showBanner() {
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
        let height = max(80, screen.frame.height * 0.13)
        let frame = NSRect(x: screen.frame.minX, y: screen.frame.minY,
                           width: screen.frame.width, height: height)
        if window == nil {
            let banner = NSWindow(contentRect: frame, styleMask: [.borderless],
                                  backing: .buffered, defer: false)
            banner.backgroundColor = NSColor.red
            banner.isOpaque = true
            banner.hasShadow = false
            banner.ignoresMouseEvents = true
            banner.level = NSWindow.Level(rawValue: NSWindow.Level.screenSaver.rawValue + 1)
            banner.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
            let label = NSTextField(labelWithString: "LIGHTNING ALERT! Pools are closing NOW")
            label.alignment = .center
            label.textColor = .white
            label.font = NSFont.systemFont(ofSize: min(height * 0.48, frame.width / 22), weight: .heavy)
            label.frame = NSRect(x: 0, y: (height - label.intrinsicContentSize.height) / 2,
                                 width: frame.width, height: label.intrinsicContentSize.height)
            label.autoresizingMask = [.width, .minYMargin, .maxYMargin]
            banner.contentView?.addSubview(label)
            window = banner
        }
        window?.setFrame(frame, display: true)
        if window?.isVisible == false {
            window?.orderFrontRegardless()
        }
    }
}

let arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "--list-displays" {
    _ = NSApplication.shared
    for screen in NSScreen.screens {
        print(screen.localizedName)
    }
} else if arguments.count == 3 && arguments[1] == "--test" && !arguments[2].isEmpty {
    let app = NSApplication.shared
    let delegate = LightningOverlay(endpoint: nil, displayName: arguments[2], testMode: true)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
} else if arguments.count == 3, let endpoint = URL(string: arguments[1]),
          endpoint.scheme == "https", !arguments[2].isEmpty {
    let app = NSApplication.shared
    let delegate = LightningOverlay(endpoint: endpoint, displayName: arguments[2])
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
} else {
    fputs("Usage: lightning-overlay --list-displays | --test DISPLAY_NAME | HTTPS_ENDPOINT DISPLAY_NAME\n", stderr)
    exit(1)
}
