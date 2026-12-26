import Carbon.HIToolbox
import XCTest
@testable import VoxdomKit

/// Events are made and handed to the handler: none is posted.
final class ConfirmKeyTests: XCTestCase {
    func testReturnCountsOnlyAsANewPressAfterTheQuestionWasUp() {
        let hotkey = Hotkey()
        var time = Date(), answers: [Bool] = []
        hotkey.now = { time }
        hotkey.onConfirmKey = { answers.append($0) }
        func press(_ key: Int, repeated: Bool = false) {
            let e = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(key), keyDown: true)!
            e.setIntegerValueField(.keyboardEventAutorepeat, value: repeated ? 1 : 0)
            XCTAssertNil(hotkey.handle(.keyDown, e), "never reaches the app while a question is up")
        }
        func delivered() {
            let done = expectation(description: "main queue")
            DispatchQueue.main.async { done.fulfill() }
            wait(for: [done], timeout: 2)
        }
        hotkey.capturingConfirm = true
        press(kVK_Return)                       // was on its way when the question came up
        time += 0.4
        press(kVK_Return)
        time += 1
        press(kVK_Return, repeated: true)       // held down
        delivered()
        XCTAssertEqual(answers, [])
        press(kVK_Return)
        delivered()
        XCTAssertEqual(answers, [true])

        hotkey.capturingConfirm = true          // the next question: its own half second
        press(kVK_Return)
        press(kVK_Escape)                       // no needs no waiting
        delivered()
        XCTAssertEqual(answers, [true, false])
    }
}
