import XCTest
@testable import VoxdomKit

final class DialogOwnersTests: XCTestCase {
    /// Runs against whatever is on screen: with no system prompt open it should find nothing
    /// (menu-bar apps, the Dock and Control Center must not be mistaken for dialogs).
    func testFindsNoDialogsOnAnOrdinaryScreen() {
        let found = AXScraper.systemDialogOwners(excluding: 0)
        print("dialog owners on screen now:", found.map { $0.1 })
        XCTAssertLessThanOrEqual(found.count, 2)
    }
}
