import XCTest
@testable import VoxdomKit

final class ScrollTests: XCTestCase {
    override func tearDown() { Stop.begin(Stop.asks) }

    private let area = CGRect(x: 0, y: 100, width: 300, height: 400)
    private func row(_ y: CGFloat, height: CGFloat = 20) -> CGRect { CGRect(x: 0, y: y, width: 300, height: height) }

    func testAnUnknownDirectionIsRefused() throws {
        Stop.begin(Stop.asks)
        let r = AXActions(scraper: AXScraper()).execute(["tool": "scroll", "text": "sideways"], pid: nil)
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.detail, "can't scroll \"sideways\": use up, down, left, right, top, bottom")
    }

    func testInViewMeansInsideEveryAreaAroundIt() {
        XCTAssertTrue(AXActions.isShown(row(200), in: [area]))
        XCTAssertFalse(AXActions.isShown(row(490), in: [area]))    // half cut off
        XCTAssertFalse(AXActions.isShown(row(3000), in: [area]))
        XCTAssertFalse(AXActions.isShown(row(200), in: [area, CGRect(x: 0, y: 300, width: 300, height: 400)]))
        XCTAssertTrue(AXActions.isShown(row(150, height: 2000), in: [area]))   // taller than the area
        XCTAssertFalse(AXActions.isShown(row(450, height: 2000), in: [area]))
    }

    /// Row at 3000 in 4400 of content: 2710 below the middle, 4000 of travel.
    func testTheBarGoesWhereTheRowIsInTheMiddle() {
        XCTAssertEqual(AXActions.barValue(0, showing: row(3000), in: area, travel: 4000), 0.6775, accuracy: 0.0001)
        XCTAssertEqual(AXActions.barValue(0.9, showing: row(9000), in: area, travel: 4000), 1)
        XCTAssertEqual(AXActions.barValue(0.1, showing: row(-9000), in: area, travel: 4000), 0)
        XCTAssertEqual(AXActions.barValue(0.5, showing: row(3000), in: area, travel: 0), 0.6, accuracy: 0.0001)   // a first try
        XCTAssertEqual(AXActions.travel(moved: 400, by: 0.1) ?? 0, 4000, accuracy: 0.01)
        XCTAssertEqual(AXActions.travel(moved: -400, by: -0.1) ?? 0, 4000, accuracy: 0.01)
        XCTAssertNil(AXActions.travel(moved: 0, by: 0.1))
        XCTAssertNil(AXActions.travel(moved: 400, by: 0))
    }

    func testFindSaysWhenItCouldNotScroll() {
        XCTAssertEqual(AXActions.foundIt("Omar", shown: true, "").detail, "found \"Omar\" and scrolled to it")
        XCTAssertEqual(AXActions.foundIt("Omar", shown: false, "").detail, "found \"Omar\", but couldn't scroll to it")
        XCTAssertFalse(AXActions.foundIt("Omar", shown: false, "").ok)
        XCTAssertTrue(AXActions.foundIt("Omar", shown: nil, "").detail.contains("couldn't tell"))
    }

    func testScrollingToTheEndStopsWhenNothingMoves() {
        var moves: [Bool?] = [true, nil, true, false, true, false, false, true]   // more was loaded once
        XCTAssertEqual(AXActions.untilStill(stopped: { false }) { moves.removeFirst() }, .reached)
        XCTAssertEqual(moves.count, 1)
        XCTAssertEqual(AXActions.untilStill(seconds: 0.02, stopped: { false }) { true }, .unsure)   // a page without an end
        XCTAssertEqual(AXActions.untilStill(stopped: { true }) { XCTFail("scrolled after a stop"); return true }, .stopped)
        XCTAssertFalse(AXActions.ended(.stopped, "bottom").ok)
        XCTAssertTrue(AXActions.ended(.unsure, "bottom").detail.contains("couldn't tell"))
    }

    func testWhetherAnythingMoved() {
        XCTAssertEqual(AXActions.moved([row(200), row(300)], [row(200), row(100)], in: area), true)
        XCTAssertEqual(AXActions.moved([row(200)], [nil], in: area), true)   // scrolled away and gone
        XCTAssertEqual(AXActions.moved([row(200), nil], [row(200), nil], in: area), false)
        XCTAssertNil(AXActions.moved([area], [area], in: area))   // only the area itself: can't tell
        XCTAssertNil(AXActions.moved([], [], in: area))
    }
}
