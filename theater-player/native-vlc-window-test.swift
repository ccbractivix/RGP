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

final class TestWindow: NSObject, NSApplicationDelegate {
    private var window: NSWindow?
    private var instance: OpaquePointer?
    private var player: OpaquePointer?
    private var timer: Timer?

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
        setView(moviePlayer, Unmanaged.passUnretained(video).toOpaque())
        guard playerPlay(moviePlayer) == 0 else { fail("Could not start movie") }
        print("Playing a 20-second movie segment. This test never requests shutdown.")
        fflush(stdout)
        timer = Timer.scheduledTimer(withTimeInterval: 25, repeats: false) { _ in
            NSApp.terminate(nil)
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        timer?.invalidate()
        if let moviePlayer = player {
            playerStop(moviePlayer)
            playerRelease(moviePlayer)
        }
        if let context = instance { vlcRelease(context) }
        dlclose(library)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = TestWindow()
app.delegate = delegate
withExtendedLifetime(delegate) { app.run() }
