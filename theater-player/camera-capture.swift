import AppKit
import AVFoundation
import CoreImage
import Foundation

final class FrameCapture: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let done = DispatchSemaphore(value: 0)
    let context = CIContext()
    let destination: URL
    let title: String
    let timezone: TimeZone
    var started = Date()
    var result: String?
    var finished = false

    init(destination: URL, title: String, timezone: TimeZone) {
        self.destination = destination
        self.title = title
        self.timezone = timezone
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard !finished, Date().timeIntervalSince(started) >= 1,
              let buffer = CMSampleBufferGetImageBuffer(sample) else { return }
        finished = true
        defer { done.signal() }
        let frame = CIImage(cvPixelBuffer: buffer)
        guard let cg = context.createCGImage(frame, from: frame.extent),
              let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: cg.width,
                                             pixelsHigh: cg.height, bitsPerSample: 8,
                                             samplesPerPixel: 4, hasAlpha: true,
                                             isPlanar: false, colorSpaceName: .deviceRGB,
                                             bytesPerRow: 0, bitsPerPixel: 0),
              let graphics = NSGraphicsContext(bitmapImageRep: bitmap) else {
            result = "Could not render camera frame"
            return
        }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = graphics
        let rect = NSRect(x: 0, y: 0, width: CGFloat(cg.width), height: CGFloat(cg.height))
        graphics.cgContext.draw(cg, in: rect)
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = timezone
        formatter.dateFormat = "yyyy-MM-dd h:mm:ss a z"
        let text = "\(formatter.string(from: Date()))  |  \(title)"
        let font = NSFont.systemFont(ofSize: max(16, min(30, CGFloat(cg.width) / 32)), weight: .semibold)
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineBreakMode = .byTruncatingTail
        let attributes: [NSAttributedString.Key: Any] = [
            .font: font, .foregroundColor: NSColor.white, .paragraphStyle: paragraph
        ]
        let height = ceil(font.ascender - font.descender + font.leading) + 20
        NSColor.black.withAlphaComponent(0.8).setFill()
        NSRect(x: 0, y: 0, width: rect.width, height: height).fill()
        (text as NSString).draw(in: NSRect(x: 10, y: 8, width: rect.width - 20, height: height - 12),
                                withAttributes: attributes)
        graphics.flushGraphics()
        NSGraphicsContext.restoreGraphicsState()
        guard let jpeg = bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.8]) else {
            result = "Could not encode camera frame"
            return
        }
        do {
            try jpeg.write(to: destination, options: .withoutOverwriting)
        } catch {
            result = "Could not save camera frame: \(error.localizedDescription)"
        }
    }
}

func fail(_ message: String) -> Never {
    fputs("\(message)\n", stderr)
    exit(1)
}

guard CommandLine.arguments.count == 4,
      let timezone = TimeZone(identifier: CommandLine.arguments[3]) else {
    fail("Usage: camera-capture DESTINATION TITLE TIMEZONE")
}
let permission = AVCaptureDevice.authorizationStatus(for: .video)
if permission == .notDetermined {
    let granted = DispatchSemaphore(value: 0)
    AVCaptureDevice.requestAccess(for: .video) { _ in granted.signal() }
    if granted.wait(timeout: .now() + 20) != .success {
        fail("Camera permission request timed out")
    }
}
guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else {
    fail("Camera access is not authorized")
}
let devices = AVCaptureDevice.devices(for: .video)
guard devices.count == 1, let camera = devices.first else {
    fail("Expected exactly one camera; found \(devices.count)")
}
let session = AVCaptureSession()
if session.canSetSessionPreset(.hd1280x720) {
    session.sessionPreset = .hd1280x720
}
let output = AVCaptureVideoDataOutput()
let capture = FrameCapture(destination: URL(fileURLWithPath: CommandLine.arguments[1]),
                           title: CommandLine.arguments[2], timezone: timezone)
do {
    let input = try AVCaptureDeviceInput(device: camera)
    guard session.canAddInput(input), session.canAddOutput(output) else {
        fail("Camera input or output is unavailable")
    }
    session.addInput(input)
    output.alwaysDiscardsLateVideoFrames = true
    output.setSampleBufferDelegate(capture, queue: DispatchQueue(label: "theater.camera.frame"))
    session.addOutput(output)
    session.startRunning()
    let status = capture.done.wait(timeout: .now() + 8)
    session.stopRunning()
    guard status == .success else { fail("Timed out waiting for camera frame") }
    if let error = capture.result { fail(error) }
} catch {
    fail("Camera setup failed: \(error.localizedDescription)")
}
