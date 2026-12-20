import XCTest
@testable import VoxdomKit

final class RawFactsTests: XCTestCase {
    func testActionNamesAreShownRaw() {
        XCTAssertEqual(AXScraper.actionLabel("AXConfirm"), "confirm")
        XCTAssertEqual(AXScraper.actionLabel("AXShowMenu"), "showmenu")
        XCTAssertNil(AXScraper.actionLabel("AXScrollToVisible"))
        XCTAssertEqual(AXScraper.actionLabel("Name:Reply\nTarget:0x0\nSelector:(null)"), "\"Reply\"")
    }

    func testAContextMenuAloneDoesNotMakeSomethingClickable() {
        XCTAssertFalse(AXScraper.isActionable(["AXShowMenu", "AXScrollToVisible"]))
        XCTAssertTrue(AXScraper.isActionable(["AXPress"]))
        XCTAssertTrue(AXScraper.isActionable(["Name:Archive\nTarget:0x0"]))
    }

    func testMenuShortcutsUseTheKeyToolSyntax() {
        XCTAssertEqual(AXScraper.shortcut(char: "n", glyph: nil, modifiers: 0), "Meta+N")
        XCTAssertEqual(AXScraper.shortcut(char: "n", glyph: nil, modifiers: 1), "Meta+Shift+N")
        XCTAssertEqual(AXScraper.shortcut(char: "f", glyph: nil, modifiers: 6), "Meta+Ctrl+Alt+F")
        XCTAssertEqual(AXScraper.shortcut(char: nil, glyph: 23, modifiers: 0), "Meta+Backspace")
        XCTAssertNil(AXScraper.shortcut(char: nil, glyph: nil, modifiers: 0))
        XCTAssertNil(AXScraper.shortcut(char: "x", glyph: nil, modifiers: 8))   // no modifier at all
    }

    func testGeneratedIdentifiersAreDropped() {
        XCTAssertEqual(AXScraper.cleanIdentifier("sendButton"), "sendButton")
        XCTAssertNil(AXScraper.cleanIdentifier("_NS:123"))
        XCTAssertNil(AXScraper.cleanIdentifier("12345"))
        XCTAssertNil(AXScraper.cleanIdentifier(""))
    }

    func testElementLineCarriesTheRawFacts() {
        var e = AXElementInfo(id: 6, role: "textfield", name: "Message", value: "Hello", states: ["focused"],
                              context: nil, bounds: nil, sensitive: false, options: nil)
        e.actions = ["confirm"]
        XCTAssertEqual(AXScraper.Walker.fmt(e), "[6] textfield \"Message\" value=\"Hello\" (focused) actions=confirm")
        var b = AXElementInfo(id: 22, role: "button", name: "close button", value: nil, states: [],
                              context: nil, bounds: nil, sensitive: false, options: nil)
        b.subrole = "AXCloseButton"
        b.help = "Close this window"
        b.identifier = "closeWin"
        XCTAssertEqual(AXScraper.Walker.fmt(b), "[22] button \"close button\" subrole=AXCloseButton help=\"Close this window\" id=closeWin")
    }

    func testActionsSharedByAlmostEverythingAreListedOnce() {
        let els = (1...10).map { i -> AXElementInfo in
            var e = AXElementInfo(id: i, role: "link", name: "x", value: nil, states: [], context: nil,
                                  bounds: nil, sensitive: false, options: nil)
            e.actions = i == 1 ? ["showmenu", "confirm"] : ["showmenu"]
            return e
        }
        XCTAssertEqual(AXScraper.commonActions(els), ["showmenu"])
    }
}

final class MediaKeyTests: XCTestCase {
    func testMediaKeyNames() {
        XCTAssertEqual(Input.mediaKey("VolumeUp"), 0)
        XCTAssertEqual(Input.mediaKey("MediaVolumeUp"), 0)   // what the model tried in a real run
        XCTAssertEqual(Input.mediaKey("volume_down"), 1)
        XCTAssertEqual(Input.mediaKey("Mute"), 7)
        XCTAssertEqual(Input.mediaKey("PlayPause"), 16)
        XCTAssertNil(Input.mediaKey("Enter"))
    }
}
