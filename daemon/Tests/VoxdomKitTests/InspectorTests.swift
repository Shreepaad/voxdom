import XCTest
@testable import VoxdomKit

final class InspectorTests: XCTestCase {
    func step(_ m: InspectorModel, _ n: Int, request: String = "star this repo", mode: String = "whole") {
        m.handle(["type": "inspect_step", "step": n, "request": request, "app": "Brave Browser", "url": "github.com",
                  "mode": mode, "prompt": "Screen:\n[24] button \"Star\"\n\nSteps so far: none\nRequest: \(request)",
                  "elements": 1, "page_wait_ms": 0])
    }

    func testEventsBuildCommandsAndSteps() {
        let m = InspectorModel()
        m.handle(["type": "transcript", "text": "star this repo"])
        step(m, 1)
        m.handle(["type": "inspect_text", "step": 1, "text": "", "start": true])
        m.handle(["type": "inspect_result", "step": 1, "output": "click 24\nsay: Starring.",
                  "actions": [["action": ["tool": "click", "element_id": 24, "text": NSNull()], "status": "ok", "detail": ""]],
                  "note": "", "doubts": [["at": 7, "text": "4", "p": 0.52, "alts": [["text": "7", "p": 0.31]]]],
                  "reasoning_cut": false,
                  "timing": ["snapshot_ms": 40, "page_wait_ms": 0, "prep_ms": 2, "ttft_ms": 180, "gen_ms": 900,
                             "gen_tokens": 10, "prompt_tokens": 1000, "cached_tokens": 800]])
        m.handle(["type": "inspect_settle", "step": 1, "settle_ms": 250])
        step(m, 2, mode: "changes")
        m.handle(["type": "inspect_text", "step": 2, "text": "why:", "start": true])
        m.handle(["type": "inspect_result", "step": 2, "output": " starred.\nclick 24",
                  "actions": [["action": ["tool": "click", "element_id": 24], "status": "repeat",
                               "detail": "not repeated: step 1 already did exactly this"]],
                  "doubts": [], "timing": [:]])
        m.handle(["type": "agent_done", "status": "done", "speech": "Starred."])

        XCTAssertEqual(m.commands.count, 1)
        let c = m.commands[0]
        XCTAssertEqual(c.heard, "star this repo")
        XCTAssertEqual(c.status, "done")
        XCTAssertEqual(c.steps.map(\.number), [1, 2])
        XCTAssertEqual(c.steps[0].state, .ok)
        XCTAssertEqual(c.steps[0].actedIds, [24])
        XCTAssertEqual(c.steps[0].elementLine(24), "[24] button \"Star\"")
        XCTAssertEqual(c.steps[0].timing?.newTokens, 200)
        XCTAssertEqual(c.steps[0].settleMs, 250)
        XCTAssertEqual(c.steps[0].doubts.first?.alts.first?.text, "7")
        XCTAssertEqual(c.steps[1].state, .refused)
        XCTAssertEqual(c.steps[1].shownOutput, "why: starred.\nclick 24")
        XCTAssertEqual(c.steps[1].changeCount, 0)
        XCTAssertTrue(InspectorModel.dump(c, c.steps[1]).contains("repeat: not repeated"))
    }

    func testKeepsOnlyTheLastTenCommands() {
        let m = InspectorModel()
        for i in 0..<13 {
            step(m, 1, request: "command \(i)")
            m.handle(["type": "agent_done", "status": "done", "speech": ""])
        }
        XCTAssertEqual(m.commands.count, InspectorModel.maxCommands)
        XCTAssertEqual(m.commands.first?.request, "command 3")
        XCTAssertEqual(m.current?.command.request, "command 12")
    }

    func testDoubtContextAndFollow() {
        XCTAssertEqual(DoubtText.context("why: x\nclick 24", at: 14), "why: x ⏎ click 2")
        XCTAssertEqual(DoubtText.context("abc", at: 99), "abc")   // out of range: clamped
        let m = InspectorModel()
        step(m, 1); step(m, 2)
        m.select(command: m.commands[0].id, step: 1)
        XCTAssertFalse(m.follow)
        XCTAssertEqual(m.current?.step?.number, 1)
        step(m, 3)
        XCTAssertEqual(m.current?.step?.number, 1)   // stays on the picked step
        m.follow = true
        XCTAssertEqual(m.current?.step?.number, 3)
    }
}
