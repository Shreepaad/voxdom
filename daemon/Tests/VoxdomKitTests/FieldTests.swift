import XCTest
@testable import VoxdomKit

final class FieldTests: XCTestCase {
    func testACellThatOnlyShowsTextNeedsNoNumber() {
        XCTAssertTrue(AXScraper.isOnlyText(editable: false, actions: { [] }))
        XCTAssertTrue(AXScraper.isOnlyText(editable: false, actions: { ["AXShowMenu", "AXConfirm"] }))
        XCTAssertFalse(AXScraper.isOnlyText(editable: false, actions: { ["AXPress"] }))
        XCTAssertFalse(AXScraper.isOnlyText(editable: true, actions: { XCTFail("a call for nothing"); return [] }))
    }

    func testTextIsKeptWhenTheRowHasATitleOfItsOwn() {
        XCTAssertTrue(AXScraper.missing("42 MB", from: "backupd"))
        XCTAssertFalse(AXScraper.missing("backupd", from: "backupd"))
        XCTAssertFalse(AXScraper.missing("42 MB", from: ""))   // named by its cells
    }

    /// Stand-ins: elements of made-up processes, compared but never asked anything.
    private let (box, editor, row, other) = (AXUIElementCreateApplication(900_001), AXUIElementCreateApplication(900_002),
                                             AXUIElementCreateApplication(900_003), AXUIElementCreateApplication(900_004))
    private func screen() -> AXSnapshot {
        let snap = AXSnapshot(pid: 1, app: "", window: "")
        for (id, role, el) in [(3, "row", row), (7, "searchfield", box)] {
            snap.elements[id] = AXElementInfo(id: id, role: role, name: "", value: nil, states: [], context: nil,
                                              bounds: nil, sensitive: false, options: nil)
            snap.refs[id] = el
        }
        return snap
    }

    func testTheCursorIsFoundInAListedField() {
        let up = { [box, editor, row, other] (e: AXUIElement) -> AXUIElement? in CFEqual(e, editor) ? box : CFEqual(e, other) ? row : nil }
        XCTAssertEqual(AXScraper.focusedId(box, isField: true, in: screen(), parent: up), 7)
        XCTAssertEqual(AXScraper.focusedId(editor, isField: true, in: screen(), parent: up), 7)   // its inner editor
        XCTAssertEqual(AXScraper.focusedId(row, isField: false, in: screen(), parent: up), 3)
        XCTAssertNil(AXScraper.focusedId(other, isField: true, in: screen(), parent: up))   // a field in a row isn't the row
        XCTAssertNil(AXScraper.focusedId(editor, isField: false, in: screen(), parent: up))
    }

    func testTheFieldWithTheCursorIsNamedByItsNumber() {
        XCTAssertEqual(AXActions.fieldName(7, role: "searchfield", "Search"),
                       "[7] searchfield \"Search\" (type into [7], or type without a number, writes there)")
        XCTAssertEqual(AXActions.fieldName(nil, role: "textfield", ""), "textfield (type without a number writes there)")
    }

    func testControlsThatArePressedTakeNoText() {
        for role in ["AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXMenuButton", "AXPopUpButton", "AXMenuItem", "AXRow", "AXWindow"] {
            XCTAssertTrue(AXActions.isPressed(role, shown: nil), role)
        }
        XCTAssertTrue(AXActions.isPressed("AXGroup", shown: "row"))
        for role in ["AXTextField", "AXTextArea", "AXComboBox", "AXCell", "AXGroup", "AXWebArea", "AXLayoutArea", ""] {
            XCTAssertFalse(AXActions.isPressed(role, shown: "group"), role)
        }
        XCTAssertEqual(AXActions.notAField(1, "button", cursor: nil),
                       "nothing typed: [1] is a button, not a text field; type into a text field (if this opens one, click it first)")
        XCTAssertTrue(AXActions.notAField(2, "option", cursor: "[7] searchfield").hasPrefix("nothing typed: [2] is an option"))
        XCTAssertTrue(AXActions.notAField(2, "row", cursor: "[7] searchfield").hasSuffix("; the cursor is in [7] searchfield"))
    }

    func testWhatWasJustTypedIsFoundLast() {
        XCTAssertTrue(AXActions.isTyping("AXTextField", subrole: "AXSearchField", focused: false, typedInto: false))
        XCTAssertTrue(AXActions.isTyping("AXTextField", subrole: "", focused: true, typedInto: false))
        XCTAssertTrue(AXActions.isTyping("AXTextField", subrole: "", focused: false, typedInto: true))
        XCTAssertFalse(AXActions.isTyping("AXTextField", subrole: "", focused: false, typedInto: false))   // a to-do's title
        XCTAssertFalse(AXActions.isTyping("AXRow", subrole: "", focused: true, typedInto: false))
    }
}
