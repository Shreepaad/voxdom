import FluidAudio
import Foundation
import os

/// Spoken replies with Kokoro on the Neural Engine (FluidAudio, the "legacy" chain: on macOS 27
/// it runs without the GPU). Same voice as before (af_heart, speed 1.1).
///
/// It used to run in the engine on the GPU (MLX), taking GPU time from the model whenever
/// Voxdom talked while it worked, and slowing 2-5x when the GPU was busy. Here it takes
/// 40-150 ms a phrase either way (bench/tts/RESULTS.md).
public actor Voice {
    public static let shared = Voice()
    public static let sampleRate: Double = 24000
    static let speed: Float = 1.1

    private var tts: KokoroAneManager?
    private let readyFlag = OSAllocatedUnfairLock(initialState: false)

    public nonisolated var isReady: Bool { readyFlag.withLock { $0 } }

    /// Loads the model (downloads it once to ~/Library/Application Support/FluidAudio; later
    /// loads are offline) and warms it. Returns the seconds it took.
    public func load() async throws -> TimeInterval {
        let t0 = Date()
        let m = KokoroAneManager(version: .legacy)   // v3 stalled 12 s on its first longer sentence
        try await m.initialize()
        _ = try await m.synthesizeDetailed(text: "Ready.", speed: Self.speed)
        tts = m
        readyFlag.withLock { $0 = true }
        return Date().timeIntervalSince(t0)
    }

    /// 24 kHz mono float samples; empty if it couldn't speak this.
    public func synth(_ text: String) async -> [Float] {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let tts, !t.isEmpty else { return [] }
        return (try? await tts.synthesizeDetailed(text: t, speed: Self.speed))?.samples ?? []
    }
}
