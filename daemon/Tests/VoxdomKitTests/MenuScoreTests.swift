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
}
