import XCTest
@testable import VoxdomKit

/// What the model gets to read of a window.
final class ReadAppTests: FakeAppCase {
    private let screen = box(0, 0, 1000, 800)

    /// An app made of web pages: one listener on the whole pane makes all of it "pressable".
    func testAClickablePaneDoesNotHideWhatIsInIt() {
        let row = { (i: Int, who: String, says: String) in
            node("AXGroup", at: box(0, CGFloat(i) * 60, 300, 60), actions: self.press, [text(who, at: box(10, CGFloat(i) * 60, 200, 20)),
                                                                                      text(says, at: box(10, CGFloat(i) * 60 + 20, 200, 20))])
        }
        let pane = node("AXGroup", at: screen, actions: press, [
            node("AXGroup", at: box(0, 0, 300, 800), actions: press, [row(0, "Omar Reyes", "See you at six"), row(1, "Priya Shah", "Lunch on Thursday?")]),
            node("AXGroup", at: box(300, 0, 700, 800), [text("The tickets are in the folder", at: box(320, 100, 400, 20))]),
        ])
        let s = show(node("AXWindow", "Chat", at: screen, [node("AXWebArea", at: screen, [pane])]))
        XCTAssertEqual(s.elements.values.map(\.name).sorted(), ["Omar Reyes See you at six", "Priya Shah Lunch on Thursday?"])
        XCTAssertTrue(s.text.contains("The tickets are in the folder"), s.text)
    }

    func testARowsTextIsNotSaidTwice() {
        let s = show(node("AXWindow", "Chat", at: screen, [
            node("AXGroup", at: box(0, 0, 300, 60), actions: press, [
                node("AXHeading", "Omar Reyes", at: box(0, 0, 200, 20), [text("Omar Reyes", at: box(0, 0, 200, 20))]),
                node("AXLink", "Tickets", at: box(0, 20, 200, 20), actions: press, [text("Tickets", at: box(0, 20, 200, 20))]),
            ])]))
        XCTAssertEqual(s.elements[1]?.name, "Omar Reyes Tickets")
    }

    /// Apps drawn with SwiftUI put a row's whole text in the description of one element.
    func testARowIsNamedByADescription() {
        let s = show(node("AXWindow", "Lists", at: screen, [node("AXTable", at: screen, [
            node("AXRow", at: box(0, 0, 300, 30), [node("AXCell", at: box(0, 0, 300, 30), [
                node("AXGroup", at: box(0, 0, 300, 30), [kAXDescriptionAttribute: "Call the bank, due today"])])])])]))
        XCTAssertEqual(s.elements[1]?.name, "Call the bank, due today")
    }

    /// A popover hangs off the control that opened it and reaches outside the window.
    func testAPopoverIsReadWhole() {
        let popover = node("AXPopover", at: box(950, 20, 300, 200), [
            text("Dentist, 3 pm to 4 pm", at: box(960, 30, 200, 20)),
            node("AXButton", "Delete Event", at: box(1100, 180, 100, 20), actions: press),
        ])
        let s = show(node("AXWindow", "Week", at: screen, [node("AXButton", "Dentist", at: box(900, 20, 50, 40), actions: press, [popover])]))
        XCTAssertTrue(s.text.contains("popover:"), s.text)
        XCTAssertTrue(s.text.contains("Dentist, 3 pm to 4 pm"), s.text)
        XCTAssertGreaterThan(id("Delete Event"), 0, s.text)
    }

    func testASheetComesFirstAlsoOnAFullScreen() {
        let rows = (0..<200).map { node("AXButton", "Thing \($0)", at: box(0, CGFloat($0) * 4, 100, 4), actions: press) }
        let sheet = node("AXSheet", at: box(300, 0, 400, 300), [text("Save the changes?", at: box(320, 20, 200, 20)),
                                                               node("AXButton", "Don't Save", at: box(320, 200, 90, 20), actions: press)])
        let s = show(node("AXWindow", "Draft", at: screen, rows + [sheet]))
        XCTAssertGreaterThan(id("Don't Save"), 0)
        let lines = s.lines.map { $0.trimmingCharacters(in: .whitespaces) }
        XCTAssertLessThan(lines.firstIndex(of: "Save the changes?") ?? .max, lines.firstIndex { $0.contains("Thing 0") } ?? 0)
    }

    func testAnOpenMenuHasNoNamelessLinesAndShowsTheTick() {
        let item = { (title: String, i: Int, attrs: [String: Any]) in
            node("AXMenuItem", title, at: box(900, CGFloat(100 + i * 20), 200, 20), attrs, actions: self.press) }
        let menu = node("AXMenu", at: box(900, 100, 200, 80), [item("By Name", 0, [kAXMenuItemMarkCharAttribute: "✓"]),
                                                             item("", 1, [kAXEnabledAttribute: false]), item("By Date", 2, [:])])
        let s = show(node("AXWindow", "Files", at: screen, [node("AXMenuButton", "Sort", at: box(900, 80, 50, 20), actions: press, [menu])]))
        XCTAssertEqual(s.elements.values.filter { $0.role == "menuitem" }.map(\.name).sorted(), ["By Date", "By Name"])
        XCTAssertEqual(s.elements[id("By Name")]?.states, ["checked"])
    }

    func testANamelessControlIsNamedByTheLabelBesideIt() {
        let s = show(node("AXWindow", "Settings", at: screen, [
            node("AXGroup", at: box(0, 0, 600, 40), [text("Night Shift", at: box(20, 10, 100, 20)),
                                                    node("AXCheckBox", at: box(500, 10, 40, 20), value: 0, [kAXSubroleAttribute: "AXSwitch"], actions: press)]),
            node("AXGroup", at: box(0, 40, 600, 40), [node("AXPopUpButton", at: box(400, 50, 140, 20), value: "Automatic", actions: press),
                                                     text("Appearance", at: box(20, 50, 100, 20))]),
            node("AXGroup", at: box(0, 80, 600, 60), [text("Host name", at: box(20, 80, 100, 16)), node("AXTextField", at: box(20, 98, 200, 22), value: "")]),
            node("AXGroup", at: box(0, 140, 600, 40), [text("Unread mail", at: box(20, 150, 100, 20)),
                                                      node("AXButton", at: box(500, 150, 20, 20), actions: press)]),
        ]))
        XCTAssertGreaterThan(id("Night Shift"), 0, s.text)
        XCTAssertGreaterThan(id("Appearance"), 0, s.text)
        XCTAssertGreaterThan(id("Host name"), 0, s.text)
        XCTAssertFalse(s.lines.contains { $0.trimmingCharacters(in: .whitespaces) == "Night Shift" }, "the label is said once")
        XCTAssertEqual(s.elements.values.filter { $0.role == "button" }.map(\.name), [""])   // text beside an icon isn't its name
    }

    func testAnIconIsNamedByItsPicture() {
        let s = show(node("AXWindow", "Player", at: screen, [
            node("AXButton", at: box(0, 0, 30, 30), actions: press, [node("AXImage", at: box(0, 0, 30, 30), [kAXIdentifierAttribute: "forward.fill"])]),
            node("AXSlider", at: box(50, 0, 200, 20), value: 30, [kAXHelpAttribute: "Volume", kAXMinValueAttribute: 0, kAXMaxValueAttribute: 100]),
        ]))
        XCTAssertGreaterThan(id("forward.fill"), 0, s.text)
        XCTAssertEqual(s.elements[id("Volume")]?.value, "30 (0 to 100)", s.text)
    }

    func testASliderSaysItsValueInWords() {
        show(node("AXWindow", "Player", at: screen, [
            node("AXSlider", "Position", at: box(0, 0, 200, 20), value: 91.4, ["AXValueDescription": "1 minute, 31 seconds"])]))
        XCTAssertEqual(scraper.last?.elements[1]?.value, "1 minute, 31 seconds")
    }

    func testATriangleSaysWhetherItIsOpen() {
        let tri = { (v: Int, y: CGFloat) in node("AXDisclosureTriangle", "Folder \(v)", at: box(0, y, 10, 10), value: v, actions: self.press) }
        show(node("AXWindow", "Files", at: screen, [tri(0, 0), tri(1, 20)]))
        XCTAssertEqual(scraper.last?.elements[1]?.states, ["collapsed"])
        XCTAssertEqual(scraper.last?.elements[2]?.states, ["expanded"])
        XCTAssertNil(scraper.last?.elements[1]?.value)
    }

    func testContentInsideAnUnknownKindOfBoxIsRead() {
        let s = show(node("AXWindow", "Player", at: screen, [node("AXUnknown", at: screen, [node("AXButton", "Shuffle", at: box(0, 0, 40, 20), actions: press)])]))
        XCTAssertGreaterThan(id("Shuffle"), 0, s.text)
    }

    /// 1,000 songs of which 20 show, the playing one far below.
    private func songs() -> FakeApp.Node {
        let rows = (0..<1000).map { (i: Int) -> FakeApp.Node in
            let y = CGFloat(i) * 20
            let title = node("AXCell", at: box(0, y, 500, 20), [text("Song \(i)", at: box(0, y, 500, 20))])
            let artist = node("AXCell", at: box(500, y, 500, 20), [text("Artist \(i)", at: box(500, y, 500, 20))])
            return node("AXRow", at: box(0, y, 1000, 20), [kAXSelectedAttribute: i == 700], [title, artist])
        }
        let table = node("AXTable", at: box(0, 0, 1000, 20_000), rows)
        table.attrs[kAXRowsAttribute] = rows
        table.attrs[kAXVisibleRowsAttribute] = Array(rows.prefix(20))
        table.attrs[kAXSelectedRowsAttribute] = [rows[700]]
        return node("AXWindow", "Songs", at: box(0, 0, 1000, 400), [node("AXScrollArea", at: box(0, 0, 1000, 400), [table])])
    }

    func testALongTableSaysWhatIsOutOfSight() {
        let s = show(songs())
        XCTAssertTrue(s.lines.contains { $0.contains("980 more rows in this list (scroll [\(id("Song 19 Artist 19"))], or find)") }, s.text)
        XCTAssertTrue(s.text.contains("selected, out of sight: \"Song 700 Artist 700\""), s.text)
    }

    func testEachElementIsAskedOnce() {
        let s = show(songs())
        XCTAssertEqual(s.elements.count, 20)
        XCTAssertLessThan(fake.calls, 180, "\(fake.asked)")   // 100 elements in the rows
    }

    /// A chat's whole history is there, one group per message.
    func testMessagesFarOutOfSightAreNotAskedOneByOne() {
        let list = node("AXGroup", at: box(0, -39_400, 1000, 40_000), (0..<2000).map { (i: Int) -> FakeApp.Node in
            let y = CGFloat(i) * 20 - 39_400
            return node("AXGroup", at: box(0, y, 1000, 20), [text("Message \(i)", at: box(0, y, 500, 20))])
        })
        let s = show(node("AXWindow", "Chat", at: box(0, 0, 1000, 600), [node("AXScrollArea", at: box(0, 0, 1000, 600), [list])]))
        XCTAssertTrue(s.text.contains("Message 1999"), s.text)
        XCTAssertTrue(s.text.contains("Message 1970"), s.text)
        XCTAssertFalse(s.text.contains("Message 1960"), s.text)
        XCTAssertLessThan(fake.calls, 250)
        XCTAssertTrue(s.text.contains("more elements outside the visible area"))
    }

    func testClickableGroupsBelowEachOtherAreRows() {
        let group = { (name: String, f: CGRect) in node("AXGroup", name, at: f, actions: self.press) }
        let s = show(node("AXWindow", "Chat", at: screen, [
            group("Omar Reyes", box(0, 0, 300, 60)), group("Priya Shah", box(0, 60, 300, 60)), group("Grace Hopper", box(0, 120, 300, 40)),
            group("Search", box(0, 200, 100, 40)), group("Send", box(900, 700, 80, 40))]))
        XCTAssertEqual(s.elements.keys.sorted().map { s.elements[$0]!.role }, ["row", "row", "row", "group", "group"])
        XCTAssertTrue(s.text.contains("[2] row \"Priya Shah\""), s.text)
    }

    func testAFileIconHasANumber() {
        show(node("AXWindow", "Downloads", at: screen, [node("AXImage", "tickets.pdf", at: box(0, 0, 80, 80), actions: ["AXOpen", "AXShowMenu"])]))
        XCTAssertGreaterThan(id("tickets.pdf"), 0)
        XCTAssertEqual(act("double_click", 1).detail, "opened it")
        XCTAssertTrue(fake.clicked.isEmpty)
    }

    /// Each mail of a conversation is a web page of its own.
    func testAWholeConversationIsRead() {
        let mail = { (s: String, y: CGFloat) in node("AXWebArea", at: box(300, y, 700, 200), [text(s, at: box(300, y, 700, 20))]) }
        show(node("AXWindow", "Mail", at: screen, [text("Inbox", at: box(0, 0, 100, 20)), mail("Shall we meet on Thursday?", 0),
                                                   mail("Friday is better.", 200), node("AXWebArea", at: box(0, 0, 0, 0), [text("tracking", at: box(0, 0, 0, 0))])]))
        XCTAssertEqual(act("read").detail, "Shall we meet on Thursday?\nFriday is better.")
    }

    func testARowIsNotNamedByAPassword() {
        let s = show(node("AXWindow", "Keys", at: screen, [node("AXTable", at: screen, [node("AXRow", at: box(0, 0, 500, 30), [
            text("Router", at: box(0, 0, 100, 30)), node("AXTextField", at: box(100, 0, 200, 30), value: "hunter2", [kAXSubroleAttribute: "AXSecureTextField"])])])]))
        XCTAssertFalse(s.text.contains("hunter2"), s.text)
        XCTAssertGreaterThan(id("Router"), 0, s.text)
    }
}
