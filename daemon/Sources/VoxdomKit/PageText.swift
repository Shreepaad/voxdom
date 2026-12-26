import Foundation

/// Text from the screen is only ever text. A line that begins like one that Voxdom writes itself (a numbered element, a
/// heading, "Request:") is put in quotes. The same as `as_text` in engine/voxdom/safety/untrusted.py.
enum PageText {
    private static let ours = try! NSRegularExpression(pattern:
        #"^\s*(?:#+\s|\[-?\d+\]|---|<<<|>>>|"# +
        #"(?:page|app|tabs|media|focused|menus|shortcuts|screen|screen now|browser window|request|today|selected text|why|say|"# +
        #"every element also has actions|what the user told you before)\s*:|(?:steps so far|earlier in this conversation)\b|"# +
        #"(?-i:[a-z]+(?: "[^"]*")?:\s*$)|(?-i:\d+\. [a-z_]+\b.*->)|(?-i:[a-z_]+ (?:\d+$|\d+ "|"))|- ".*(?:-> did|; (?:asked|answered|said)):)"#,
        options: [.caseInsensitive])

    static func asText(_ line: String) -> String {
        // Without letters that nobody can see, and with wide ones made plain.
        let seen = String(String.UnicodeScalarView(line.unicodeScalars.filter { !($0.value < 32 || $0.value == 127 || (0xE0000...0xE007F).contains($0.value)) }))
        let bare = String(String.UnicodeScalarView(seen.precomposedStringWithCompatibilityMapping.unicodeScalars.filter { $0.properties.generalCategory != .format }))
        let isOurs = ours.firstMatch(in: bare, range: NSRange(bare.startIndex..., in: bare)) != nil
        return isOurs ? "text \"\(seen.trimmingCharacters(in: .whitespaces))\"" : seen
    }
}
