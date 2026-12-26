import XCTest
@testable import VoxdomKit

final class MenuScoreTests: XCTestCase {
    func best(_ query: String, _ items: [[String]]) -> [String]? {
        AXActions.bestItem(query, items.map { ($0, true) }).map { items[$0] }
    }

    func testOpenFileFindsFileOpenNotAnUnrelatedItem() {
        let items = [["Code", "File Activity"], ["File", "Open…"], ["File", "Open Folder…"], ["File", "Open Recent", "More…"]]
        XCTAssertEqual(best("Open File...", items), ["File", "Open…"])
    }

    func testMovingAWindowPicksThatHalf() {
        let items = [["Window", "Minimize"], ["Window", "Fill"], ["Window", "Center"], ["Window", "Move & Resize", "Left & Right"],
                     ["Window", "Move & Resize", "Left"], ["Window", "Move & Resize", "Top Left"], ["Window", "Left notes.txt"]]
        XCTAssertEqual(best("Window Move & Resize Left", items), ["Window", "Move & Resize", "Left"])
        XCTAssertEqual(best("Window Fill", items), ["Window", "Fill"])
    }

    func testAWindowNamedLikeTheCommandIsNotChosen() {
        let items = [["File", "Open Recent", "Window Fill"], ["Window", "Fill"], ["Window", "Move & Resize", "Left"],
                     ["Window", "Fill"], ["Window", "Left"], ["Window", "Window Move & Resize Left"]]
        XCTAssertEqual(AXActions.bestItem("Window Fill", items.map { ($0, true) }), 1)
        XCTAssertEqual(AXActions.bestItem("Window Move & Resize Left", items.map { ($0, true) }), 2)
    }

    func testADisabledItemIsNotSwappedForASimilarOne() {
        let items = [(path: ["Window", "Move & Resize", "Left"], enabled: false),
                     (path: ["Window", "Move & Resize", "Left & Right"], enabled: true)]
        XCTAssertEqual(AXActions.bestItem("Window Move & Resize Left", items), 0)
    }

    func testOneSharedWordIsNotAMatch() {
        XCTAssertNil(best("Open File...", [["Code", "File Activity"], ["Edit", "Find"]]))
    }

    func testExactAndPrefixStillWin() {
        let items = [["File", "Export as PDF…"], ["File", "Export"], ["View", "Show Sidebar"]]
        XCTAssertEqual(best("Export as PDF", items), ["File", "Export as PDF…"])
        XCTAssertEqual(best("show sidebar", items), ["View", "Show Sidebar"])
        XCTAssertEqual(best("New Note", [["File", "New Note"], ["File", "New Folder"]]), ["File", "New Note"])
    }

    func testWordsInsideOtherWordsDoNotMatch() {
        // "View" used to choose the bookmark "Top Interview 150" (interVIEW).
        let items = [["Bookmarks", "Top Interview 150 - Study Plan - LeetCode"], ["Edit", "Find"]]
        XCTAssertNil(best("View", items))
    }

    func testUserContentMenusOnlyWhenNamed() {
        let items = [["Bookmarks", "Dark Mode Tips"], ["View", "Dark Mode"]]
        XCTAssertEqual(best("dark mode", items), ["View", "Dark Mode"])
        XCTAssertEqual(best("dark mode tips", [["Bookmarks", "Dark Mode Tips"]]), ["Bookmarks", "Dark Mode Tips"])
    }

    func testAWholeMenuIsListedNotGuessed() {
        let paths = [["View", "Developer", "View Source"], ["View", "Always Show Bookmarks Bar"], ["File", "New Tab"]]
        let listing = AXActions.menuListing("view", paths)
        XCTAssertNotNil(listing)
        XCTAssertTrue(listing!.contains("Developer > View Source"))
        XCTAssertFalse(listing!.contains("New Tab"))
        XCTAssertNil(AXActions.menuListing("new tab", paths))
    }

    func testSaysWhatItFoundWhenThatNeedsAYes() {
        let risky = ["trash", "send"]
        XCTAssertTrue(AXActions.unsaid("Move to", item: "Move to Trash", risky: risky))
        XCTAssertFalse(AXActions.unsaid("Move to Trash", item: "Move to Trash", risky: risky))
        XCTAssertFalse(AXActions.unsaid("New", item: "New Sender", risky: risky))
        XCTAssertFalse(AXActions.unsaid("Move to", item: "Move to Trash", risky: []))
    }
}
