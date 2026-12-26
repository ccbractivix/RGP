import AppKit
import Darwin
import Foundation

typealias VLCNew = @convention(c) (Int32, UnsafePointer<UnsafePointer<CChar>?>?) -> OpaquePointer?
typealias VLCRelease = @convention(c) (OpaquePointer?) -> Void
typealias VLCMediaNew = @convention(c) (OpaquePointer?, UnsafePointer<CChar>?) -> OpaquePointer?
typealias VLCMediaOption = @convention(c) (OpaquePointer?, UnsafePointer<CChar>?) -> Void
typealias VLCPlayerNew = @convention(c) (OpaquePointer?) -> OpaquePointer?
typealias VLCSetView = @convention(c) (OpaquePointer?, UnsafeMutableRawPointer?) -> Void
typealias VLCPlay = @convention(c) (OpaquePointer?) -> Int32
typealias VLCEventManager = @convention(c) (OpaquePointer?) -> OpaquePointer?
typealias VLCEventCallback = @convention(c) (UnsafeRawPointer?, UnsafeMutableRawPointer?) -> Void
typealias VLCEventAttach = @convention(c) (OpaquePointer?, Int32, VLCEventCallback, UnsafeMutableRawPointer?) -> Int32
typealias VLCEventDetach = @convention(c) (OpaquePointer?, Int32, VLCEventCallback, UnsafeMutableRawPointer?) -> Void
typealias VLCHasVideo = @convention(c) (OpaquePointer?) -> UInt32

func fail(_ message: String) -> Never {
    fputs("\(message)\n", stderr)
    exit(1)
}

guard CommandLine.arguments.count == 3 else {
    fail("Usage: native-vlc-window-test MOVIE DISPLAY_NAME")
}
let movie = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
var isDirectory: ObjCBool = false
guard FileManager.default.fileExists(atPath: movie.path, isDirectory: &isDirectory),
      !isDirectory.boolValue else {
    fail("Movie file is unavailable")
}
let displayName = CommandLine.arguments[2]
let libraryPath = "/Applications/VLC.app/Contents/MacOS/lib/libvlc.dylib"
guard let library = dlopen(libraryPath, RTLD_NOW | RTLD_GLOBAL) else {
    fail("Unable to load VLC library; check the library environment")
}

func symbol<T>(_ name: String, _ type: T.Type) -> T {
    guard let address = dlsym(library, name) else { fail("Missing VLC symbol: \(name)") }
    return unsafeBitCast(address, to: type)
}

let vlcNew = symbol("libvlc_new", VLCNew.self)
let vlcRelease = symbol("libvlc_release", VLCRelease.self)
let mediaNew = symbol("libvlc_media_new_path", VLCMediaNew.self)
let mediaOption = symbol("libvlc_media_add_option", VLCMediaOption.self)
let mediaRelease = symbol("libvlc_media_release", VLCRelease.self)
let playerNew = symbol("libvlc_media_player_new_from_media", VLCPlayerNew.self)
let playerRelease = symbol("libvlc_media_player_release", VLCRelease.self)
let setView = symbol("libvlc_media_player_set_nsobject", VLCSetView.self)
let playerPlay = symbol("libvlc_media_player_play", VLCPlay.self)
let playerStop = symbol("libvlc_media_player_stop", VLCRelease.self)
let eventManager = symbol("libvlc_media_player_event_manager", VLCEventManager.self)
let eventAttach = symbol("libvlc_event_attach", VLCEventAttach.self)
let eventDetach = symbol("libvlc_event_detach", VLCEventDetach.self)
let hasVideo = symbol("libvlc_media_player_has_vout", VLCHasVideo.self)
let eventCodes: [Int32] = [0x104, 0x105, 0x106, 0x109, 0x10a]

let eventCallback: VLCEventCallback = { event, context in
    guard let event = event, let context = context else { return }
    let code = event.load(as: Int32.self)
    let object = Unmanaged<TestWindow>.fromOpaque(context).takeUnretainedValue()
    DispatchQueue.main.async { object.received(code) }
}

final class TestWindow: NSObject, NSApplicationDelegate {
    private var window: NSWindow?
    private var instance: OpaquePointer?
    private var player: OpaquePointer?
    private var timer: Timer?
    private var videoTimer: Timer?
    private var events: OpaquePointer?
    private var attached: [Int32] = []
    private var startedAt: Date?
    private var reachedEnd = false
    private var interrupted = false
    private var errored = false
    private var sawVideoOutput = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let screens = NSScreen.screens.filter { $0.localizedName == displayName }
        guard screens.count == 1, let screen = screens.first else {
            fail("Expected one display named \(displayName); found \(screens.count)")
        }
        let panel = NSWindow(contentRect: screen.frame, styleMask: [.borderless],
                             backing: .buffered, defer: false, screen: screen)
        let video = NSView(frame: NSRect(origin: .zero, size: screen.frame.size))
        video.autoresizingMask = [.width, .height]
        panel.contentView = video
        panel.backgroundColor = .black
        panel.setFrame(screen.frame, display: true)
        panel.makeKeyAndOrderFront(nil)
        window = panel
        NSApp.activate(ignoringOtherApps: true)

        guard let context = vlcNew(0, nil) else { fail("Could not initialize LibVLC") }
        instance = context
        guard let media = movie.path.withCString({ mediaNew(context, $0) }) else {
            fail("Could not open movie")
        }
        ":start-time=30".withCString { mediaOption(media, $0) }
        ":stop-time=50".withCString { mediaOption(media, $0) }
        guard let moviePlayer = playerNew(media) else {
            mediaRelease(media)
            fail("Could not create movie player")
        }
        mediaRelease(media)
        player = moviePlayer
        guard let manager = eventManager(moviePlayer) else { fail("Could not obtain VLC event manager") }
        events = manager
        let contextPointer = Unmanaged.passUnretained(self).toOpaque()
        for code in eventCodes {
            guard eventAttach(manager, code, eventCallback, contextPointer) == 0 else {
                fail("Could not subscribe to VLC event \(code)")
            }
            attached.append(code)
        }
        setView(moviePlayer, Unmanaged.passUnretained(video).toOpaque())
        guard playerPlay(moviePlayer) == 0 else { fail("Could not start movie") }
        print("Playing a 20-second movie segment. This test never requests shutdown.")
        fflush(stdout)
        videoTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            guard let self = self, let moviePlayer = self.player else { return }
            if hasVideo(moviePlayer) > 0 { self.sawVideoOutput = true }
        }
        timer = Timer.scheduledTimer(withTimeInterval: 25, repeats: false) { _ in
            NSApp.terminate(nil)
        }
    }

    func received(_ code: Int32) {
        switch code {
        case 0x104:
            print("VLC event: playing")
            if reachedEnd { interrupted = true }
            if startedAt == nil { startedAt = Date() }
        case 0x105:
            print("VLC event: paused")
            interrupted = true
        case 0x106:
            print("VLC event: stopped")
            if !reachedEnd { interrupted = true }
        case 0x109:
            print("VLC event: end")
            reachedEnd = true
        case 0x10a:
            print("VLC event: error")
            errored = true
        default:
            break
        }
        fflush(stdout)
    }

    func applicationWillTerminate(_ notification: Notification) {
        timer?.invalidate()
        videoTimer?.invalidate()
        print("Video output observed: \(sawVideoOutput)")
        print("End observed: \(reachedEnd && startedAt != nil && !interrupted && !errored)")
        print("Diagnostic only: neither output nor end events prove guests saw or heard the movie.")
        fflush(stdout)
        if let moviePlayer = player {
            if let manager = events {
                let contextPointer = Unmanaged.passUnretained(self).toOpaque()
                for code in attached { eventDetach(manager, code, eventCallback, contextPointer) }
            }
            playerStop(moviePlayer)
            playerRelease(moviePlayer)
        }
        if let context = instance { vlcRelease(context) }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = TestWindow()
app.delegate = delegate
withExtendedLifetime(delegate) { app.run() }
