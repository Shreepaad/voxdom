import Carbon.HIToolbox
import XCTest
@testable import VoxdomKit

final class StopTests: XCTestCase {
    override func tearDown() { Stop.begin(Stop.asks) }

    /// Stopped before the first key or tab: nothing is sent to any app.
    func testAStopEndsTheRunningActionButNotTheNext() {
        Stop.begin(Stop.asks)
        XCTAssertFalse(Stop.asked)
        Stop.ask()
        XCTAssertEqual(Input.type("hello"), 0)
        let tabs = [AXUIElementCreateApplication(getpid())]
        XCTAssertEqual(AXActions(scraper: AXScraper()).closeAll(tabs).detail, "stopped: closed 0 of 1")
        Stop.begin(Stop.asks)   // a request that arrived after the stop
        XCTAssertFalse(Stop.asked)
    }

    func testVoxdomsOwnEscapeIsNotTheUsers() {
        for (pid, stops) in [(Int64(getpid()), false), (0, true)] {
            let hotkey = Hotkey()
            let escaped = expectation(description: "escape")
            escaped.isInverted = !stops
            hotkey.onEscape = { escaped.fulfill() }
            let e = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(kVK_Escape), keyDown: true)!
            e.setIntegerValueField(.eventSourceUnixProcessID, value: pid)
            _ = hotkey.handle(.keyDown, e)
            wait(for: [escaped], timeout: 0.2)
        }
    }
}
