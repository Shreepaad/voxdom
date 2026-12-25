import Carbon.HIToolbox
import XCTest
@testable import VoxdomKit

/// Only what would be sent: nothing here posts a key.
final class KeyTests: XCTestCase {
    func testF3IsTheMissionControlKeyUnlessItIsAFunctionKey() {
        let press = { (name: String, flags: CGEventFlags, standard: Bool) in Input.press(name, flags, standardFKeys: standard) }
        XCTAssertEqual(press("F3", [], false)?.code, 160)
        XCTAssertEqual(press("F3", .maskCommand, false)?.code, 160)
        XCTAssertEqual(press("F3", .maskCommand, false)?.flags, [.maskCommand, .maskSecondaryFn])
        XCTAssertEqual(press("F3", .maskSecondaryFn, false)?.code, UInt16(kVK_F3))
        XCTAssertEqual(press("F3", [], true)?.code, UInt16(kVK_F3))
        for name in ["MissionControl", "mission_control", "Mission Control"] { XCTAssertEqual(press(name, [], true)?.code, 160, name) }
        XCTAssertEqual(press("F5", [], false)?.code, UInt16(kVK_F5))
        XCTAssertNil(press("Nonsense", [], false))
    }

    func testArrowsCarryTheFlagsOfARealKeyboard() {
        XCTAssertEqual(Input.press("Up", .maskControl, standardFKeys: false)?.flags, [.maskControl, .maskSecondaryFn, .maskNumericPad])
        XCTAssertEqual(Input.press("End", [], standardFKeys: false)?.flags, .maskSecondaryFn)
        XCTAssertEqual(Input.press("C", .maskCommand, standardFKeys: false)?.flags, .maskCommand)
        XCTAssertEqual(Input.press("Backspace", [], standardFKeys: false)?.flags, [])
    }

    /// CoreGraphics gives a new event the flags of its key: ours are the same for every key there is a name for.
    func testOwnFlagsAreCoreGraphicsOwn() {
        let names = ["enter", "tab", "space", "escape", "backspace", "delete", "up", "down", "left", "right", "home", "end",
                     "pageup", "pagedown", "missioncontrol", "a", "1", "/"] + (1...12).map { "f\($0)" }
        let source = CGEventSource(stateID: .privateState)   // not what is held down right now
        for name in names {
            let code = Input.keyCode(name)!
            let made = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: true)!.flags
            XCTAssertEqual(Input.ownFlags(code), made.intersection([.maskSecondaryFn, .maskNumericPad]), name)
        }
    }
}
