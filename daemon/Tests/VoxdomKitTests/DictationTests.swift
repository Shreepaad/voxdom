import Carbon.HIToolbox
import XCTest
@testable import VoxdomKit

final class DictationTests: XCTestCase {
    /// Dictated text doesn't stick to the word before the cursor, and gets no space where none belongs.
    func testSpaceBeforeDictatedText() {
        XCTAssertEqual(AXActions.spaced("And more", after: "Hello.", at: 6), " And more")
        XCTAssertEqual(AXActions.spaced("And more", after: "Hello. ", at: 7), "And more")
        XCTAssertEqual(AXActions.spaced("Hi", after: "", at: 0), "Hi")
        XCTAssertEqual(AXActions.spaced("world", after: "(", at: 1), "world")
        XCTAssertEqual(AXActions.spaced(", then", after: "Hello", at: 5), ", then")
        XCTAssertEqual(AXActions.spaced("x", after: "ab", at: 9), "x")   // a caret past the text it reports
    }

    func testTextIsOnlySentWhereItCanGo() {
        XCTAssertTrue(AXActions.takesText("AXTextArea", editable: true))
        XCTAssertTrue(AXActions.takesText("", editable: false))   // an app that doesn't say
        XCTAssertFalse(AXActions.takesText("AXRow", editable: false))
        XCTAssertFalse(AXActions.takesText("AXWebArea", editable: false))
        XCTAssertTrue(AXActions.takesText("AXWebArea", editable: true))
    }

    /// A running command's messages wait until the dictation is over, then come back in order.
    func testCommandMessagesWait() {
        var d = Dictation()
        XCTAssertFalse(d.holds(["type": "state"]))
        d.begin(resume: ["type": "state", "state": "thinking"])
        XCTAssertTrue(d.holds(["type": "confirm_request"]))
        XCTAssertFalse(d.holds(["type": "dictated"]))
        XCTAssertEqual(d.end().map { $0["type"] as? String }, ["state", "confirm_request"])
        XCTAssertFalse(d.holds(["type": "state"]))
        XCTAssertTrue(d.end().isEmpty)
    }

    func testAQuestionWithdrawnMeanwhileIsNeverShown() {
        var d = Dictation()
        d.begin(resume: ["type": "state", "state": "acting"])
        for m in [["type": "confirm_request"], ["type": "state", "state": "confirm"], ["type": "say"], ["type": "confirm_result"],
                  ["type": "agent_done"]] { XCTAssertTrue(d.holds(m)) }
        XCTAssertEqual(d.end().map { $0["type"] as? String }, ["state", "agent_done"])
    }

    func testWhatTheEngineNeverWroteIsKept() {
        var d = Dictation()
        let first = d.send("one"), second = d.send("two")
        d.written()
        XCTAssertFalse(d.waiting(first))
        XCTAssertTrue(d.waiting(second))
        XCTAssertEqual(d.takeUnwritten(), "two")
        XCTAssertFalse(d.waiting())
    }

    /// On a pasteboard of its own: never the user's clipboard.
    func testTwoQuickPastesGiveBackTheOriginalClipboard() {
        let pb = NSPasteboard.withUniqueName()
        defer { pb.releaseGlobally() }
        pb.setString("mine", forType: .string)
        let a = Input.lend(pb, "first"), b = Input.lend(pb, "second")
        Input.giveBack(pb, a)
        XCTAssertEqual(pb.string(forType: .string), "second")   // the later paste still needs it
        Input.giveBack(pb, b)
        XCTAssertEqual(pb.string(forType: .string), "mine")
        let c = Input.lend(pb, "third")
        pb.clearContents()
        pb.setString("copied since", forType: .string)
        Input.giveBack(pb, c)
        XCTAssertEqual(pb.string(forType: .string), "copied since")
    }

    /// Events are made here and handed to the handler, never posted.
    func testKeyReleaseInAnyOrder() {
        let releases: [[(Int, CGEventFlags)]] = [
            [(kVK_Shift, .maskAlternate), (kVK_RightOption, [])],          // Shift up first
            [(kVK_RightOption, .maskShift), (kVK_Shift, [])],              // Option up first
            [(kVK_RightOption, [.maskShift, .maskAlternate])],             // the other Option key still down
        ]
        for release in releases {
            let hotkey = Hotkey()
            let down = expectation(description: "down"), up = expectation(description: "up")
            hotkey.onDown = { XCTAssertTrue($0); down.fulfill() }
            hotkey.onUp = { _ in up.fulfill() }
            let press: (Int, CGEventFlags) = (kVK_RightOption, [.maskShift, .maskAlternate])
            for (key, flags) in [press] + release {
                let e = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(key), keyDown: true)!
                e.flags = flags
                _ = hotkey.handle(.flagsChanged, e)
            }
            wait(for: [down, up], timeout: 1)
        }
    }
}
