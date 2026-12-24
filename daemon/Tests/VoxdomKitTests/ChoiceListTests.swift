import XCTest
@testable import VoxdomKit

final class ChoiceListTests: XCTestCase {
    func testClickableGroupsAreRowsOnlyInACollection() {
        XCTAssertTrue(AXScraper.holdsItems(role: "AXList", subrole: "AXCollectionList"))
        XCTAssertTrue(AXScraper.holdsItems(role: "AXGroup", subrole: "AXOpaqueProviderGroup"))
        XCTAssertFalse(AXScraper.holdsItems(role: "AXGroup", subrole: ""))
        XCTAssertFalse(AXScraper.holdsItems(role: "AXList", subrole: "AXContentList"))
    }

    /// The last row sticks out below its list: scroll over the part that shows, by less than the list's height.
    func testScrollingFromARowCutOffAtTheBottom() {
        let area = CGRect(x: 0, y: 100, width: 200, height: 300)
        let spot = AXActions.scrollSpot(CGRect(x: 0, y: 390, width: 200, height: 60), in: area)
        XCTAssertEqual(spot?.0, CGPoint(x: 100, y: 395))
        XCTAssertEqual(spot?.1, 240)
        XCTAssertNil(AXActions.scrollSpot(CGRect(x: 0, y: 500, width: 200, height: 60), in: area))
    }

    func testABusyAppHasNotClosedItsTab() {
        XCTAssertTrue(AXActions.isGone(.invalidUIElement, appRunning: true))
        XCTAssertFalse(AXActions.isGone(.cannotComplete, appRunning: true))
        XCTAssertTrue(AXActions.isGone(.cannotComplete, appRunning: false))
        XCTAssertFalse(AXActions.isGone(.success, appRunning: true))
    }

    func testClosingNothingIsNotSuccess() {
        XCTAssertFalse(AXActions(scraper: AXScraper()).closeAll([]).ok)
    }
}
