import AppKit
import Foundation

struct UpNext: Decodable {
    let title: String
    let showtime: String
    let startsAt: TimeInterval
    let estimatedEnd: String?
    let libraryId: String
    let posterUrl: String
}

struct OverlayState: Decodable {
    let upNext: UpNext?
    let promo: Promotion?
    let updatedAt: TimeInterval?
}

struct Promotion: Decodable {
    let title: String
    let showing: String
}

struct LightningState: Decodable {
    let displayName: String
    let expiresAt: TimeInterval
}

func isLightningActive(_ state: LightningState, displayName: String, now: TimeInterval) -> Bool {
    state.displayName == displayName && state.expiresAt > now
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
    private var promoBand: NSView?
    private var promoTitleLabel: NSTextField?
    private var promoShowingLabel: NSTextField?
    private var posterView: NSImageView?
    private var timer: Timer?
    private var startTime = Date()
    private var lastDisplayError: String?
    private var posterKey = ""
    private var posterRetryAfter = Date.distantPast
    private var posterLoading = false
    private let posterCache = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Caches/RGP/TheaterPlayer/Posters", isDirectory: true)
    private let lightningDirectory = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Caches/RGP/TheaterPlayer/Lightning", isDirectory: true)
    private var lightningErrors = Set<String>()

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
                                 estimatedEnd: "5:20 PM",
                                 libraryId: "", posterUrl: "")
            render(upNext: example, promo: Promotion(title: "Home Alone",
                                                    showing: "Next Showing: Saturday 3:15 PM"))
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

    private func lightningActive() -> Bool {
        let now = Date().timeIntervalSince1970
        var active = false
        for name in ["active.json", "test.json"] {
            let file = lightningDirectory.appendingPathComponent(name)
            guard FileManager.default.fileExists(atPath: file.path) else {
                lightningErrors.remove(name)
                continue
            }
            do {
                let state = try JSONDecoder().decode(LightningState.self, from: Data(contentsOf: file))
                lightningErrors.remove(name)
                if isLightningActive(state, displayName: displayName, now: now) { active = true }
            } catch {
                if lightningErrors.insert(name).inserted {
                    NSLog("Unable to read lightning state %@: %@", file.path, error.localizedDescription)
                }
            }
        }
        return active
    }

    private func render(upNext: UpNext?, promo: Promotion?) {
        let showPromo = promo != nil && !lightningActive()
        guard upNext != nil || showPromo else {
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
            let end = upNext.estimatedEnd.map { ", ends \($0.lowercased())" } ?? ""
            showtimeLabel?.stringValue = "Showtime: \(upNext.showtime.lowercased())\(end)"
            countdownLabel?.stringValue = countdownText(
                startsAt: upNext.startsAt, now: Date().timeIntervalSince1970
            )
        }
        let margin = max(24, frame.width * 0.025)
        let topMargin = max(24, frame.height * 0.04)
        let inset: CGFloat = 16
        let posterHeight: CGFloat = 180
        let posterWidth: CGFloat = 122
        let hasPoster = posterView?.image != nil
        let textX = hasPoster ? inset * 2 + posterWidth : inset
        let maxTextWidth = max(1, frame.width * 0.60 - textX - inset)
        showtimeLabel?.font = NSFont.systemFont(ofSize: 21, weight: .medium)
        let labels = [heading, titleLabel, showtimeLabel, countdownLabel].compactMap { $0 }
        let naturalWidth = labels.map { label in
            (label.stringValue as NSString).size(withAttributes: [.font: label.font!]).width
        }.max() ?? 0
        let textWidth = min(maxTextWidth, ceil(naturalWidth) + 4)
        let titleBounds = ((titleLabel?.stringValue ?? "") as NSString).boundingRect(
            with: NSSize(width: textWidth, height: 10000),
            options: [.usesLineFragmentOrigin, .usesFontLeading],
            attributes: [.font: titleLabel!.font!]
        )
        let titleHeight = min(68, max(34, ceil(titleBounds.height) + 4))
        let textHeight = 24 + 6 + titleHeight + 8 + 27 + 6 + 30
        let cardHeight = max(textHeight, hasPoster ? posterHeight : 0) + inset * 2
        let cardWidth = textX + textWidth + inset
        card?.frame = NSRect(x: margin, y: frame.height - topMargin - cardHeight,
                             width: cardWidth, height: cardHeight)
        card?.isHidden = upNext == nil
        posterView?.frame = NSRect(x: inset, y: cardHeight - inset - posterHeight,
                                   width: posterWidth, height: posterHeight)
        posterView?.isHidden = !hasPoster
        var textTop = cardHeight - inset
        heading?.frame = NSRect(x: textX, y: textTop - 24, width: textWidth, height: 24)
        textTop -= 30
        titleLabel?.frame = NSRect(x: textX, y: textTop - titleHeight, width: textWidth, height: titleHeight)
        textTop -= titleHeight + 8
        showtimeLabel?.frame = NSRect(x: textX, y: textTop - 27, width: textWidth, height: 27)
        if let label = showtimeLabel {
            var size: CGFloat = 21
            var font = NSFont.systemFont(ofSize: size, weight: .medium)
            while size > 12 && (label.stringValue as NSString).size(withAttributes: [.font: font]).width > textWidth {
                size -= 0.5
                font = NSFont.systemFont(ofSize: size, weight: .medium)
            }
            label.font = font
        }
        textTop -= 33
        countdownLabel?.frame = NSRect(x: textX, y: textTop - 30, width: textWidth, height: 30)
        promoTitleLabel?.stringValue = promo?.title ?? ""
        promoShowingLabel?.stringValue = promo?.showing ?? ""
        let promoLabels = [promoTitleLabel, promoShowingLabel].compactMap { $0 }
        let promoTextWidth = promoLabels.map { label in
            (label.stringValue as NSString).size(withAttributes: [.font: label.font!]).width
        }.max() ?? 0
        let promoWidth = min(frame.width - margin * 2, ceil(promoTextWidth) + inset * 2 + 4)
        let bandHeight: CGFloat = 96
        promoBand?.frame = NSRect(x: margin, y: margin, width: promoWidth, height: bandHeight)
        promoBand?.isHidden = !showPromo
        promoTitleLabel?.frame = NSRect(x: inset, y: 51, width: promoWidth - inset * 2, height: 36)
        promoShowingLabel?.frame = NSRect(x: inset, y: 12, width: promoWidth - inset * 2, height: 34)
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
        let band = NSView()
        band.wantsLayer = true
        band.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.72).cgColor
        band.layer?.cornerRadius = 10
        promoTitleLabel = makeLabel(size: 32, weight: .bold)
        if let font = promoTitleLabel?.font {
            promoTitleLabel?.font = NSFontManager.shared.convert(font, toHaveTrait: .italicFontMask)
        }
        promoShowingLabel = makeLabel(size: 28, weight: .regular)
        band.addSubview(promoTitleLabel!)
        band.addSubview(promoShowingLabel!)
        promoBand = band
        panel.contentView?.addSubview(background)
        panel.contentView?.addSubview(band)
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
    let lightning = LightningState(displayName: "Projector", expiresAt: 100)
    precondition(isLightningActive(lightning, displayName: "Projector", now: 99))
    precondition(!isLightningActive(lightning, displayName: "Projector", now: 100))
    precondition(!isLightningActive(lightning, displayName: "Other", now: 99))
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
