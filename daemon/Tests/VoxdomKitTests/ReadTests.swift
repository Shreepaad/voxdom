import XCTest
@testable import VoxdomKit

final class ReadTests: XCTestCase {
    func testExcerptStartsNearTheQuery() {
        let a = AXActions(scraper: AXScraper())
        let text = String(repeating: "filler ", count: 100) + "Abstract. Positivity is undecidable."
        let e = a.excerpt(text, "abstract")
        XCTAssertTrue(e.hasPrefix("…"))
        XCTAssertTrue(e.contains("Abstract. Positivity is undecidable."))
        XCTAssertLessThan(e.count, 260)
        XCTAssertEqual(a.excerpt(text, ""), text)          // no query: everything
        XCTAssertEqual(a.excerpt(text, "missing"), text)   // not found: everything
    }
}
