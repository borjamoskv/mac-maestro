import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

struct TextRegion: Encodable {
    let text: String
    let confidence: Float
    let x: CGFloat
    let y: CGFloat
    let width: CGFloat
    let height: CGFloat
}

struct WindowImage: Encodable {
    let width: Int
    let height: Int
    let png_base64: String
    let text: [TextRegion]
    let window_bounds: [CGFloat]
    let ocr_available: Bool
    let timings_ms: [String: Double]
}

struct CaptureFailure: Encodable {
    let error_code: String
    let message: String

    static let permission = CaptureFailure(
        error_code: "screen_recording_required",
        message: "The Mac Maestro process needs Screen Recording permission."
    )
    static let unavailable = CaptureFailure(
        error_code: "visual_unavailable",
        message: "Window capture requires macOS 14 or later."
    )
    static let missingWindow = CaptureFailure(
        error_code: "visual_window_unavailable",
        message: "The selected window is no longer owned by the target process."
    )
    static let capture = CaptureFailure(
        error_code: "visual_capture_failed",
        message: "Could not capture the selected window."
    )
}

func recognizeText(in image: CGImage) throws -> [TextRegion] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.automaticallyDetectsLanguage = true
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])

    let imageBounds = CGRect(x: 0, y: 0, width: 1, height: 1)
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let bounds = observation.boundingBox.intersection(imageBounds)
        guard !bounds.isEmpty else { return nil }
        // Vision's normalized origin is at the bottom left of the image.
        return TextRegion(
            text: candidate.string,
            confidence: candidate.confidence,
            x: bounds.minX,
            y: 1 - bounds.maxY,
            width: bounds.width,
            height: bounds.height
        )
    }
}

func pngData(for image: CGImage) -> Data? {
    let bytes = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(
        bytes as CFMutableData, UTType.png.identifier as CFString, 1, nil
    ) else { return nil }
    CGImageDestinationAddImage(destination, image, nil)
    guard CGImageDestinationFinalize(destination) else { return nil }
    return bytes as Data
}

@main
enum VisualCapture {
    static func emit<T: Encodable>(_ value: T) {
        guard let data = try? JSONEncoder().encode(value) else { exit(1) }
        FileHandle.standardOutput.write(data)
    }

    static func fail(_ error: CaptureFailure) -> Never {
        emit(error)
        exit(1)
    }

    static func main() async {
        let args = CommandLine.arguments
        guard args.count == 4, ["capture", "refresh"].contains(args[1]),
              let windowID = CGWindowID(args[2]), windowID != kCGNullWindowID,
              let pid = pid_t(args[3]), pid > 0 else {
            fail(.missingWindow)
        }
        guard #available(macOS 14.0, *) else { fail(.unavailable) }
        // A command-line process has no window-server connection until a CoreGraphics call
        // opens one; on macOS 26 the capture below aborts in CGS_REQUIRE_INIT without it.
        _ = CGMainDisplayID()
        guard CGPreflightScreenCaptureAccess() else { fail(.permission) }
        // Windows on other Spaces are listed only when off-screen windows are included; the
        // Python side decides which of them may be captured and never clicks them.
        let start = ProcessInfo.processInfo.systemUptime
        guard let content = try? await SCShareableContent.excludingDesktopWindows(
            true, onScreenWindowsOnly: false
        ) else { fail(CGPreflightScreenCaptureAccess() ? .capture : .permission) }
        guard let window = content.windows.first(where: {
            $0.windowID == windowID && $0.owningApplication?.processID == pid
                && $0.windowLayer == 0
        }) else { fail(.missingWindow) }

        let filter = SCContentFilter(desktopIndependentWindow: window)
        let frame = window.frame
        let contentRect = filter.contentRect
        let width = contentRect.width * CGFloat(filter.pointPixelScale)
        let height = contentRect.height * CGFloat(filter.pointPixelScale)
        guard [frame.minX, frame.minY, frame.width, frame.height, width, height].allSatisfy(\.isFinite),
              width > 0, height > 0,
              abs(frame.width - contentRect.width) <= 1,
              abs(frame.height - contentRect.height) <= 1 else { fail(.capture) }
        let scale = min(1, 1600 / max(width, height))
        let config = SCStreamConfiguration()
        config.width = max(1, Int((width * scale).rounded(.down)))
        config.height = max(1, Int((height * scale).rounded(.down)))
        config.scalesToFit = false
        // Independent output rounding must not introduce letterboxing around the click geometry.
        config.preservesAspectRatio = false
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.ignoreGlobalClipSingleWindow = true
        if #available(macOS 14.2, *) {
            config.includeChildWindows = false
        }
        guard let image = try? await SCScreenshotManager.captureImage(
            contentFilter: filter, configuration: config
        ), image.width == config.width, image.height == config.height,
              let png = pngData(for: image) else {
            fail(CGPreflightScreenCaptureAccess() ? .capture : .permission)
        }
        let captured = ProcessInfo.processInfo.systemUptime
        let text = args[1] == "capture" ? try? recognizeText(in: image) : nil
        emit(WindowImage(
            width: image.width,
            height: image.height,
            png_base64: png.base64EncodedString(),
            text: text ?? [],
            window_bounds: [frame.minX, frame.minY, frame.width, frame.height],
            ocr_available: text != nil,
            timings_ms: [
                "capture": (captured - start) * 1000,
                "ocr": (ProcessInfo.processInfo.systemUptime - captured) * 1000
            ]
        ))
    }
}
