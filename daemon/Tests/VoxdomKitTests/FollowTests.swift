import XCTest
@testable import VoxdomKit

final class FollowTests: XCTestCase {
    func testStaysOnItsAppUnlessAnActionBroughtAnotherForward() {
        var f = FrontFollow()
        XCTAssertEqual(f.target(pinned: 1, front: 2, launched: nil), 1)        // nothing done yet
        f.actionBegins(front: 1)
        XCTAssertEqual(f.target(pinned: 1, front: 1, launched: nil), 1)
        XCTAssertEqual(f.target(pinned: 1, front: 2, launched: nil), 2)        // the click opened app 2
        f.actionBegins(front: 3)                                               // you switched before it acted
        XCTAssertEqual(f.target(pinned: 1, front: 3, launched: .distantPast), 1)
    }

    func testAppsYouSwitchToAfterTheResultWasReadAreNotFollowed() {
        var f = FrontFollow()
        f.actionBegins(front: 1)
        f.actionOver()
        XCTAssertEqual(f.target(pinned: 1, front: 2, launched: Date().addingTimeInterval(1)), 1)
    }

    func testFollowsAnAppThatWasSlowToStart() {
        var f = FrontFollow()
        f.actionBegins(front: 2)   // it had come forward by the time of the next action
        XCTAssertEqual(f.target(pinned: 1, front: 2, launched: Date().addingTimeInterval(1)), 2)
    }

    func testOnlyThePageTheExtensionReadsIsLeftOut() {
        let page = (url: "https://a.com/x#top", title: "A page")
        XCTAssertTrue(AXScraper.samePage("https://a.com/x", "", page))
        XCTAssertTrue(AXScraper.samePage("", "A page", page))
        XCTAssertFalse(AXScraper.samePage("brave://tab-search.top-chrome/", "Tab search", page))
        XCTAssertFalse(AXScraper.samePage("", "", page))
    }

    func testAControlWithoutANameSaysSo() {
        let e = AXElementInfo(id: 4, role: "button", name: "", value: nil, states: [], context: nil, bounds: nil,
                              sensitive: false, options: nil)
        XCTAssertEqual(AXScraper.Walker.fmt(e), "[4] button (no label)")
    }
}
