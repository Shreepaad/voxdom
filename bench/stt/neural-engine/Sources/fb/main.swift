import AVFoundation
import CoreML
import FluidAudio
import Foundation

// Parakeet on the Neural Engine. Prints: clip, ms, text (same format as the other tests).
let args = Array(CommandLine.arguments.dropFirst())
let version: AsrModelVersion = args[0] == "v2" ? .v2 : .v3
let t0 = Date()
let models = try await AsrModels.downloadAndLoad(version: version)
let asr = AsrManager(config: .default)
try await asr.loadModels(models)
FileHandle.standardError.write("loaded in \(Date().timeIntervalSince(t0))s\n".data(using: .utf8)!)
let warm = URL(fileURLWithPath: args[1])
var s0 = TdtDecoderState.make(decoderLayers: await asr.decoderLayerCount)
_ = try await asr.transcribe(warm, decoderState: &s0)
for path in args.dropFirst() {
    let url = URL(fileURLWithPath: path)
    var st = TdtDecoderState.make(decoderLayers: await asr.decoderLayerCount)
    let t = Date()
    let r = try await asr.transcribe(url, decoderState: &st, language: ProcessInfo.processInfo.environment["EN"] != nil ? .english : nil)
    print("\(url.lastPathComponent)\t\(Int(Date().timeIntervalSince(t) * 1000))\t\(r.text)")
}
