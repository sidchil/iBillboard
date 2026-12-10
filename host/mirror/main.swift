// ibb-mirror: captures a screen for iBillboard and writes its frames to stdout.
//
//   ibb-mirror list                    screens as JSON lines on stdout
//   ibb-mirror virtual W H FPS OW OH   add a W×H virtual display ("iBillboard") and capture it
//   ibb-mirror display ID FPS OW OH    capture an existing screen
//
// Frames are captured at OW×OH and written as: "IBBF", width, height (little-endian UInt32),
// then width*height*4 bytes of BGRA. Status goes to stderr as JSON lines. The helper exits
// when stdin closes, so the virtual display never outlives the host server.
import Foundation
import CoreGraphics
import CoreMedia
import CoreVideo
import ScreenCaptureKit

setvbuf(stdout, nil, _IOFBF, 1 << 20)
func status(_ obj: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: d, encoding: .utf8) {
        FileHandle.standardError.write((s + "\n").data(using: .utf8)!)
    }
}
func fail(_ msg: String) -> Never { status(["error": msg]); exit(1) }

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: ibb-mirror list | virtual W H FPS OW OH | display ID FPS OW OH") }

// While capturing, exit when the host goes away (its end of our stdin closes).
func exitWithHost() {
    Thread.detachNewThread {
        var b = [UInt8](repeating: 0, count: 64)
        while read(0, &b, 64) > 0 {}
        exit(0)
    }
}

func shareable() async throws -> SCShareableContent {
    try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
}

final class Output: NSObject, SCStreamOutput, SCStreamDelegate {
    var sent = 0
    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sb.isValid, let px = sb.imageBuffer else { return }
        if let att = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
           let raw = att[.status] as? Int, raw != SCFrameStatus.complete.rawValue { return }
        CVPixelBufferLockBaseAddress(px, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(px, .readOnly) }
        let w = CVPixelBufferGetWidth(px), h = CVPixelBufferGetHeight(px), bpr = CVPixelBufferGetBytesPerRow(px)
        guard let base = CVPixelBufferGetBaseAddress(px) else { return }
        var head = Data("IBBF".utf8)
        for v in [UInt32(w), UInt32(h)] { withUnsafeBytes(of: v.littleEndian) { head.append(contentsOf: $0) } }
        head.withUnsafeBytes { _ = fwrite($0.baseAddress, 1, head.count, stdout) }
        if bpr == w * 4 {
            fwrite(base, 1, w * h * 4, stdout)
        } else {
            for y in 0..<h { fwrite(base + y * bpr, 1, w * 4, stdout) }
        }
        if fflush(stdout) != 0 { exit(0) }
        sent += 1
        if sent == 1 { status(["capturing": true, "w": w, "h": h]) }
    }
    func stream(_ stream: SCStream, didStopWithError error: Error) { fail("capture stopped: \(error.localizedDescription)") }
}

func capture(displayID: CGDirectDisplayID, fps: Int, ow: Int, oh: Int) async {
    var target: SCDisplay?
    for _ in 0..<40 {  // a new virtual display takes a moment to show up
        do {
            target = try await shareable().displays.first { $0.displayID == displayID }
        } catch {
            fail("no permission to record the screen: allow it in System Settings > Privacy & Security > Screen & System Audio Recording, then try again (\(error.localizedDescription))")
        }
        if target != nil { break }
        try? await Task.sleep(nanoseconds: 100_000_000)
    }
    guard let display = target else { fail("screen \(displayID) not found") }
    let cfg = SCStreamConfiguration()
    cfg.width = ow
    cfg.height = oh
    cfg.pixelFormat = kCVPixelFormatType_32BGRA
    cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(max(1, fps)))
    cfg.queueDepth = 3
    cfg.showsCursor = true
    cfg.scalesToFit = true
    let out = Output()
    let stream = SCStream(filter: SCContentFilter(display: display, excludingWindows: []), configuration: cfg, delegate: out)
    do {
        try stream.addStreamOutput(out, type: .screen, sampleHandlerQueue: DispatchQueue(label: "frames"))
        try await stream.startCapture()
    } catch {
        fail("could not start capture: \(error.localizedDescription)")
    }
    objc_setAssociatedObject(stream, "o", out, .OBJC_ASSOCIATION_RETAIN)
    keep.append(stream)
}
var keep: [AnyObject] = []

func num(_ i: Int) -> Int { guard args.count > i, let v = Int(args[i]), v > 0 else { fail("bad argument \(i)") }; return v }

switch args[1] {
case "list":  // needs no permission
    var ids = [CGDirectDisplayID](repeating: 0, count: 16)
    var n: UInt32 = 0
    CGGetActiveDisplayList(16, &ids, &n)
    for id in ids.prefix(Int(n)) {
        let b = CGDisplayBounds(id)
        let line: [String: Any] = ["id": id, "w": Int(b.width), "h": Int(b.height), "main": CGDisplayIsMain(id) != 0,
                                   "builtin": CGDisplayIsBuiltin(id) != 0, "ibb": CGDisplayVendorNumber(id) == 0x1BB0]
        print(String(data: try! JSONSerialization.data(withJSONObject: line), encoding: .utf8)!)
    }
    exit(0)
case "virtual":
    exitWithHost()
    let w = num(2), h = num(3), fps = num(4), ow = num(5), oh = num(6)
    let desc = CGVirtualDisplayDescriptor()
    desc.setDispatchQueue(DispatchQueue.main)
    desc.name = "iBillboard"
    desc.maxPixelsWide = UInt32(w)
    desc.maxPixelsHigh = UInt32(h)
    desc.sizeInMillimeters = CGSize(width: Double(w) * 0.25, height: Double(h) * 0.25)  // ~100 dpi
    desc.vendorID = 0x1BB0
    desc.productID = 0x0001
    desc.serialNum = 0x0001
    desc.terminationHandler = { _, _ in fail("virtual display went away") }
    guard let display = CGVirtualDisplay(descriptor: desc) else { fail("could not create the virtual display") }
    let settings = CGVirtualDisplaySettings()
    settings.hiDPI = 0
    settings.modes = [CGVirtualDisplayMode(width: UInt32(w), height: UInt32(h), refreshRate: 60)]
    guard display.displayID != 0, display.apply(settings) else { fail("could not create the virtual display") }
    keep.append(display)
    status(["display": display.displayID, "w": w, "h": h])
    Task { await capture(displayID: display.displayID, fps: fps, ow: ow, oh: oh) }
case "display":
    exitWithHost()
    let id = CGDirectDisplayID(num(2))
    status(["display": id])
    Task { await capture(displayID: id, fps: num(3), ow: num(4), oh: num(5)) }
default:
    fail("unknown command \(args[1])")
}
RunLoop.main.run()
