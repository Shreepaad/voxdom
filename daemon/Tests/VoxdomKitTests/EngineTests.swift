import XCTest
@testable import VoxdomKit

final class EngineTests: XCTestCase {
    /// A made-up app on disk: the framework's name says nothing, its files do.
    private func app(_ framework: String, _ files: [String]) throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).app")
        let dir = url.appendingPathComponent("Contents/Frameworks/\(framework)/Resources")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        for f in files { try Data().write(to: dir.appendingPathComponent(f)) }
        addTeardownBlock { try? FileManager.default.removeItem(at: url) }
        return url
    }

    func testWhatAnAppIsBuiltOn() throws {
        let chromium = ["icudtl.dat", "resources.pak", "Info.plist"]
        XCTAssertEqual(AXScraper.engine(of: try app("Chromium Embedded Framework.framework", chromium)), .chromium)
        XCTAssertEqual(AXScraper.engine(of: try app("Tuneful Core.framework", chromium)), .chromium)
        XCTAssertEqual(AXScraper.engine(of: try app("Electron Framework.framework", chromium)), .electron)
        XCTAssertEqual(AXScraper.engine(of: try app("Text Framework.framework", ["Info.plist"])), .other)
        XCTAssertEqual(AXScraper.engine(of: try app("QtWebEngineCore.framework", ["icudtl.dat", "qtwebengine_resources.pak"])), .other)
        XCTAssertEqual(AXScraper.engine(of: nil), .other)
    }

    func testAWebPageInstalledAsAnAppIsItsBrowser() {
        XCTAssertEqual(AXScraper.engine(frameworks: [], infoKeys: ["CFBundleName", "CrAppModeShortcutID"]), .chromium)
        XCTAssertEqual(AXScraper.engine(frameworks: [], infoKeys: ["CFBundleName"]), .other)
    }

    /// Asked again within two seconds, Chromium starts counting anew and never builds its tree.
    func testChromiumIsNotAskedAtEveryRead() {
        let now = Date()
        XCTAssertTrue(AXScraper.asksAgain(last: nil, now: now))
        XCTAssertFalse(AXScraper.asksAgain(last: now.addingTimeInterval(-1.5), now: now))
        XCTAssertTrue(AXScraper.asksAgain(last: now.addingTimeInterval(-11), now: now))
    }

    func testOnlyATreeStillBeingBuiltIsReadAgain() {
        let again = { (e: AXScraper.Engine, elements: Int, nodes: Int, tries: Int, s: Double) in
            AXScraper.readAgain(e, elements: elements, nodes: nodes, pageElsewhere: false, tries: tries, seconds: s)
        }
        XCTAssertTrue(again(.chromium, 9, 17, 0, 0.1))    // window buttons and a few controls
        XCTAssertTrue(again(.chromium, 9, 17, 7, 2.4))
        XCTAssertFalse(again(.chromium, 9, 17, 9, 2.7))   // it really shows this little
        XCTAssertFalse(again(.chromium, 30, 200, 0, 0.1))
        XCTAssertFalse(again(.electron, 9, 17, 4, 1.3))
        XCTAssertFalse(again(.other, 9, 17, 0, 0.1))      // an ordinary small window
        XCTAssertTrue(again(.other, 2, 4, 0, 0.1))
        XCTAssertFalse(again(.other, 2, 4, 1, 0.7))
        XCTAssertFalse(again(.other, 2, 4, 0, 60))
        // The page is read by the extension: what is left here is small and complete.
        XCTAssertFalse(AXScraper.readAgain(.chromium, elements: 12, nodes: 20, pageElsewhere: true, tries: 0, seconds: 0.1))
    }
}
