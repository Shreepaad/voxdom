import FluidAudio
import Foundation

// Kokoro on the Neural Engine. Usage: kb legacy|v3 phrases.txt [out.wav-dir]
// Prints: ms to synthesize, seconds of audio, text.
let args = CommandLine.arguments
let version: KokoroAneVersion = args[1] == "v3" ? .v3 : .legacy
let lines = try String(contentsOfFile: args[2], encoding: .utf8).split(separator: "\n").map(String.init)
let t0 = Date()
let tts = KokoroAneManager(version: version)
try await tts.initialize()
_ = try await tts.synthesizeDetailed(text: "Ready.", speed: 1.1)
FileHandle.standardError.write("loaded in \(Date().timeIntervalSince(t0))s\n".data(using: .utf8)!)
for (i, line) in lines.enumerated() {
    let t = Date()
    let r = try await tts.synthesizeDetailed(text: line, speed: 1.1)
    let ms = Date().timeIntervalSince(t) * 1000
    print(String(format: "%.0f\t%.2f\t%@", ms, Double(r.samples.count) / Double(r.sampleRate), line))
    if args.count > 3 {
        let wav = try await tts.synthesize(text: line, speed: 1.1)
        try wav.write(to: URL(fileURLWithPath: "\(args[3])/\(args[1])_\(i).wav"))
    }
}
