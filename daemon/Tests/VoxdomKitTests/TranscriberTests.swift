import AVFoundation
import XCTest
@testable import VoxdomKit

final class SpeechGateTests: XCTestCase {
    func testSilenceIsNotSpeech() {
        XCTAssertFalse(SpeechGate.hasSpeech([Float](repeating: 0.001, count: 16000)))
        // Speech stands out from the quiet around it (a steady tone alone sets its own floor).
        XCTAssertTrue(SpeechGate.hasSpeech([Float](repeating: 0.001, count: 16000) + SpeechGate.tone(seconds: 1).map { $0 * 4 }))
    }

    func testLiveTranscriptIsFinalOnlyIfNothingWasSaidAfter() {
        let speech = SpeechGate.tone(seconds: 1).map { $0 * 4 }
        let quiet = [Float](repeating: 0.001, count: 8000)
        XCTAssertTrue(SpeechGate.onlySilenceAfter(speech + quiet, start: speech.count))
        XCTAssertFalse(SpeechGate.onlySilenceAfter(speech + quiet + speech, start: speech.count))
        XCTAssertTrue(SpeechGate.onlySilenceAfter(speech, start: speech.count))
    }

    func testFillerIsDropped() {
        XCTAssertTrue(SpeechGate.isFiller("Thank you."))
        XCTAssertFalse(SpeechGate.isFiller("Okay"))   // can answer a confirmation
    }

    func testRecordingConvertsPCM16() {
        let r = Recording()
        var pcm: [Int16] = [0, 16384, -32768]
        r.append(pcm16: Data(bytes: &pcm, count: 6))
        XCTAssertEqual(r.snapshot(), [0, 0.5, -1])
    }

    /// Loads the real model. Run with VOXDOM_STT_TEST=/path/to/clip.wav (16 kHz mono).
    func testRealModelTranscribes() async throws {
        guard let path = ProcessInfo.processInfo.environment["VOXDOM_STT_TEST"] else { throw XCTSkip("set VOXDOM_STT_TEST") }
        let load = try await Transcriber.shared.load()
        let f = try AVAudioFile(forReading: URL(fileURLWithPath: path), commonFormat: .pcmFormatFloat32, interleaved: false)
        let buf = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length))!
        try f.read(into: buf)
        let samples = Array(UnsafeBufferPointer(start: buf.floatChannelData![0], count: Int(buf.frameLength)))
        let t = Date()
        let text = await Transcriber.shared.transcribe(samples)
        print("load \(load)s, transcribe \(Date().timeIntervalSince(t) * 1000) ms: \(text)")
        XCTAssertTrue(text.lowercased().contains("volume"), text)
        let silent = await Transcriber.shared.transcribe([Float](repeating: 0, count: 16000))
        XCTAssertEqual(silent, "")
    }
}
