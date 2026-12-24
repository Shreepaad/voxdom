import XCTest
@testable import VoxdomKit

final class ActionMatchTests: XCTestCase {
    func testQuitMatchesWholeWordsOnly() {
        let names = ["App Store", "WhatsApp", "Xcode", "Google Chrome", "Google Drive", "Chrome"]
        XCTAssertEqual(AXActions.appsNamed("code", names), [])
        XCTAssertEqual(AXActions.appsNamed("app", names), [])
        XCTAssertEqual(AXActions.appsNamed("app store", names), [0])
        XCTAssertEqual(AXActions.appsNamed("google drive app", names), [4])
        XCTAssertEqual(AXActions.appsNamed("chrome", names), [5])   // exactly that name wins
        XCTAssertEqual(AXActions.appsNamed("google", names), [3, 4])   // two fit: quitApp asks which
        XCTAssertEqual(AXActions.appsNamed("...", names), [])
    }

    func testAClickNeverMatchesFromInsideAWord() {
        XCTAssertFalse(AXActions.startsAtWord("follow", in: "unfollow"))
        XCTAssertTrue(AXActions.startsAtWord("follow", in: "unfollow or follow"))
        XCTAssertTrue(AXActions.startsAtWord("follow", in: "following"))
        XCTAssertFalse(AXActions.startsAtWord("5", in: "15"))
        XCTAssertTrue(AXActions.startsAtWord("登录", in: "立即登录"))
        XCTAssertTrue(AXActions.startsAtWord("+ new", in: "a+ new"))
    }

    func testChoosingReportsWhatTheControlShows() {
        XCTAssertEqual(AXActions.chosen("Red", accepted: true, shows: "Red").detail, "selected Red")
        XCTAssertFalse(AXActions.chosen("Red", accepted: false, shows: "Blue").ok)
        for shows in [nil, "Blue"] {
            let r = AXActions.chosen("Red", accepted: true, shows: shows)
            XCTAssertTrue(r.ok)
            XCTAssertTrue(r.detail.contains("couldn't confirm"))
        }
    }

    func testAnOpenedAppIsNamedInTheReply() {
        XCTAssertEqual(ActionResult(true, "", launched: 42).json["launched"] as? Int, 42)
        XCTAssertNil(ActionResult(true, "").json["launched"])
    }

    func testTheReplySaysWhichPageIsShown() {
        let snap = AXSnapshot(pid: 1, app: "", window: "")
        snap.url = "https://example.com/inbox"
        XCTAssertEqual(snap.json()["url"] as? String, "https://example.com/inbox")
    }

    func testWaitingForAPictureHasALimit() {
        XCTAssertEqual(Capture.wait(2) { ["a": 1] }?["a"] as? Int, 1)
        let t = Date()
        XCTAssertNil(Capture.wait(0.1) { try? await Task.sleep(nanoseconds: 1_000_000_000); return ["a": 1] })
        XCTAssertLessThan(Date().timeIntervalSince(t), 0.9)
    }
}
