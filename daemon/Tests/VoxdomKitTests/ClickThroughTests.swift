import XCTest
@testable import VoxdomKit

final class ClickThroughTests: XCTestCase {
    /// Nothing is posted: only what the card is told.
    func testTheCardTakesTheMouseAgainAfterTheLastEvent() {
        var ignoring = false, changes: [Bool] = []
        let through = ClickThrough(delay: 0.05) { ignoring = $0; changes.append($0) }
        through(true)
        XCTAssertTrue(ignoring)
        through(false)
        XCTAssertTrue(ignoring)   // the event may not have landed yet
        through(true)             // a second action before the first's delay is over
        RunLoop.main.run(until: Date().addingTimeInterval(0.12))
        XCTAssertTrue(ignoring)
        through(false)
        RunLoop.main.run(until: Date().addingTimeInterval(0.12))
        XCTAssertEqual(changes, [true, true, false])
    }

    func testFromAnotherThreadItIsInEffectOnReturn() {
        var ignoring = false
        let through = ClickThrough(delay: 0) { ignoring = $0 }
        let done = expectation(description: "done")
        DispatchQueue.global().async {
            through(true)
            XCTAssertTrue(ignoring)
            done.fulfill()
        }
        wait(for: [done], timeout: 1)
    }
}
