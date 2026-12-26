import AVFoundation
import Foundation
import Speech

// Streams each file at real-time pace (like a held key), then measures the time from the
// end of audio to the final text: the wait the user would see after letting go.
// `--jobs FILE [list]`: clips with their own words to favour (names.py jobs); without "list" they are not given.
// PRESET=dictation uses DictationTranscriber, the only one of the two that does anything with the list.
// FAST=1 doesn't wait between chunks (only the text counts then).
@main struct Bench {
    static func main() async throws {
        var files = Array(CommandLine.arguments.dropFirst())
        var words: [String: [String]] = [:]
        if files.first == "--jobs" {
            let lines = try String(contentsOfFile: files[1], encoding: .utf8).split(separator: "\n").map { $0.components(separatedBy: "\t") }
            let list = files.last == "list"
            files = lines.map { "clips/\($0[0]).wav" }
            if list { for l in lines { words["clips/\(l[0]).wav"] = l[1].components(separatedBy: "|") } }
        }
        let fast = ProcessInfo.processInfo.environment["FAST"] != nil
        let locale = Locale(identifier: "en_US")
        print("supported:", await SpeechTranscriber.supportedLocales.contains { $0.identifier(.bcp47) == "en-US" },
              "installed:", await SpeechTranscriber.installedLocales.map { $0.identifier(.bcp47) })
        let preset = ProcessInfo.processInfo.environment["PRESET"] ?? "transcription"
        func make() -> SpeechTranscriber {
            preset == "progressive" ? SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
                                    : SpeechTranscriber(locale: locale, preset: .transcription)
        }
        let dictation = preset == "dictation"
        func makeDictation() -> DictationTranscriber { DictationTranscriber(locale: locale, preset: .shortDictation) }
        let probe: any SpeechModule = dictation ? makeDictation() : make()
        if let req = try await AssetInventory.assetInstallationRequest(supporting: [probe]) {
            print("downloading speech model…"); try await req.downloadAndInstall(); print("installed")
        }
        for path in files {
            let d = makeDictation(), s = make()
            let t: any SpeechModule = dictation ? d : s
            let analyzer = SpeechAnalyzer(modules: [t])
            guard let fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t]) else { fatalError("no format") }
            let t0 = Date()
            if let w = words[path] {
                let context = AnalysisContext()
                context.contextualStrings[.general] = w
                try await analyzer.setContext(context)
            }
            let setup = Date().timeIntervalSince(t0) * 1000
            try await analyzer.prepareToAnalyze(in: fmt)
            let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
            let conv = AVAudioConverter(from: file.processingFormat, to: fmt)!
            let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream()
            var final = ""
            let reader = Task {
                // It never calls a short dictation final: the last result is all of it.
                if dictation { for try await r in d.results { final = String(r.text.characters) } }
                else { for try await r in s.results where r.isFinal { final += String(r.text.characters) } }
            }
            try await analyzer.start(inputSequence: stream)
            let chunk: AVAudioFrameCount = 1600   // 100 ms
            while file.framePosition < file.length {
                let inBuf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: chunk)!
                try file.read(into: inBuf, frameCount: chunk)
                let out = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk * 2)!
                var done = false
                _ = conv.convert(to: out, error: nil) { _, st in if done { st.pointee = .noDataNow; return nil }; done = true; st.pointee = .haveData; return inBuf }
                cont.yield(AnalyzerInput(buffer: out))
                if !fast { try await Task.sleep(nanoseconds: 100_000_000) }
            }
            let tEnd = Date()
            cont.finish()
            try await analyzer.finalizeAndFinishThroughEndOfInput()
            _ = try? await reader.value
            let ms = Date().timeIntervalSince(tEnd) * 1000
            print(String(format: "%@\t%.0f\t%@\t%.0f", (path as NSString).lastPathComponent, ms, final.trimmingCharacters(in: .whitespaces), setup))
        }
    }
}
