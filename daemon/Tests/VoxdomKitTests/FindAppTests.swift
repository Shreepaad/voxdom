import XCTest
@testable import VoxdomKit

/// Only looks apps up, opens none.
final class FindAppTests: XCTestCase {
    func testFinderIsFoundThoughItIsInNoApplicationsFolder() {
        XCTAssertEqual(AXActions.findApp("Finder")?.lastPathComponent, "Finder.app")
    }

    func testAppsInTheUsualFoldersAreFoundAsBefore() {
        XCTAssertEqual(AXActions.findApp("notes")?.lastPathComponent, "Notes.app")
        XCTAssertEqual(AXActions.findApp("settings")?.lastPathComponent, "System Settings.app")
        XCTAssertNil(AXActions.findApp("no such app at all"))
        XCTAssertNil(AXActions.findApp(" "))
    }

    func testAShortNameFindsTheWholeOne() throws {
        for (said, app) in [("word", "Microsoft Word"), ("chrome", "Google Chrome"), ("vscode", "Visual Studio Code"),
                            ("vs code", "Visual Studio Code"), ("code", "Visual Studio Code"), ("activity", "Activity Monitor")] {
            guard FileManager.default.fileExists(atPath: "/Applications/\(app).app") || app == "Activity Monitor" else { continue }
            XCTAssertEqual(AXActions.findApp(said)?.lastPathComponent, app + ".app", said)
        }
    }
}
