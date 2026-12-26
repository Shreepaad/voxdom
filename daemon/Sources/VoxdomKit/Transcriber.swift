import FluidAudio
import Foundation
import os

/// Speech to text with Parakeet TDT v3 on the Neural Engine (FluidAudio / Core ML).
///
/// It used to run in the engine on the GPU (MLX), where it shared one queue with the language
/// model: the final transcript waited behind the screen read-ahead (3.6 s and 5.9 s in real
/// use) and ran 4x slower whenever the GPU was busy. On the Neural Engine it takes ~40 ms
/// whatever the GPU is doing (bench/stt/RESULTS.md).
public actor Transcriber {
    public static let shared = Transcriber()

    private var asr: AsrManager?
    private var layers = 0
    private var names: CtcModels?       // checks for favoured names, once it's loaded
    private var favoured: Favoured?
    private var lists = 0
    private let readyFlag = OSAllocatedUnfairLock(initialState: false)

    /// Safe to check from any thread.
    public nonisolated var isReady: Bool { readyFlag.withLock { $0 } }

    /// Loads the model (downloads it once, ~470 MB, to ~/Library/Application Support/FluidAudio;
    /// later loads are offline) and warms it. Returns the seconds it took.
    public func load() async throws -> TimeInterval {
        let t0 = Date()
        Self.keepQuiet()
        let models = try await AsrModels.downloadAndLoad(version: .v3)
        let m = AsrManager(config: .default)
        try await m.loadModels(models)
        asr = m
        layers = await m.decoderLayerCount
        _ = await run(SpeechGate.tone(seconds: 1))   // first call compiles for the chip
        readyFlag.withLock { $0 = true }
        return Date().timeIntervalSince(t0)
    }

    /// The small model that checks for names (98 MB, downloaded once like the other). Without it all works as before.
    public func loadNames() async throws {
        Self.keepQuiet()
        let m = try await CtcModels.downloadAndLoad()
        // The first check compiles for the chip.
        if let f = await Favoured(["Siobhan"], models: m) { _ = await run(SpeechGate.tone(seconds: 1), f) }
        names = m
    }

    /// FluidAudio's warnings and debug lines can have the names and what was said in them.
    static func keepQuiet() { AppLogger.minimumLevel = .error }

    /// Names to expect until the next call; none for []. See Favoured.
    public func favour(_ list: [String]) async {
        lists += 1
        let this = lists
        favoured = nil
        guard !list.isEmpty, let names else { return }
        let f = await Favoured(list, models: names)
        if this == lists { favoured = f }   // the key may have gone down again meanwhile
    }

    /// The engine's `names` message: what was on screen when the key went down, for what is being recorded.
    public func favour(message: [String: Any], for recording: Recording) async {
        guard let names = message["names"] as? [String], !names.isEmpty else { return }
        await favour(names)
        recording.forgetPartial()   // heard without them
    }

    /// 16 kHz mono samples in [-1, 1]. Returns "" unless someone actually spoke.
    public func transcribe(_ samples: [Float]) async -> String { await hear(samples).text }

    /// The same, with how it was heard before names were put right.
    public func hear(_ samples: [Float]) async -> Heard {
        guard samples.count >= 1600, SpeechGate.hasSpeech(samples) else { return Heard("") }
        let heard = await run(samples, favoured)
        return SpeechGate.isFiller(heard.text) ? Heard("") : heard
    }

    private func run(_ samples: [Float], _ favoured: Favoured? = nil) async -> Heard {
        guard let asr else { return Heard("") }
        var audio = samples
        let need = ASRConstants.minimumRequiredSamples(forSampleRate: 16000)
        if audio.count < need { audio += [Float](repeating: 0, count: need - audio.count) }
        var state = TdtDecoderState.make(decoderLayers: layers)
        // .english keeps the multilingual model to Latin letters (it once wrote English as Cyrillic).
        guard let r = try? await asr.transcribe(audio, decoderState: &state, language: .english) else { return Heard("") }
        var heard = await favoured?.corrected(r, audio: audio) ?? Heard(r.text)
        heard.text = heard.text.trimmingCharacters(in: .whitespacesAndNewlines)
        return heard
    }
}

/// What was recorded while the key is held, and the latest live transcript of it.
public final class Recording: @unchecked Sendable {
    private let lock = NSLock()
    private var samples: [Float] = []
    private var partial: (count: Int, heard: Heard)?

    public init() {}

    public func reset() { lock.withLock { samples.removeAll(keepingCapacity: true); partial = nil } }

    /// PCM16 little-endian mono 16 kHz, as AudioIn delivers it.
    public func append(pcm16 data: Data) {
        let n = data.count / 2
        var f = [Float](repeating: 0, count: n)
        data.withUnsafeBytes { raw in
            let p = raw.bindMemory(to: Int16.self)
            for i in 0..<n { f[i] = Float(Int16(littleEndian: p[i])) / 32768 }
        }
        lock.withLock { samples += f }
    }

    public func snapshot() -> [Float] { lock.withLock { samples } }
    public func forgetPartial() { lock.withLock { partial = nil } }
    public func setPartial(count: Int, _ heard: Heard) { lock.withLock { partial = (count, heard) } }
    public func latestPartial() -> (count: Int, heard: Heard)? { lock.withLock { partial } }
}

/// Cheap checks around the model, the same ones the engine used (voxdom/speech/stt.py).
public enum SpeechGate {
    static let speechRMS: Float = 0.012      // ~ -38 dBFS: quieter than this is room noise
    static let minSpeechSeconds: Float = 0.15

    /// Enough 30 ms frames clearly above the noise floor.
    public static func hasSpeech(_ a: [Float]) -> Bool {
        let win = 480
        let n = a.count / win
        guard n > 0 else { return false }
        var rms = [Float](repeating: 0, count: n)
        for i in 0..<n {
            var s: Float = 0
            for j in (i * win)..<((i + 1) * win) { s += a[j] * a[j] }
            rms[i] = (s / Float(win)).squareRoot()
        }
        let floor = rms.sorted()[Int(Float(n - 1) * 0.2)]
        let voiced = rms.filter { $0 > max(speechRMS, floor * 3) }.count
        return Float(voiced * win) / 16000 >= minSpeechSeconds
    }

    /// True if nothing but silence came after sample `start`, so a live transcript is final.
    public static func onlySilenceAfter(_ a: [Float], start: Int) -> Bool {
        guard start < a.count else { return true }
        let tail = a[start...]
        if tail.count < 1600 { return true }   // < 0.1 s of new audio
        func rms<C: Collection>(_ x: C) -> Float where C.Element == Float {
            x.isEmpty ? 0 : (x.reduce(0) { $0 + $1 * $1 } / Float(x.count)).squareRoot()
        }
        let win = 800   // loudest 50 ms window in the tail, against the speech level
        var peak: Float = 0
        var i = tail.startIndex
        while i + win <= tail.endIndex {
            peak = max(peak, rms(a[i..<(i + win)]))
            i += win
        }
        return peak < max(0.012, 0.2 * rms(a[..<start]))
    }

    // Never include yes/no words: "okay" or "yeah" can be the answer to a confirmation.
    static let filler: Set<String> = ["", "you", "thank you", "thanks for watching", "bye", "um", "uh", "hmm",
                                      "mm", "and", "so", "the", "a", "oh"]

    /// A cough or breath transcribed as a filler word is not a command.
    public static func isFiller(_ text: String) -> Bool {
        filler.contains(text.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: " .!?,")))
    }

    static func tone(seconds: Double) -> [Float] {
        (0..<Int(16000 * seconds)).map { 0.05 * sin(2 * .pi * 220 * Float($0) / 16000) }
    }
}
