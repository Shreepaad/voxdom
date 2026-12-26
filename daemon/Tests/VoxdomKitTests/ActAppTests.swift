import XCTest
@testable import VoxdomKit

/// Actions on a made-up app: what reaches it and what is reported back.
final class ActAppTests: FakeAppCase {
    private let screen = box(0, 0, 1000, 800)

    // MARK: - Clicking

    /// Opening a dialog keeps some apps from answering: a click after it would press twice.
    func testAnAppThatAnswersLateIsNotPressedTwice() {
        let b = node("AXButton", "Export", at: box(0, 0, 80, 20), actions: press)
        var pressed = 0
        b.onAction = { _ in pressed += 1; return .cannotComplete }
        show(node("AXWindow", "Draft", at: screen, [b]))
        let r = act("click", 1)
        XCTAssertTrue(r.ok, r.detail)
        XCTAssertEqual(pressed, 1)
        XCTAssertTrue(fake.clicked.isEmpty)
        XCTAssertTrue(r.detail.contains("hasn't answered yet"), r.detail)
    }

    func testAnOpenContextMenuIsNotClickedAgain() {
        let row = node("AXButton", "Report", at: box(0, 0, 80, 20), actions: press + ["AXShowMenu"])
        row.onAction = { _ in .cannotComplete }
        show(node("AXWindow", "Files", at: screen, [row]))
        XCTAssertTrue(act("right_click", 1).ok)
        XCTAssertTrue(fake.clicked.isEmpty)
    }

    /// Chat and music apps draw their lists again all the time.
    func testAnElementDrawnAgainIsFoundAgain() {
        let made = { node("AXButton", "Send", at: box(0, 0, 80, 20), actions: self.press) }
        let old = made(), window = node("AXWindow", "Chat", at: screen, [old])
        show(window)
        let new = made()
        var pressed = 0
        new.onAction = { _ in pressed += 1; return .success }
        old.gone = true
        window.children = [new]
        let r = act("click", 1)
        XCTAssertTrue(r.ok, r.detail)
        XCTAssertEqual(pressed, 1)
    }

    func testAnElementThatWentAwayIsReported() {
        let b = node("AXButton", "Undo Send", at: box(0, 0, 80, 20), actions: press), window = node("AXWindow", "Mail", at: screen, [b])
        show(window)
        b.gone = true
        window.children = [node("AXButton", "Compose", at: box(0, 0, 80, 20), actions: press)]
        let r = act("click", 1)
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.detail, "nothing done: [1] \"Undo Send\" is gone from the screen")
        XCTAssertTrue(fake.clicked.isEmpty)
    }

    func testAButtonThatMeansSomethingElseNowIsNotPressed() {
        let b = node("AXButton", "Play", at: box(0, 0, 80, 20), actions: press)
        b.onAction = { _ in XCTFail("pressed"); return .success }
        show(node("AXWindow", "Player", at: screen, [b]))
        b.attrs[kAXTitleAttribute] = "Pause"
        let r = act("click", 1)
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.detail, "nothing done: [1] was \"Play\" when the screen was read and is \"Pause\" now")
    }

    func testANewCountInTheNameIsStillTheSame() {
        let b = node("AXButton", "Inbox (3 unread)", at: box(0, 0, 80, 20), actions: press)
        show(node("AXWindow", "Mail", at: screen, [b]))
        b.attrs[kAXTitleAttribute] = "Inbox (12 unread)"
        XCTAssertTrue(act("click", 1).ok)
    }

    /// A new mail came in: every row shows the one above it.
    private func mail(_ names: [String]) -> FakeApp.Node {
        let rows = names.enumerated().map { i, name -> FakeApp.Node in
            let r = node("AXRow", at: box(0, CGFloat(i) * 40, 300, 40), [text(name, at: box(0, CGFloat(i) * 40, 300, 40))])
            r.settable = [kAXSelectedAttribute]
            return r
        }
        return node("AXTable", at: box(0, 0, 300, 400), rows)
    }

    func testARowThatMovedDownIsStillTheOneMeant() {
        let table = mail(["Omar Reyes Tickets", "Priya Shah Lunch", "Grace Hopper Compiler"])
        show(node("AXWindow", "Mail", at: screen, [table]))
        for (row, name) in zip(table.children, ["Shoe Barn Sale", "Omar Reyes Tickets", "Priya Shah Lunch"]) { row.children[0].value = name }
        let r = act("click", id("Priya Shah Lunch"))
        XCTAssertTrue(r.ok, r.detail)
        XCTAssertEqual(table.children.map { $0.attrs[kAXSelectedAttribute] as? Bool ?? false }, [false, false, true])
    }

    func testARowThatWontBeSelectedIsClicked() {
        let table = mail(["Omar Reyes", "Priya Shah"])
        table.children[1].onSet = { _, _ in .success }   // says yes, does nothing
        show(node("AXWindow", "Mail", at: screen, [table]))
        XCTAssertTrue(act("click", id("Priya Shah")).ok)
        XCTAssertEqual(fake.clicked.count, 1)
        XCTAssertTrue(fake.at(box(0, 40, 300, 40).origin)?.parent === table.children[1])
    }

    /// The row's middle is under the toolbar: the click goes where the row shows.
    func testAHalfHiddenRowIsClickedWhereItShows() {
        let row = node("AXGroup", "Omar Reyes", at: box(0, 70, 300, 60), actions: ["AXConfirm"])
        let area = node("AXScrollArea", at: box(0, 105, 300, 600), [row])
        let toolbar = node("AXToolbar", at: box(0, 0, 1000, 105), [node("AXButton", "Delete", at: box(0, 0, 300, 105), actions: press)])
        show(node("AXWindow", "Chat", at: screen, [toolbar, area]))
        XCTAssertTrue(act("click", id("Omar Reyes")).ok)
        XCTAssertEqual(fake.clicked.map(\.node.role), ["AXGroup"])
    }

    func testATickBoxSaysHowItStandsNow() {
        let sw = node("AXCheckBox", "Night Shift", at: box(0, 0, 40, 20), value: 0, actions: press)
        sw.onAction = { [unowned sw] _ in sw.attrs[kAXValueAttribute] = 1; return .success }
        show(node("AXWindow", "Settings", at: screen, [sw]))
        XCTAssertEqual(act("click", 1).detail, "pressed AXCheckBox; it is on now")
        sw.onAction = { _ in .success }
        XCTAssertEqual(act("click", 1).detail, "pressed AXCheckBox, but it is still on")
        XCTAssertTrue(fake.clicked.isEmpty)   // a click could turn it back if the app is only slow
    }

    func testATabThatOnlyReactsToTheMouseIsClicked() {
        let tab = node("AXRadioButton", "Lyrics", at: box(0, 0, 80, 20), value: 0, actions: press)
        tab.onClick = { [unowned tab] _ in tab.attrs[kAXValueAttribute] = 1 }
        show(node("AXWindow", "Player", at: screen, [tab]))
        XCTAssertTrue(act("click", 1).ok)
        XCTAssertEqual(tab.attrs[kAXValueAttribute] as? Int, 1)
        XCTAssertEqual(act("click", 1).detail, "it was selected already")
        XCTAssertEqual(fake.clicked.count, 1)
    }

    func testAGreyedOutButtonIsMentioned() {
        show(node("AXWindow", "Draft", at: screen, [node("AXButton", "Send", at: box(0, 0, 80, 20), [kAXEnabledAttribute: false], actions: press)]))
        XCTAssertTrue(act("click", 1).detail.contains("greyed out"))
    }

    // MARK: - Sliders and menus

    private func slider(_ value: Double, _ low: Double, _ high: Double) -> FakeApp.Node {
        let s = node("AXSlider", "Volume", at: box(0, 0, 200, 20), value: value, [kAXMinValueAttribute: low, kAXMaxValueAttribute: high])
        s.settable = [kAXValueAttribute]
        return s
    }

    func testASliderIsSetNotClicked() {
        let s = slider(20, 0, 100)
        show(node("AXWindow", "Player", at: screen, [s]))
        XCTAssertFalse(act("click", 1).ok)   // the middle of it would be half volume
        XCTAssertTrue(fake.clicked.isEmpty)
        XCTAssertEqual(act("type", 1, "70").detail, "set to 70 (0 to 100)")
        XCTAssertEqual(act("select", 1, "35%").detail, "set to 35 (0 to 100)")
        XCTAssertFalse(act("type", 1, "loud").ok)
        XCTAssertFalse(act("type", 1, "170").ok)
        XCTAssertEqual(s.attrs[kAXValueAttribute] as? Double, 35)
    }

    func testAPercentageOnAnotherScale() {
        let s = slider(0.2, 0, 1)
        show(node("AXWindow", "Player", at: screen, [s]))
        XCTAssertTrue(act("type", 1, "50").ok)
        XCTAssertEqual(s.attrs[kAXValueAttribute] as? Double, 0.5)
    }

    func testAStepperIsPressedUntilItIsThere() {
        let s = node("AXIncrementor", "Copies", at: box(0, 0, 20, 20), value: 1, [kAXMinValueAttribute: 1, kAXMaxValueAttribute: 9],
                     actions: ["AXIncrement", "AXDecrement"])
        s.onAction = { [unowned s] a in
            s.attrs[kAXValueAttribute] = (s.attrs[kAXValueAttribute] as! Int) + (a == "AXIncrement" ? 1 : -1)
            return .success
        }
        show(node("AXWindow", "Print", at: screen, [s]))
        XCTAssertEqual(act("type", 1, "4").detail, "set to 4 (1 to 9)")
    }

    private func popup(_ options: [String], shows: String, slow: Bool = false) -> FakeApp.Node {
        let p = node("AXPopUpButton", "Sort by", at: box(0, 0, 100, 20), value: shows, actions: press)
        p.onAction = { [unowned p] _ in
            let items = options.map { o -> FakeApp.Node in
                let i = node("AXMenuItem", o, at: box(0, 20, 100, 20), actions: self.press)
                i.onAction = { [unowned p] _ in p.value = o; p.children = []; return .success }
                return i
            }
            p.opens = (Date().addingTimeInterval(slow ? 0.4 : -1), [node("AXMenu", at: box(0, 20, 100, 200), items)])
            return slow ? .cannotComplete : .success
        }
        return p
    }

    func testAnOptionIsChosenAlsoFromASlowMenu() {
        let p = popup(["Name", "Date Added"], shows: "Name", slow: true)
        show(node("AXWindow", "Files", at: screen, [p]))
        XCTAssertEqual(act("select", 1, "Date Added").detail, "selected Date Added")
        XCTAssertEqual(p.value, "Date Added")
    }

    func testAnOptionThatIsChosenAlreadyOpensNothing() {
        let p = popup(["Name", "Date"], shows: "Date")
        show(node("AXWindow", "Files", at: screen, [p]))
        XCTAssertEqual(act("select", 1, "date").detail, "\"Date\" is selected already")
        XCTAssertTrue(p.children.isEmpty)
    }

    func testNoSuchOptionClosesTheMenu() {
        show(node("AXWindow", "Files", at: screen, [popup(["Name", "Date"], shows: "Name")]))
        XCTAssertEqual(act("select", 1, "Colour").detail, "no option \"Colour\"; options: Name, Date")
        XCTAssertEqual(fake.keys, ["Escape"])
    }

    /// Escape would close the dialog this is in.
    func testWhatOpensNoMenuIsNotEscaped() {
        show(node("AXWindow", "Files", at: screen, [node("AXButton", "Options", at: box(0, 0, 80, 20), actions: press)]))
        let r = act("select", 1, "Large")
        XCTAssertFalse(r.ok)
        XCTAssertTrue(r.detail.hasPrefix("pressed it, but it opened no menu"), r.detail)
        XCTAssertTrue(fake.keys.isEmpty)
    }

    /// The page doesn't take text that is set directly: typed, it offers what fits.
    func testChoosingInAFieldThatOnlyTakesKeys() {
        let f = field("AXComboBox", "Boston", web: true)
        XCTAssertEqual(act("select", 1, "Lisbon").detail, "typed 6 chars")
        XCTAssertEqual(f.value, "Lisbon")
    }

    func testASuggestionOutsideTheWindowIsClicked() {
        let option = node("AXGroup", "Lisbon", at: box(100, 820, 200, 20))
        let f = node("AXComboBox", "City", at: box(100, 770, 200, 24), value: "", [node("AXScrollArea", at: box(100, 800, 200, 100), [option])])
        show(node("AXWindow", "Trip", at: screen, [f]))
        XCTAssertNotNil(AXActions(scraper: scraper).clickPoint(option.el))
        option.move(0, 500)   // scrolled away
        XCTAssertNil(AXActions(scraper: scraper).clickPoint(option.el))
    }

    /// The days of a calendar: another month has other numbers in the same places.
    func testANumberIsAnotherThingThanAnotherNumber() {
        XCTAssertFalse(AXActions.sameName("14", "21"))
        XCTAssertFalse(AXActions.sameName("14", "Settings"))
        XCTAssertTrue(AXActions.sameName("14", "14"))
        XCTAssertTrue(AXActions.sameName("Inbox 14", "Inbox 15"))
        XCTAssertFalse(AXActions.sameName("Play", "Pause"))
    }

    // MARK: - Typing

    private func field(_ role: String, _ value: String, web: Bool = false) -> FakeApp.Node {
        let f = node(role, "Box", at: box(0, 700, 500, 40), value: value)
        f.settable = [kAXFocusedAttribute]
        show(node("AXWindow", "Chat", at: screen, web ? [node("AXWebArea", at: screen, [f])] : [f]))
        return f
    }

    /// Setting the text of a web page's field directly is ignored or not noticed by the page.
    func testAFieldInAWebViewIsEmptiedWithKeys() {
        let f = field("AXTextField", "old words", web: true)
        f.settable.insert(kAXValueAttribute)
        f.onSet = { _, _ in .success }
        let r = act("type", 1, "new")
        XCTAssertEqual(f.value, "new", r.detail)
        XCTAssertEqual(fake.keys, ["Cmd+A", "Backspace"])
    }

    func testAFieldThatIgnoresBeingEmptiedGetsKeys() {
        let f = field("AXTextField", "old words")
        f.settable.insert(kAXValueAttribute)
        f.onSet = { _, _ in .success }
        XCTAssertTrue(act("type", 1, "new").ok)
        XCTAssertEqual(f.value, "new")
    }

    /// "Select all" and Backspace anywhere else could delete every mail.
    func testNothingIsDeletedWhenTheCursorIsNotKnownToBeInTheField() {
        let f = field("AXTextField", "old words")
        fake.reportsFocus = false
        let r = act("type", 1, "new")
        XCTAssertFalse(r.ok)
        XCTAssertTrue(r.detail.hasPrefix("nothing typed: "), r.detail)
        XCTAssertEqual(f.value, "old words")
        XCTAssertTrue(fake.keys.isEmpty)
    }

    /// Return sends in a chat: the first line would go out by itself.
    func testLinesAreNotSentOneByOne() {
        let f = field("AXTextArea", "")
        XCTAssertTrue(act("type", 1, "Two things:\ntickets\nlunch").ok)
        XCTAssertEqual(f.value, "Two things:\ntickets\nlunch")
        XCTAssertEqual(fake.keys, ["Cmd+V"])
    }

    func testTextThatDoesNotArriveIsReported() {
        let f = field("AXTextArea", "")
        f.onType = { _ in }
        let r = act("type", 1, "hello")
        XCTAssertTrue(r.detail.hasSuffix("but the field doesn't show it"), r.detail)
        XCTAssertTrue(act("type_submit", 1, "hello").ok)   // some editors never say what is in them
        XCTAssertEqual(fake.keys, ["Return"])
    }

    func testAnOldDraftIsNotSentInsteadOfTheText() {
        let f = field("AXTextArea", "An old draft")
        f.onType = { _ in }
        let r = act("type_submit", 1, "hello")
        XCTAssertFalse(r.ok)
        XCTAssertTrue(r.detail.contains("Enter not pressed"), r.detail)
        XCTAssertTrue(fake.keys.isEmpty)
    }

    func testTypingAndSending() {
        let f = field("AXTextArea", "")
        f.onReturn = { [unowned f] in f.value = "" }
        XCTAssertEqual(act("type_submit", 1, "See you at six").detail, "typed 14 chars and pressed Enter; the field is empty now (sent)")
    }

    func testNothingIsTypedIntoAPasswordFieldThatHasTheCursor() {
        let f = field("AXTextField", "")
        f.attrs[kAXSubroleAttribute] = "AXSecureTextField"
        fake.focused = f
        XCTAssertFalse(act("type", nil, "hello").ok)
        XCTAssertEqual(f.value, "")
    }

    // MARK: - Scrolling and finding

    /// A list that only holds the rows near the ones in sight, as chat and music apps do.
    private func chats(_ count: Int, from start: Int = 0) -> (window: FakeApp.Node, top: () -> Int) {
        let list = node("AXGroup", at: box(0, 0, 300, 400), []), area = node("AXScrollArea", at: box(0, 0, 300, 400), [list])
        var top = start
        let draw = {
            list.children = (max(0, top - 1)..<min(count, top + 11)).map { i in
                node("AXGroup", "Person \(i)", at: box(0, CGFloat(i - top) * 40, 300, 40), actions: self.press) }
        }
        draw()
        area.onScroll = { dy in
            let to = max(0, min(count - 10, top - Int(dy / 40)))
            if to != top { top = to; draw() }
        }
        return (node("AXWindow", "Chat", at: box(0, 0, 1000, 400), [area]), { top })
    }

    func testAPersonFarDownTheListIsFoundByScrolling() {
        show(chats(60).window)
        let r = act("find", nil, "Person 47")
        XCTAssertTrue(r.ok, r.detail)
        XCTAssertEqual(r.detail, "found \"Person 47\" and scrolled to it")
    }

    func testAPersonAboveIsFoundToo() {
        show(chats(60, from: 45).window)
        XCTAssertEqual(act("find", nil, "Person 3").detail, "found \"Person 3\" and scrolled to it")   // not Person 38
    }

    func testTheListIsPutBackAboutWhereItWas() {
        let list = chats(60, from: 20)
        show(list.window)
        let r = act("find", nil, "Zelda")
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.detail, "\"Zelda\" is not in this window, also not further down or up its list")
        XCTAssertLessThan(abs(list.top() - 20), 8)   // less than a step off
    }

    /// Everything is in the tree already, also what is far out of sight: no need to scroll.
    func testAWholeListIsNotScrolled() {
        let rows = (0..<100).map { node("AXStaticText", at: box(0, CGFloat($0) * 40, 300, 40), value: "Line \($0)") }
        let area = node("AXScrollArea", at: box(0, 0, 300, 400), rows)
        area.onScroll = { _ in XCTFail("scrolled") }
        show(node("AXWindow", "Notes", at: box(0, 0, 1000, 400), [area]))
        XCTAssertFalse(act("find", nil, "Zelda").ok)
    }

    func testPartOfANumberIsAnotherNumber() {
        XCTAssertFalse(AXActions.holds("alex 1", in: "alex 12"))
        XCTAssertTrue(AXActions.holds("alex 1", in: "alex 12 and alex 1"))
        XCTAssertTrue(AXActions.holds("pri", in: "priya shah"))
    }

    func testScrollingAtTheEndSaysSo() {
        show(chats(60, from: 50).window)
        XCTAssertEqual(act("scroll", id("Person 55"), "down").detail, "scrolled down, but nothing moved: this is the end, or it doesn't scroll")
        XCTAssertEqual(act("scroll", id("Person 55"), "up").detail, "scrolled up")
    }
}
