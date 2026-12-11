import Foundation
import ImageIO
import Vision

var results = [String: String]()
for path in CommandLine.arguments.dropFirst() {
    let url = URL(fileURLWithPath: path)
    guard
        let source = CGImageSourceCreateWithURL(url as CFURL, nil),
        let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 2400
        ] as CFDictionary)
    else { continue }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    guard (try? VNImageRequestHandler(cgImage: image).perform([request])) != nil else { continue }
    let text = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    if !text.isEmpty {
        results[url.lastPathComponent] = String(text.prefix(24000))
    }
}
if let output = try? JSONSerialization.data(withJSONObject: results) {
    FileHandle.standardOutput.write(output)
}
