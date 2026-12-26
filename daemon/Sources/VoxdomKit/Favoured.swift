import AppKit
import FluidAudio

/// Names to expect in what is said: those on screen, apps, tabs and sites, sent by the engine at key-down.
/// Kept in memory only, never logged. The recognizer writes "Priyanta" or "Code Forces"; a second, small model
/// (Parakeet CTC 110M) then checks in the audio whether a name from the list fits better (bench/stt/RESULTS.md).
/// On its own that also turns "page" into "Paige", so a word that is spelled right is never replaced.
public enum Favoured {
    static let most = 200

    /// Which of these are worth listening for: names of two or three words, and any word that isn't an ordinary one.
    public static func terms(_ names: [String], isWord: (String) -> Bool = isWord) -> [String] {
        var out: [String] = [], seen = Set<String>()
        for name in names {
            let words = name.split(whereSeparator: \.isWhitespace).map(String.init)
            guard words.count <= 3 else { continue }
            // In small letters only ordinary words pass, not "siobhan".
            let rare = words.filter { $0.filter(\.isLetter).count >= 4 && !isWord($0.lowercased()) }
            let whole = words.count > 1 && words.allSatisfy { $0.first?.isUppercase == true }
            for t in (whole ? [words.joined(separator: " ")] : []) + rare where seen.insert(t.lowercased()).inserted { out.append(t) }
            if out.count >= most { return Array(out.prefix(most)) }
        }
        return out
    }

    /// `text` with only those changes made that replace something misspelled, or the same letters written apart.
    public static func apply(_ changes: [(words: Range<Int>, heard: String, name: String)], to text: String,
                             isWord: (String) -> Bool = isWord) -> String {
        var words = text.split(whereSeparator: \.isWhitespace).map(String.init)
        for c in changes.sorted(by: { $0.words.lowerBound > $1.words.lowerBound }) {
            guard c.words.upperBound <= words.count, !c.words.isEmpty,
                  words[c.words].joined(separator: " ") == c.heard else { continue }   // counted differently
            let same = letters(c.heard) == letters(c.name)
            guard same || words[c.words].contains(where: { !isWord($0) }) else { continue }
            let end = String(c.heard.reversed().prefix { ".,?!;:".contains($0) }.reversed())
            words.replaceSubrange(c.words, with: [c.name + end])
        }
        return words.joined(separator: " ")
    }

    private static func letters(_ s: String) -> String { s.lowercased().filter { $0.isLetter || $0.isNumber } }

    /// Spelled right, names included ("Hannah", "London"), by macOS's spelling checker.
    public static func isWord(_ s: String) -> Bool {
        var w = s.trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
        if w == w.uppercased() { w = w.capitalized }   // anything in capitals passes as an abbreviation
        if w.isEmpty { return true }
        return NSSpellChecker.shared.checkSpelling(of: w, startingAt: 0, language: "en", wrap: false,
                                                   inSpellDocumentWithTag: 0, wordCount: nil).length == 0
    }
}
