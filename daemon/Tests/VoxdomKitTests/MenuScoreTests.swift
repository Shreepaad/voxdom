import XCTest
@testable import VoxdomKit

final class MenuScoreTests: XCTestCase {
    func best(_ query: String, _ items: [[String]]) -> [String]? {
        items.map { ($0, AXActions.score(query, $0.last!, path: Array($0.dropLast()))) }
            .filter { $0.1 >= 25 }.max { $0.1 < $1.1 }?.0
    }

    func testOpenFileFindsFileOpenNotAnUnrelatedItem() {
        let items = [["Code", "File Activity"], ["File", "Open…"], ["File", "Open Folder…"], ["File", "Open Recent", "More…"]]
        XCTAssertEqual(best("Open File...", items), ["File", "Open…"])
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
}
