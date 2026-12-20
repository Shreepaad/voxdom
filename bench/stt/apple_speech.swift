import AVFoundation
import Foundation
import Speech

// Streams each file at real-time pace (like a held key), then measures the time from the
// end of audio to the final text: the wait the user would see after letting go.
@main struct Bench {
    static func main() async throws {
        let files = CommandLine.arguments.dropFirst()
        let locale = Locale(identifier: "en_US")
        print("supported:", await SpeechTranscriber.supportedLocales.contains { $0.identifier(.bcp47) == "en-US" },
              "installed:", await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) })
        let preset = ProcessInfo.processInfo.environment["PRESET"] ?? "transcription"
        func make() -> SpeechTranscriber {
            preset == "progressive" ? SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
                                    : SpeechTranscriber(locale: locale, preset: .transcription)
        }
        let probe = make()
        if let req = try await AssetInventory.assetInstallationRequest(supporting: [probe]) {
            print("downloading speech model…"); try await req.downloadAndInstall(); print("installed")
        }
        for path in files {
            let t = make()
            let analyzer = SpeechAnalyzer(modules: [t])
            guard let fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t]) else { fatalError("no format") }
            try await analyzer.prepareToAnalyze(in: fmt)
            let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
            let conv = AVAudioConverter(from: file.processingFormat, to: fmt)!
            let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream()
            var final = ""
            var firstVolatile: Double? = nil
            let tStart = Date()
            let reader = Task { for try await r in t.results { if r.isFinal { final += String(r.text.characters) } else if firstVolatile == nil { firstVolatile = Date().timeIntervalSince(tStart) } } }
            try await analyzer.start(inputSequence: stream)
            let chunk: AVAudioFrameCount = 1600   // 100 ms
            while file.framePosition < file.length {
                let inBuf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: chunk)!
                try file.read(into: inBuf, frameCount: chunk)
                let out = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk * 2)!
                var done = false
                _ = conv.convert(to: out, error: nil) { _, st in if done { st.pointee = .noDataNow; return nil }; done = true; st.pointee = .haveData; return inBuf }
                cont.yield(AnalyzerInput(buffer: out))
                try await Task.sleep(nanoseconds: 100_000_000)
            }
            let tEnd = Date()
            cont.finish()
            try await analyzer.finalizeAndFinishThroughEndOfInput()
            _ = try? await reader.value
            let ms = Date().timeIntervalSince(tEnd) * 1000
            print(String(format: "%@\t%.0f\t%@", (path as NSString).lastPathComponent, ms, final.trimmingCharacters(in: .whitespaces)))
        }
    }
}
