import AppKit
import FluidAudio

/// What was said, and if names in it were put right, how it was heard first: that may have been someone else's name.
public struct Heard: Sendable, Equatable {
    public struct Change: Sendable, Equatable { let heard, name: String }
    public var text: String
    var first = "", changes: [Change] = []

    public init(_ text: String) { self.text = text }
    init(_ text: String, first: String, changes: [Change]) { (self.text, self.first, self.changes) = (text, first, changes) }

    /// `heard` in the message to the engine; nil if nothing was changed.
    public var message: [String: Any]? {
        changes.isEmpty ? nil : ["text": first, "changes": changes.map { [$0.heard, $0.name] }]
    }
}

/// Names to expect in what is said: apps, sites and those on screen, sent by the engine at key-down.
/// Kept in memory only, never logged. The recognizer writes "Priyanta" or "Code Forces"; a second, small model
/// (Parakeet CTC 110M) then checks in the audio whether a name from the list fits better (bench/stt/RESULTS.md).
/// On its own that also turns "page" into "Paige", so words that are spelled right are never replaced.
public struct Favoured: Sendable {
    static let most = 200   // checking more takes longer after the key is let go

    let session: VocabularyBoostingSession

    /// nil if there's nothing worth listening for.
    public init?(_ names: [String], models: CtcModels) async {
        let terms = await Self.terms(names).map { CustomVocabularyTerm(text: $0) }
        guard !terms.isEmpty, let s = try? await VocabularyBoostingSession(
            vocabulary: CustomVocabularyContext(terms: terms), ctcModels: models) else { return nil }
        session = s
    }

    /// What was heard, with the names in it put right.
    public func corrected(_ heard: ASRResult, audio: [Float]) async -> Heard {
        let timings = heard.tokenTimings ?? []
        guard session.hasCTCRescoringCandidates(text: heard.text, tokenTimings: timings),
              let r = await session.rescore(text: heard.text, tokenTimings: timings, audioSamples: audio)
        else { return Heard(heard.text) }
        return await Self.apply(r.replacements.filter(\.shouldReplace).compactMap { c in
            c.wordRange.map { ($0, c.originalWord, c.replacementWord ?? c.originalWord) }
        }, to: heard.text)
    }

    /// Which of these are worth listening for: names of two or three words, and any word that isn't an ordinary one.
    static func terms(_ names: [String], misspelled: ([String]) async -> Set<String> = misspelled) async -> [String] {
        let names = names.map { $0.split(whereSeparator: \.isWhitespace).map(String.init) }.filter { 1...3 ~= $0.count }
        // In small letters only ordinary words pass, not "siobhan".
        let rare = await misspelled(names.joined().filter { $0.filter(\.isLetter).count >= 4 }.map { $0.lowercased() })
        var out: [String] = [], seen = Set<String>()
        for words in names {
            let whole = words.count > 1 && words.allSatisfy { $0.first?.isUppercase == true }
            for t in (whole ? [words.joined(separator: " ")] : []) + words.filter({ rare.contains($0.lowercased()) })
            where seen.insert(t.lowercased()).inserted { out.append(t) }
        }
        return Array(out.prefix(most))
    }

    /// `text` with only those changes made that replace something misspelled, or the same letters written apart.
    static func apply(_ changes: [(words: Range<Int>, heard: String, name: String)], to text: String,
                      misspelled: ([String]) async -> Set<String> = misspelled) async -> Heard {
        var words = text.split(whereSeparator: \.isWhitespace).map(String.init)
        let letters = { (s: String) in s.lowercased().filter { $0.isLetter || $0.isNumber } }
        var made: [Heard.Change] = []
        for c in changes.sorted(by: { $0.words.lowerBound > $1.words.lowerBound }) {
            guard !c.words.isEmpty, c.words.upperBound <= words.count,
                  words[c.words].joined(separator: " ") == c.heard else { continue }   // counted differently
            if letters(c.heard) != letters(c.name) {
                // Anything in capitals passes as an abbreviation.
                let said = words[c.words].map { $0 == $0.uppercased() ? $0.capitalized : $0 }
                if await misspelled(said).isEmpty { continue }
            }
            let end = String(c.heard.reversed().prefix { ".,?!;:".contains($0) }.reversed())
            words.replaceSubrange(c.words, with: [c.name + end])
            made.insert(.init(heard: String(c.heard.dropLast(end.count)), name: c.name), at: 0)
        }
        return made.isEmpty ? Heard(text) : Heard(words.joined(separator: " "), first: text, changes: made)
    }

    /// Those that macOS's spelling checker doesn't know. It knows common names ("Hannah", "London").
    static func misspelled(_ words: [String]) async -> Set<String> {
        var out = Set<String>()
        for start in stride(from: 0, to: words.count, by: 100) {   // 4 ms each: the main thread has more to do
            out.formUnion(await check(words[start..<min(start + 100, words.count)].joined(separator: "\n")))
        }
        return out
    }

    @MainActor private static func check(_ text: String) -> Set<String> {
        var out = Set<String>(), at = 0
        let text = text as NSString
        while at < text.length {
            let r = NSSpellChecker.shared.checkSpelling(of: text as String, startingAt: at, language: "en", wrap: false,
                                                        inSpellDocumentWithTag: 0, wordCount: nil)
            if r.length == 0 { break }
            out.insert(text.substring(with: r))
            at = r.location + r.length
        }
        return out
    }
}
