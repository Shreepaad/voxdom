import XCTest
@testable import VoxdomKit

final class TypeChunkTests: XCTestCase {
    /// Text goes out 16 units at a time; an emoji is two units and used to be cut in half.
    func testEmojiIsNeverSplit() {
        for text in ["See you tonight👍", "👍👍👍👍👍👍👍👍👍 a👍👍👍👍👍👍👍👍", "plain text, longer than one event", ""] {
            let all = Array(text.utf16)
            var i = 0, out = ""
            while i < all.count {
                let c = Input.chunk(all, from: i)
                XCTAssertFalse(c.isEmpty)
                out += String(decoding: c, as: UTF16.self)   // half an emoji decodes to a replacement mark
                i += c.count
            }
            XCTAssertEqual(out, text)
        }
    }
}
