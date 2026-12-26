import AVFoundation
import FluidAudio
import XCTest
@testable import VoxdomKit

final class FavouredTests: XCTestCase {
    func testOnlyNamesAreListenedFor() async {
        let terms = await Favoured.terms(["Mail", "Settings", "Thandiwe", "Omar Reyes", "Sign out", "lichess.org", "thandiwe",
                                          "Siobhan", "A Title With Many Words"])
        XCTAssertEqual(terms.filter { !["Omar", "Reyes"].contains($0) }, ["Thandiwe", "Omar Reyes", "lichess.org", "Siobhan"])
        let many = await Favoured.terms((0..<900).map { "Zanep Qurv\($0)x" })
        XCTAssertEqual(many.count, Favoured.most)
        let none = await Favoured.terms([])
        XCTAssertEqual(none, [])
    }

    func testAWordSpelledRightIsKept() async {
        func after(_ text: String, _ c: (Range<Int>, String, String)...) async -> String {
            await Favoured.apply(c.map { (words: $0.0, heard: $0.1, name: $0.2) }, to: text).text
        }
        var t = await after("Scroll to the bottom of the page.", (6..<7, "page.", "Paige"))
        XCTAssertEqual(t, "Scroll to the bottom of the page.")
        t = await after("Ask Hannah, then London.", (1..<2, "Hannah,", "Anna"), (3..<4, "London.", "Landon"))
        XCTAssertEqual(t, "Ask Hannah, then London.")
        t = await after("Message Priyanta, then open Code Forces.", (1..<2, "Priyanta,", "Priyantha"), (4..<6, "Code Forces.", "Codeforces"))
        XCTAssertEqual(t, "Message Priyantha, then open Codeforces.")
        t = await after("Call ZANEP now", (1..<2, "ZANEP", "Zeynep"))
        XCTAssertEqual(t, "Call Zeynep now")
        t = await after("Call Zanep now", (0..<1, "Zanep", "Zeynep"), (2..<9, "now", "Noor"))   // not where it says
        XCTAssertEqual(t, "Call Zanep now")
    }

    /// The library's warnings can have names from the screen in them.
    func testNamesAreNotLogged() {
        Transcriber.keepQuiet()
        XCTAssertGreaterThanOrEqual(AppLogger.minimumLevel, .error)
    }

    func testTheEngineIsToldWhatWasHeardFirst() async {
        let both = await Favoured.apply([(words: 1..<2, heard: "Priyanta,", name: "Priyantha"), (words: 3..<5, heard: "Code Forces.", name: "Codeforces")],
                                        to: "Message Priyanta, open Code Forces.")
        XCTAssertEqual(both.text, "Message Priyantha, open Codeforces.")
        XCTAssertEqual(both.message?["text"] as? String, "Message Priyanta, open Code Forces.")
        XCTAssertEqual(both.message?["changes"] as? [[String]], [["Priyanta", "Priyantha"], ["Code Forces", "Codeforces"]])
        XCTAssertNil(Heard("Message Omar").message)
        let same = await Favoured.apply([(words: 1..<2, heard: "Hannah", name: "Anna")], to: "Call Hannah")
        XCTAssertNil(same.message)
    }

    func testTheNamesMessageDropsWhatWasHeardWithoutThem() async {
        let r = Recording(), t = Transcriber()
        r.setPartial(count: 5, Heard("Message Priyanta"))
        for m in [["type": "names"], ["names": [String]()], ["names": 3]] as [[String: Any]] {
            await t.favour(message: m, for: r)
            XCTAssertEqual(r.latestPartial()?.heard.text, "Message Priyanta")
        }
        await t.favour(message: ["type": "names", "names": ["Priyantha Perera"]], for: r)
        XCTAssertNil(r.latestPartial())
    }

    /// Loads the real models. Run with VOXDOM_NAMES_TEST=/path/to/clip.wav (16 kHz mono, "Message Priyantha ...").
    func testRealModelHearsAName() async throws {
        guard let path = ProcessInfo.processInfo.environment["VOXDOM_NAMES_TEST"] else { throw XCTSkip("set VOXDOM_NAMES_TEST") }
        let f = try AVAudioFile(forReading: URL(fileURLWithPath: path), commonFormat: .pcmFormatFloat32, interleaved: false)
        let buf = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: AVAudioFrameCount(f.length))!
        try f.read(into: buf)
        let samples = Array(UnsafeBufferPointer(start: buf.floatChannelData![0], count: Int(buf.frameLength)))
        let t = Transcriber.shared
        _ = try await t.load()
        await t.favour(["Priyantha Perera"])       // before the small model is there: as before
        let before = await t.transcribe(samples)
        try await t.loadNames()
        await t.favour(["Priyantha Perera"])
        let heard = await t.hear(samples), with = heard.text
        XCTAssertEqual(heard.first, before)
        await t.favour([])
        let after = await t.transcribe(samples)
        XCTAssertFalse(before.contains("Priyantha"))
        XCTAssertTrue(with.contains("Priyantha"), with)
        XCTAssertEqual(after, before)
    }
}
