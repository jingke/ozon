import Foundation
import Vision

guard CommandLine.arguments.count >= 2 else { exit(2) }

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.usesLanguageCorrection = false

let image = URL(fileURLWithPath: CommandLine.arguments[1])
let handler = VNImageRequestHandler(url: image, options: [:])
do {
    try handler.perform([request])
} catch {
    exit(1)
}

// Vision returns normalised boxes with the origin at the bottom left. The
// pipeline works in top-left image coordinates, so flip the y axis here.
let observations = (request.results ?? []).sorted { first, second in
    if first.boundingBox.midY == second.boundingBox.midY {
        return first.boundingBox.minX < second.boundingBox.minX
    }
    return first.boundingBox.midY > second.boundingBox.midY
}
for observation in observations {
    guard let text = observation.topCandidates(1).first?.string else { continue }
    let box = observation.boundingBox
    let x = box.minX
    let y = 1.0 - box.minY - box.height
    print(String(format: "%.5f\t%.5f\t%.5f\t%.5f\t%@", x, y, box.width, box.height, text))
}
