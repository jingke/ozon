import Foundation
import Vision

guard CommandLine.arguments.count >= 2 else { exit(2) }

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
let languages = Array(CommandLine.arguments.dropFirst(2))
request.recognitionLanguages = languages.isEmpty ? ["en-US"] : languages
request.usesLanguageCorrection = false

let image = URL(fileURLWithPath: CommandLine.arguments[1])
let handler = VNImageRequestHandler(url: image, options: [:])
do {
    try handler.perform([request])
} catch {
    exit(1)
}

let observations = (request.results ?? []).sorted { first, second in
    if first.boundingBox.midY == second.boundingBox.midY {
        return first.boundingBox.minX < second.boundingBox.minX
    }
    return first.boundingBox.midY > second.boundingBox.midY
}
for observation in observations {
    if let text = observation.topCandidates(1).first?.string {
        print(text)
    }
}
