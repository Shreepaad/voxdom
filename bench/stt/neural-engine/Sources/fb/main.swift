import AVFoundation
import CoreML
import FluidAudio
import Foundation

// Parakeet on the Neural Engine. Prints: clip, ms, text (same format as the other tests), and with favoured words
// the ms to set up the list.
// fb v3 clip.wav…                    as it is
// fb v3 --jobs FILE bias [BOOST]     each clip with its own words (names.py jobs), favoured while decoding
// fb v3 --jobs FILE ctc              … checked afterwards with a second, smaller model (Parakeet CTC 110M)
// fb v3 --jobs FILE app              … as the app does it: only unusual names, and never instead of a word spelled right
// fb v3 --jobs FILE none             the same clips without the list
let args = Array(CommandLine.arguments.dropFirst())
let env = ProcessInfo.processInfo.environment
func log(_ s: String) { FileHandle.standardError.write((s + "\n").data(using: .utf8)!) }
func megabytes() -> Int {
    var info = task_vm_info_data_t()
    var n = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / 4)
    _ = withUnsafeMutablePointer(to: &info) { p in
        p.withMemoryRebound(to: integer_t.self, capacity: Int(n)) { task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &n) }
    }
    return Int(info.phys_footprint / 1_048_576)
}
func samples(_ path: String) throws -> [Float] {
    let f = try AVAudioFile(forReading: URL(fileURLWithPath: path))   // 16 kHz mono
    let b = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length))!
    try f.read(into: b)
    return Array(UnsafeBufferPointer(start: b.floatChannelData![0], count: Int(b.frameLength)))
}

let version: AsrModelVersion = args[0] == "v2" ? .v2 : .v3
let t0 = Date()
let models = try await AsrModels.downloadAndLoad(version: version)
let asr = AsrManager(config: .default)
try await asr.loadModels(models)
let layers = await asr.decoderLayerCount
log("loaded in \(Date().timeIntervalSince(t0))s, \(megabytes()) MB")
let english: Language? = env["EN"] != nil || args.contains("--jobs") ? .english : nil

func hear(_ audio: [Float]) async throws -> ASRResult {
    var a = audio
    let need = ASRConstants.minimumRequiredSamples(forSampleRate: 16000)
    if a.count < need { a += [Float](repeating: 0, count: need - a.count) }
    var st = TdtDecoderState.make(decoderLayers: layers)
    return try await asr.transcribe(a, decoderState: &st, language: english)
}
_ = try await hear([Float](repeating: 0.01, count: 32000))

if let j = args.firstIndex(of: "--jobs") {
    let mode = args[j + 2], boost = args.count > j + 3 ? Float(args[j + 3]) : nil
    let ctc = ["ctc", "app"].contains(mode) ? try await CtcModels.downloadAndLoad() : nil
    for line in try String(contentsOfFile: args[j + 1], encoding: .utf8).split(separator: "\n") {
        let f = line.components(separatedBy: "\t")
        let words = f[1].split(separator: "|").map(String.init)
        let terms = (mode == "app" ? Favoured.terms(words) : words).map { CustomVocabularyTerm(text: $0, weight: mode == "bias" ? boost : nil) }
        let audio = try samples("clips/\(f[0]).wav")
        var t = Date()   // setting up the list counts apart
        var session: VocabularyBoostingSession?
        if mode == "bias" { await asr.setCustomVocabulary(terms) }
        if let ctc { session = try await VocabularyBoostingSession(vocabulary: CustomVocabularyContext(terms: terms), ctcModels: ctc,
            thresholds: .init(minSimilarity: env["SIM"].flatMap(Float.init))) }
        let setup = Date().timeIntervalSince(t) * 1000
        t = Date()
        let r = try await hear(audio)
        var text = r.text, changes = ""
        if mode == "app", !(session?.hasCTCRescoringCandidates(text: text, tokenTimings: r.tokenTimings ?? []) ?? false) { session = nil }
        if let session, let better = await session.rescore(text: text, tokenTimings: r.tokenTimings ?? [], audioSamples: audio) {
            text = mode == "app" ? Favoured.apply(better.replacements.filter(\.shouldReplace).compactMap { c in
                c.wordRange.map { ($0, c.originalWord, c.replacementWord ?? c.originalWord) }
            }, to: text) : better.text
            // For trying out rules in names.py: which words, for what, and the scores.
            changes = better.replacements.filter(\.shouldReplace).map {
                "\($0.wordRange.map { "\($0.lowerBound)-\($0.upperBound)" } ?? "?")=\($0.originalWord)=\($0.replacementWord ?? "")=\($0.originalScore)=\($0.replacementScore ?? 0)"
            }.joined(separator: "|")
        }
        print("\(f[0])\t\(Int(Date().timeIntervalSince(t) * 1000))\t\(text)\t\(Int(setup))\t\(r.text)\t\(changes)")
    }
} else {
    for path in args.dropFirst() {
        let audio = try samples(path)
        let t = Date()
        let r = try await hear(audio)
        print("\((path as NSString).lastPathComponent)\t\(Int(Date().timeIntervalSince(t) * 1000))\t\(r.text)")
    }
}
log("\(megabytes()) MB at the end")
