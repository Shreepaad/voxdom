import XCTest
@testable import VoxdomKit

final class DialogScanTimingTests: XCTestCase {
    /// The scan runs on every native screen read: it must stay cheap.
    func testDialogScanIsCheap() {
        _ = AXScraper.systemDialogOwners(excluding: 0)
        let t0 = Date()
        for _ in 0..<20 { _ = AXScraper.systemDialogOwners(excluding: 0) }
        let ms = Date().timeIntervalSince(t0) * 1000 / 20
        print(String(format: "dialog scan: %.2f ms", ms))
        XCTAssertLessThan(ms, 30)
    }
}
