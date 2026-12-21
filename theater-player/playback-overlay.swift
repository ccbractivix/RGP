import AppKit
import Foundation

struct UpNext: Decodable {
    let title: String
    let showtime: String
    let startsAt: TimeInterval
    let libraryId: String
    let posterUrl: String
}

struct OverlayState: Decodable {
    let upNext: UpNext?
    let promo: String?
    let updatedAt: TimeInterval?
}

struct CachedPoster: Codable {
    let url: String
    let data: Data
}

func countdownText(startsAt: TimeInterval, now: TimeInterval) -> String {
    let remaining = Int(ceil(startsAt - now))
    if remaining <= 0 { return "Starts next!" }
    if remaining >= 3600 {
        let hours = remaining / 3600
        let minutes = (remaining % 3600) / 60
        return "Starts in \(hours)h \(String(format: "%02d", minutes))m"
    }
    return String(format: "Starts in %02d:%02d", remaining / 60, remaining % 60)
}

final class PlaybackOverlay: NSObject, NSApplicationDelegate {
    private let statePath: URL?
    private let displayName: String
    private let testMode: Bool
    private var window: NSWindow?
    private var card: NSView?
    private var heading: NSTextField?
    private var titleLabel: NSTextField?
    private var showtimeLabel: NSTextField?
    private var countdownLabel: NSTextField?
    private var promoLabel: NSTextField?
    private var posterView: NSImageView?
    private var timer: Timer?
    private var startTime = Date()
    private var lastDisplayError: String?
    private var posterKey = ""
    private var posterRetryAfter = Date.distantPast
    private var posterLoading = false
    private let posterCache = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Caches/RGP/TheaterPlayer/Posters", isDirectory: true)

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
            let example = UpNext(title: "Example Movie", showtime: "3:15 PM",
                                 startsAt: startTime.timeIntervalSince1970 + 450,
                                 libraryId: "", posterUrl: "")
            render(upNext: example, promo: "Next showing: Saturday at 3:15 PM")
            if Date().timeIntervalSince(startTime) >= 20 { NSApp.terminate(nil) }
            return
        }
        guard let statePath = statePath,
              let data = try? Data(contentsOf: statePath),
              let state = try? JSONDecoder().decode(OverlayState.self, from: data),
              let updatedAt = state.updatedAt,
              Date().timeIntervalSince1970 - updatedAt < 45 else {
            render(upNext: nil, promo: nil)
            return
        }
        render(upNext: state.upNext, promo: state.promo)
    }

    private func render(upNext: UpNext?, promo: String?) {
        guard upNext != nil || promo?.isEmpty == false else {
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
        if window == nil { makeWindow(frame: frame) }
        if let upNext = upNext {
            updatePoster(upNext)
            heading?.stringValue = "UP NEXT"
            titleLabel?.stringValue = upNext.title
            showtimeLabel?.stringValue = "Showtime: \(upNext.showtime)"
            countdownLabel?.stringValue = countdownText(
                startsAt: upNext.startsAt, now: Date().timeIntervalSince1970
            )
        }
        let margin = max(24, frame.width * 0.025)
        let topMargin = max(24, frame.height * 0.04)
        let cardHeight = max(180, frame.height * 0.22)
        let cardWidth = frame.width * 0.44
        let top = frame.height - topMargin
        card?.frame = NSRect(x: margin, y: top - cardHeight, width: cardWidth, height: cardHeight)
        card?.isHidden = upNext == nil
        let inset = max(12, cardHeight * 0.07)
        let posterWidth = (cardHeight - inset * 2) * 0.68
        posterView?.frame = NSRect(x: inset, y: inset, width: posterWidth, height: cardHeight - inset * 2)
        posterView?.isHidden = posterView?.image == nil
        let textX = posterView?.image == nil ? inset : inset * 2 + posterWidth
        let textWidth = max(0, cardWidth - textX - inset)
        heading?.frame = NSRect(x: textX, y: cardHeight * 0.78, width: textWidth, height: cardHeight * 0.16)
        titleLabel?.frame = NSRect(x: textX, y: cardHeight * 0.42, width: textWidth, height: cardHeight * 0.34)
        showtimeLabel?.frame = NSRect(x: textX, y: cardHeight * 0.24, width: textWidth, height: cardHeight * 0.16)
        countdownLabel?.frame = NSRect(x: textX, y: cardHeight * 0.06, width: textWidth, height: cardHeight * 0.16)
        promoLabel?.frame = NSRect(x: frame.width * 0.53, y: top - max(56, frame.height * 0.075),
                                   width: frame.width * 0.44 - margin, height: max(56, frame.height * 0.075))
        promoLabel?.stringValue = promo ?? ""
        promoLabel?.isHidden = promo?.isEmpty != false
        window?.setFrame(frame, display: true)
        if window?.isVisible == false { window?.orderFrontRegardless() }
    }

    private func makeWindow(frame: NSRect) {
        let panel = NSWindow(contentRect: frame, styleMask: [.borderless], backing: .buffered, defer: false)
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.level = .screenSaver
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        let background = NSView()
        background.wantsLayer = true
        background.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.78).cgColor
        background.layer?.cornerRadius = 10
        let image = NSImageView()
        image.imageScaling = .scaleProportionallyUpOrDown
        posterView = image
        heading = makeLabel(size: 20, weight: .semibold)
        titleLabel = makeLabel(size: 28, weight: .bold)
        titleLabel?.maximumNumberOfLines = 2
        showtimeLabel = makeLabel(size: 21, weight: .medium)
        countdownLabel = makeLabel(size: 24, weight: .semibold)
        for view in [image, heading!, titleLabel!, showtimeLabel!, countdownLabel!] as [NSView] {
            background.addSubview(view)
        }
        card = background
        promoLabel = makeLabel(size: 28, weight: .semibold)
        promoLabel?.alignment = .right
        promoLabel?.backgroundColor = NSColor.black.withAlphaComponent(0.72)
        promoLabel?.drawsBackground = true
        panel.contentView?.addSubview(background)
        panel.contentView?.addSubview(promoLabel!)
        window = panel
    }

    private func makeLabel(size: CGFloat, weight: NSFont.Weight) -> NSTextField {
        let label = NSTextField(labelWithString: "")
        label.textColor = .white
        label.isBezeled = false
        label.font = NSFont.systemFont(ofSize: size, weight: weight)
        label.lineBreakMode = .byTruncatingTail
        return label
    }

    private func updatePoster(_ show: UpNext) {
        let key = show.libraryId + "|" + show.posterUrl
        if key != posterKey {
            posterKey = key
            posterView?.image = nil
            posterLoading = false
            posterRetryAfter = .distantPast
        }
        guard posterView?.image == nil, !posterLoading, Date() >= posterRetryAfter,
              show.libraryId.range(of: "^tt[0-9]{7,8}$", options: .regularExpression) != nil,
              let url = URL(string: show.posterUrl),
              let scheme = url.scheme?.lowercased(), ["https", "http"].contains(scheme),
              url.host != nil else { return }
        let cacheFile = posterCache.appendingPathComponent(show.libraryId + ".json")
        if let data = try? Data(contentsOf: cacheFile),
           let cached = try? JSONDecoder().decode(CachedPoster.self, from: data),
           cached.url == show.posterUrl, let image = NSImage(data: cached.data) {
            posterView?.image = image
            return
        }
        posterLoading = true
        posterRetryAfter = Date().addingTimeInterval(300)
        var request = URLRequest(url: url)
        request.timeoutInterval = 10
        URLSession.shared.downloadTask(with: request) { [weak self] file, response, error in
            guard let self = self else { return }
            guard error == nil, let response = response as? HTTPURLResponse,
                  (200...299).contains(response.statusCode), let file = file,
                  let size = try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize,
                  size <= 8 * 1024 * 1024,
                  let data = try? Data(contentsOf: file), let image = NSImage(data: data) else {
                NSLog("Unable to load poster for %@: %@", show.libraryId, error?.localizedDescription ?? "invalid response")
                DispatchQueue.main.async {
                    if self.posterKey == key { self.posterLoading = false }
                }
                return
            }
            do {
                try FileManager.default.createDirectory(at: self.posterCache, withIntermediateDirectories: true)
                let cached = CachedPoster(url: show.posterUrl, data: data)
                try JSONEncoder().encode(cached).write(to: cacheFile, options: .atomic)
            } catch {
                NSLog("Unable to cache poster for %@: %@", show.libraryId, error.localizedDescription)
            }
            DispatchQueue.main.async {
                if self.posterKey == key {
                    self.posterView?.image = image
                    self.posterLoading = false
                }
            }
        }.resume()
    }
}

let arguments = CommandLine.arguments
if arguments.count == 2 && arguments[1] == "--list-displays" {
    _ = NSApplication.shared
    for screen in NSScreen.screens { print(screen.localizedName) }
} else if arguments.count == 2 && arguments[1] == "--check-countdown" {
    precondition(countdownText(startsAt: 3601, now: 0) == "Starts in 1h 00m")
    precondition(countdownText(startsAt: 3599, now: 0) == "Starts in 59:59")
    precondition(countdownText(startsAt: 0, now: 0) == "Starts next!")
    precondition(countdownText(startsAt: 0, now: 1) == "Starts next!")
    print("Countdown checks passed")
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
    fputs("Usage: playback-overlay --list-displays | --check-countdown | --test DISPLAY_NAME | --state-file FILE DISPLAY_NAME\n", stderr)
    exit(2)
}
