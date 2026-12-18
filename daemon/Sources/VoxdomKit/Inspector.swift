import AppKit
import SwiftUI

// The Inspector: a debug window that shows, live, what the model reads each step,
// what it writes, where it was unsure, and what each action did.
// Everything is kept in memory only (the last 10 commands) and never written anywhere.

// MARK: - Model

public final class InspectorModel: ObservableObject {
    public static let maxCommands = 10

    public struct Doubt: Equatable {
        public struct Alt: Equatable { public var text: String; public var p: Double }
        public var at: Int
        public var text: String
        public var p: Double
        public var alts: [Alt]
    }

    public struct Action: Equatable {
        public var tool: String
        public var elementId: Int?
        public var text: String?
        public var status: String
        public var detail: String

        /// e.g. `click [24]` or `type [3] "hello"`.
        public var summary: String {
            var s = tool
            if let elementId { s += " [\(elementId)]" }
            if let text, !text.isEmpty {
                let t = text.count > 80 ? String(text.prefix(80)) + "…" : text
                s += " \"\(t)\""
            }
            return s
        }
    }

    public struct Timing: Equatable {
        public var snapshotMs = 0, pageWaitMs = 0, prepMs = 0, ttftMs = 0, genMs = 0
        public var genTokens = 0, promptTokens = 0, cachedTokens = 0
        public var newTokens: Int { max(0, promptTokens - cachedTokens) }
    }

    public struct Step: Identifiable, Equatable {
        public var id: Int { number }
        public var number: Int
        public var app = ""
        public var url = ""
        public var mode = "whole"
        public var prompt = ""
        public var elements = 0
        public var pageWaitMs = 0
        /// The forced start of the model's output ("why:" or ""), not part of `output`.
        public var prefix = ""
        /// Streamed output so far (includes `prefix`).
        public var live = ""
        /// Final output (without `prefix`); nil while the model is still writing.
        public var output: String?
        public var actions: [Action] = []
        public var note = ""
        public var doubts: [Doubt] = []
        public var reasoningCut = false
        public var timing: Timing?
        public var settleMs: Int?

        public var finished: Bool { output != nil }
        /// The text to show: final output with its forced prefix, or the live stream.
        public var shownOutput: String { output.map { prefix + $0 } ?? live }
        public var isChanges: Bool { mode == "changes" }

        /// Number of change lines in the "Screen now:" block, nil when the whole screen was sent.
        public var changeCount: Int? {
            guard isChanges else { return nil }
            var n = 0, inBlock = false
            for line in prompt.split(separator: "\n", omittingEmptySubsequences: false) {
                if line.hasPrefix("Screen now:") { inBlock = true; continue }
                if line.hasPrefix("Request:") { inBlock = false }
                if inBlock && line.hasPrefix("- ") { n += 1 }
            }
            return n
        }

        public enum State { case running, ok, error, refused, terminal, cancelled }
        public var state: State {
            guard finished, let main = actions.first else { return finished ? .error : .running }
            let all = actions.map(\.status)
            if all.contains("error") { return .error }
            switch main.status {
            case "ok": return all.contains(where: { $0 == "repeat" || $0 == "blocked" }) ? .refused : .ok
            case "repeat", "blocked": return .refused
            case "cancelled": return .cancelled
            case "skipped": return .terminal
            default: return .error
            }
        }

        /// The element numbers this step's actions point at.
        public var actedIds: [Int] {
            var seen: [Int] = []
            for a in actions { if let i = a.elementId, !seen.contains(i) { seen.append(i) } }
            return seen
        }

        /// The screen line for element N (first one in the prompt), trimmed.
        public func elementLine(_ n: Int) -> String? {
            let tag = "[\(n)]"
            for line in prompt.split(separator: "\n") where line.contains(tag) {
                let t = line.trimmingCharacters(in: .whitespaces)
                if t.hasPrefix("- ") || t.first?.isNumber == true { continue }  // changes / history lines
                return t
            }
            return nil
        }
    }

    public struct Command: Identifiable, Equatable {
        public let id = UUID()
        public var request: String
        public var heard = ""
        /// nil while running; else done | answer | ask_user | cancelled | error | stuck | max_steps.
        public var status: String?
        public var speech = ""
        public var steps: [Step] = []
        public var started = Date()
    }

    @Published public var commands: [Command] = []   // oldest first
    /// When true, the newest step of the newest command is shown and followed.
    @Published public var follow = true
    @Published public var selectedCommand: UUID?
    @Published public var selectedStep: Int?

    private var pendingHeard = ""
    private var textBuffer: [(step: Int, text: String)] = []
    private var flushScheduled = false

    public init() {}

    // MARK: Selection

    public var current: (command: Command, step: Step?)? {
        guard let newest = commands.last else { return nil }
        if follow { return (newest, newest.steps.last) }
        let c = commands.first { $0.id == selectedCommand } ?? newest
        let s = c.steps.first { $0.number == selectedStep } ?? c.steps.last
        return (c, s)
    }

    public func select(command: UUID, step: Int?) {
        guard let c = commands.first(where: { $0.id == command }) else { return }
        let s = step ?? c.steps.last?.number
        selectedCommand = command
        selectedStep = s
        follow = command == commands.last?.id && s == c.steps.last?.number
    }

    /// The window closed: the engine stops sending, so a running command won't get its end.
    public func stoppedWatching() {
        flushText()
        updateLast { c in if c.status == nil { c.status = "unwatched" } }
    }

    public func clear() {
        commands = []
        follow = true
        selectedCommand = nil
        selectedStep = nil
    }

    // MARK: Events (call on the main thread)

    public func handle(_ m: [String: Any]) {
        let type = m["type"] as? String ?? ""
        switch type {
        case "transcript":
            pendingHeard = m["text"] as? String ?? ""
        case "inspect_step":
            flushText()
            let n = int(m["step"]) ?? 1
            let request = m["request"] as? String ?? ""
            if n <= 1 || commands.isEmpty || commands.last?.status != nil {
                var c = Command(request: request)
                c.heard = pendingHeard
                pendingHeard = ""
                commands.append(c)
                if commands.count > Self.maxCommands { commands.removeFirst(commands.count - Self.maxCommands) }
            }
            var s = Step(number: n)
            s.app = m["app"] as? String ?? ""
            s.url = m["url"] as? String ?? ""
            s.mode = m["mode"] as? String ?? "whole"
            s.prompt = m["prompt"] as? String ?? ""
            s.elements = int(m["elements"]) ?? 0
            s.pageWaitMs = int(m["page_wait_ms"]) ?? 0
            updateLast { c in
                if c.request.isEmpty { c.request = request }
                c.steps.removeAll { $0.number >= n }
                c.steps.append(s)
            }
        case "inspect_text":
            let n = int(m["step"]) ?? 0
            let text = m["text"] as? String ?? ""
            if let start = m["start"] as? Bool {
                flushText()
                updateStep(n) { s in
                    if start {          // a new generation (also the retry after a malformed reply)
                        s.prefix = text
                        s.live = text
                        s.output = nil
                    } else {            // continuing after the engine cut an over-long reasoning line
                        s.live += text
                    }
                }
            } else {
                textBuffer.append((n, text))
                scheduleFlush()
            }
        case "inspect_result":
            flushText()
            let n = int(m["step"]) ?? 0
            updateStep(n) { s in
                s.output = m["output"] as? String ?? s.live
                s.note = m["note"] as? String ?? ""
                s.reasoningCut = m["reasoning_cut"] as? Bool ?? false
                s.actions = (m["actions"] as? [[String: Any]] ?? []).map { a in
                    let act = a["action"] as? [String: Any] ?? [:]
                    return Action(tool: act["tool"] as? String ?? "?", elementId: int(act["element_id"]),
                                  text: act["text"] as? String, status: a["status"] as? String ?? "",
                                  detail: a["detail"] as? String ?? "")
                }
                s.doubts = (m["doubts"] as? [[String: Any]] ?? []).map { d in
                    Doubt(at: int(d["at"]) ?? 0, text: d["text"] as? String ?? "", p: double(d["p"]) ?? 0,
                          alts: (d["alts"] as? [[String: Any]] ?? []).map {
                              Doubt.Alt(text: $0["text"] as? String ?? "", p: double($0["p"]) ?? 0)
                          })
                }
                if let t = m["timing"] as? [String: Any] {
                    s.timing = Timing(snapshotMs: int(t["snapshot_ms"]) ?? 0, pageWaitMs: int(t["page_wait_ms"]) ?? 0,
                                      prepMs: int(t["prep_ms"]) ?? 0, ttftMs: int(t["ttft_ms"]) ?? 0,
                                      genMs: int(t["gen_ms"]) ?? 0, genTokens: int(t["gen_tokens"]) ?? 0,
                                      promptTokens: int(t["prompt_tokens"]) ?? 0,
                                      cachedTokens: int(t["cached_tokens"]) ?? 0)
                }
            }
        case "inspect_settle":
            let n = int(m["step"]) ?? 0
            updateStep(n) { $0.settleMs = int(m["settle_ms"]) }
        case "agent_done":
            flushText()
            guard commands.last?.status == nil else { return }
            updateLast { c in
                c.status = m["status"] as? String ?? "done"
                c.speech = m["speech"] as? String ?? ""
            }
        default:
            break
        }
    }

    private func scheduleFlush() {
        guard !flushScheduled else { return }
        flushScheduled = true
        // Coalesce streamed pieces: one view update per ~1/20 s instead of one per token.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in self?.flushText() }
    }

    private func flushText() {
        flushScheduled = false
        guard !textBuffer.isEmpty else { return }
        let pieces = textBuffer
        textBuffer = []
        updateLast { c in
            for (n, t) in pieces {
                if let i = c.steps.lastIndex(where: { $0.number == n }) { c.steps[i].live += t }
            }
        }
    }

    private func updateLast(_ f: (inout Command) -> Void) {
        guard !commands.isEmpty else { return }
        f(&commands[commands.count - 1])
    }

    private func updateStep(_ n: Int, _ f: (inout Step) -> Void) {
        updateLast { c in
            if let i = c.steps.lastIndex(where: { $0.number == n }) { f(&c.steps[i]) }
        }
    }

    private func int(_ v: Any?) -> Int? {
        if let n = v as? NSNumber { return n.intValue }
        if let s = v as? String { return Int(s) }
        return nil
    }

    private func double(_ v: Any?) -> Double? { (v as? NSNumber)?.doubleValue }

    // MARK: Plain-text dump (for pasting to a developer)

    public static func dump(_ c: Command, _ s: Step) -> String {
        var o: [String] = []
        o.append("Voxdom inspector · step \(s.number) of \(c.steps.count) · command status: \(c.status ?? "running")")
        o.append("Request: \(c.request)")
        if !c.heard.isEmpty && c.heard != c.request { o.append("Heard: \(c.heard)") }
        if !c.speech.isEmpty { o.append("Said: \(c.speech)") }
        o.append("App: \(s.app)" + (s.url.isEmpty ? "" : "  URL: \(s.url)"))
        o.append("Mode: " + (s.isChanges ? "earlier screen + \(s.changeCount ?? 0) changes" : "whole screen")
                 + " · \(s.elements) elements" + (s.pageWaitMs > 0 ? " · page wait \(s.pageWaitMs) ms" : ""))
        o.append("")
        o.append("===== What the model saw (after the system instructions) =====")
        o.append(s.prompt)
        o.append("")
        o.append("===== Model output =====")
        o.append(s.shownOutput + (s.finished ? "" : " [still streaming]"))
        if s.reasoningCut { o.append("(the reasoning line ran too long and was cut)") }
        o.append("")
        o.append("===== Actions =====")
        if s.actions.isEmpty { o.append(s.finished ? "(none)" : "(not yet)") }
        for (i, a) in s.actions.enumerated() {
            o.append("\(i + 1). \(a.summary) -> \(a.status)" + (a.detail.isEmpty ? "" : ": \(a.detail)"))
        }
        if !s.note.isEmpty { o.append("Note: \(s.note)") }
        o.append("")
        o.append("===== Unsure about (chosen token < 80%) =====")
        if s.doubts.isEmpty { o.append("(nothing)") }
        let shown = s.shownOutput
        for d in s.doubts {
            let ctx = DoubtText.context(shown, at: d.at + s.prefix.unicodeScalars.count)
            let alts = d.alts.map { "\(DoubtText.visible($0.text)) \(DoubtText.pct($0.p))" }.joined(separator: " · ")
            o.append("…\(ctx)|\(DoubtText.visible(d.text))  -> \(DoubtText.visible(d.text)) \(DoubtText.pct(d.p))"
                     + (alts.isEmpty ? "" : " · " + alts))
        }
        o.append("")
        o.append("===== Timing =====")
        if let t = s.timing {
            o.append("read screen \(t.snapshotMs) ms · page wait \(t.pageWaitMs) ms · prep \(t.prepMs) ms · "
                     + "first token \(t.ttftMs) ms · model total \(t.genMs) ms · settle \(s.settleMs.map { "\($0) ms" } ?? "-")")
            o.append("tokens: \(t.promptTokens) prompt (\(t.newTokens) new, \(t.cachedTokens) cached) · \(t.genTokens) generated")
        } else {
            o.append("(not finished)")
        }
        return o.joined(separator: "\n")
    }
}

// MARK: - Window

/// A floating panel that never activates Voxdom (Voxdom acts on the frontmost app).
public final class InspectorWindow: NSObject, NSWindowDelegate {
    public let model = InspectorModel()
    private var panel: NSPanel?
    /// Called with true when the window opens and false when it closes.
    public var onVisibilityChange: ((Bool) -> Void)?

    public override init() { super.init() }

    public var isOpen: Bool { panel?.isVisible == true }

    public func toggle() { isOpen ? close() : show() }

    public func show() {
        let p = panel ?? makePanel()
        panel = p
        p.orderFrontRegardless()
        onVisibilityChange?(true)
    }

    public func close() {
        panel?.close()  // windowWillClose reports it
    }

    public func windowWillClose(_ notification: Notification) {
        model.stoppedWatching()
        onVisibilityChange?(false)
    }

    private func makePanel() -> NSPanel {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 1000, height: 680),
                        styleMask: [.titled, .closable, .resizable, .utilityWindow, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        p.title = "Voxdom Inspector"
        p.isReleasedWhenClosed = false
        p.becomesKeyOnlyIfNeeded = true
        p.isFloatingPanel = true
        p.level = .floating
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.appearance = NSAppearance(named: .darkAqua)
        p.minSize = NSSize(width: 760, height: 420)
        p.delegate = self
        p.contentView = NSHostingView(rootView: InspectorView(model: model))
        if !p.setFrameUsingName("VoxdomInspector") { p.center() }
        p.setFrameAutosaveName("VoxdomInspector")
        return p
    }
}

// MARK: - Look

enum IC {
    static let bg = Color(white: 0.105)
    static let bar = Color(white: 0.14)
    static let pane = Color(white: 0.085)
    static let card = Color(white: 0.155)
    static let line = Color.white.opacity(0.09)
    static let text = Color.white.opacity(0.92)
    static let dim = Color.white.opacity(0.58)
    static let faint = Color.white.opacity(0.38)
    static let green = Color(red: 0.36, green: 0.82, blue: 0.52)
    static let red = Color(red: 1.0, green: 0.43, blue: 0.43)
    static let orange = Color(red: 1.0, green: 0.66, blue: 0.27)
    static let blue = Color(red: 0.42, green: 0.66, blue: 1.0)
    static let yellow = Color(red: 0.98, green: 0.82, blue: 0.32)
    static let gray = Color.white.opacity(0.45)

    static func color(_ s: InspectorModel.Step.State) -> Color {
        switch s {
        case .running: return blue
        case .ok: return green
        case .error: return red
        case .refused: return orange
        case .terminal: return gray
        case .cancelled: return gray
        }
    }

    static func status(_ s: String) -> Color {
        switch s {
        case "ok", "done", "answer": return green
        case "ask_user": return blue
        case "repeat", "blocked", "stuck", "max_steps": return orange
        case "skipped", "cancelled", "unwatched": return gray
        default: return red
        }
    }

    /// Confidence colors for doubt tokens: the less sure, the hotter.
    static func confidence(_ p: Double) -> Color {
        p < 0.4 ? red : (p < 0.6 ? orange : yellow)
    }

    static func ms(_ v: Int) -> String {
        v >= 1000 ? String(format: "%.2f s", Double(v) / 1000) : "\(v) ms"
    }

    static func num(_ v: Int) -> String {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        return f.string(from: NSNumber(value: v)) ?? "\(v)"
    }
}

enum DoubtText {
    static func pct(_ p: Double) -> String { "\(Int((p * 100).rounded()))%" }

    /// Makes whitespace in a token visible.
    static func visible(_ t: String) -> String {
        if t.isEmpty { return "∅" }
        return t.replacingOccurrences(of: "\n", with: "⏎").replacingOccurrences(of: " ", with: "␣")
    }

    /// ~25 characters of output before scalar offset `at`, on one line.
    static func context(_ s: String, at: Int, length: Int = 25) -> String {
        let u = Array(s.unicodeScalars)
        let end = max(0, min(at, u.count))
        let start = max(0, end - length)
        var v = String.UnicodeScalarView()
        v.append(contentsOf: u[start..<end])
        return String(v).replacingOccurrences(of: "\n", with: " ⏎ ")
    }
}

// MARK: - Prompt styling

enum PromptLine {
    enum Kind { case normal, header, page, acted, was, now, new, gone, more, history }

    struct Line { var text: String; var kind: Kind; var acted: Bool }

    static func classify(_ prompt: String, acted: Set<Int>) -> [Line] {
        var out: [Line] = []
        var section = ""
        let tags = acted.map { "[\($0)]" }
        for sub in prompt.split(separator: "\n", omittingEmptySubsequences: false) {
            let line = String(sub)
            var kind = Kind.normal
            if line.hasPrefix("Earlier in this conversation") { section = "memory"; kind = .header }
            else if line == "Screen:" { section = "screen"; kind = .header }
            else if line.hasPrefix("Steps so far") { section = "steps"; kind = .header }
            else if line.hasPrefix("Screen now:") { section = "changes"; kind = .header }
            else if line.hasPrefix("Request:") { section = "request"; kind = .header }
            else if line.hasPrefix("Selected text:") { kind = .header }
            else if section == "changes" && line.hasPrefix("- was:") { kind = .was }
            else if section == "changes" && line.hasPrefix("  now:") { kind = .now }
            else if section == "changes" && line.hasPrefix("- new") { kind = .new }
            else if section == "changes" && line.hasPrefix("- gone") { kind = .gone }
            else if section == "screen" && (line.hasPrefix("Page: ") || line.hasPrefix("App: ")) { kind = .page }
            else if line.hasPrefix("---") && line.hasSuffix("---") { kind = .more }
            else if section == "steps" || section == "memory" { kind = .history }
            // Lines with an element this step acted on (screen and changes only, not the history).
            let hit = kind != .header && (section == "screen" || section == "changes")
                && tags.contains(where: { line.contains($0) })
            out.append(Line(text: line, kind: hit && kind == .normal ? .acted : kind, acted: hit))
        }
        return out
    }

    static let font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
    static let bold = NSFont.monospacedSystemFont(ofSize: 11, weight: .bold)

    static func nsColor(_ k: Kind) -> NSColor {
        switch k {
        case .normal: return NSColor(white: 0.86, alpha: 1)
        case .header: return NSColor(white: 1, alpha: 1)
        case .page: return NSColor(calibratedRed: 0.55, green: 0.8, blue: 0.95, alpha: 1)
        case .acted: return NSColor(white: 1, alpha: 1)
        case .was: return NSColor(calibratedRed: 0.95, green: 0.62, blue: 0.45, alpha: 1)
        case .now: return NSColor(calibratedRed: 0.5, green: 0.88, blue: 0.6, alpha: 1)
        case .new: return NSColor(calibratedRed: 0.45, green: 0.85, blue: 0.55, alpha: 1)
        case .gone: return NSColor(calibratedRed: 1.0, green: 0.48, blue: 0.48, alpha: 1)
        case .more: return NSColor(white: 0.5, alpha: 1)
        case .history: return NSColor(calibratedRed: 0.78, green: 0.75, blue: 0.95, alpha: 1)
        }
    }

    static let actedBg = NSColor(calibratedRed: 0.62, green: 0.5, blue: 0.08, alpha: 0.55)
    static let matchBg = NSColor(calibratedRed: 0.1, green: 0.5, blue: 0.95, alpha: 0.6)

    static func attributed(_ prompt: String, acted: Set<Int>, search: String) -> NSAttributedString {
        let lines = classify(prompt, acted: acted)
        let out = NSMutableAttributedString()
        let para = NSMutableParagraphStyle()
        para.lineSpacing = 2
        for (i, l) in lines.enumerated() {
            var a: [NSAttributedString.Key: Any] = [.font: l.kind == .header ? bold : font,
                                                    .foregroundColor: nsColor(l.kind), .paragraphStyle: para]
            if l.acted { a[.backgroundColor] = actedBg }
            out.append(NSAttributedString(string: l.text + (i < lines.count - 1 ? "\n" : ""), attributes: a))
        }
        let q = search.trimmingCharacters(in: .whitespaces)
        if !q.isEmpty {
            let s = out.string as NSString
            var r = NSRange(location: 0, length: s.length)
            while true {
                let f = s.range(of: q, options: [.caseInsensitive], range: r)
                if f.location == NSNotFound { break }
                out.addAttributes([.backgroundColor: matchBg, .foregroundColor: NSColor.white], range: f)
                r = NSRange(location: NSMaxRange(f), length: s.length - NSMaxRange(f))
            }
        }
        return out
    }
}

/// The prompt in an NSTextView: fast for 20k+ characters, selectable, searchable.
struct PromptTextView: NSViewRepresentable {
    struct Jump: Equatable { var needle = ""; var seq = 0 }
    let prompt: String
    let acted: Set<Int>
    let search: String
    /// Changes when another step is shown (scrolls back to the top).
    let identity: String
    let jump: Jump

    final class Coordinator {
        var key = ""
        var identity = ""
        var jumpSeq = 0
        var lastFound = NSRange(location: NSNotFound, length: 0)
        weak var textView: NSTextView?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSScrollView {
        let sv = NSTextView.scrollableTextView()
        sv.drawsBackground = true
        sv.backgroundColor = NSColor(white: 0.085, alpha: 1)
        sv.hasVerticalScroller = true
        sv.scrollerStyle = .overlay
        let tv = sv.documentView as! NSTextView
        tv.isEditable = false
        tv.isSelectable = true
        tv.isRichText = true
        tv.drawsBackground = true
        tv.backgroundColor = NSColor(white: 0.085, alpha: 1)
        tv.textContainerInset = NSSize(width: 12, height: 12)
        tv.isAutomaticLinkDetectionEnabled = false
        tv.usesFindBar = true
        tv.isIncrementalSearchingEnabled = true
        tv.selectedTextAttributes = [.backgroundColor: NSColor(calibratedRed: 0.25, green: 0.4, blue: 0.7, alpha: 0.9)]
        context.coordinator.textView = tv
        return sv
    }

    func updateNSView(_ sv: NSScrollView, context: Context) {
        let c = context.coordinator
        guard let tv = c.textView else { return }
        let key = "\(identity)|\(prompt.count)|\(acted.sorted())|\(search)"
        if key != c.key {
            c.key = key
            tv.textStorage?.setAttributedString(PromptLine.attributed(prompt, acted: acted, search: search))
            if c.identity != identity {
                c.identity = identity
                c.lastFound = NSRange(location: NSNotFound, length: 0)
                tv.scrollToBeginningOfDocument(nil)
            }
        }
        if jump.seq != c.jumpSeq {
            c.jumpSeq = jump.seq
            guard !jump.needle.isEmpty else { return }
            let s = tv.string as NSString
            let from = c.lastFound.location == NSNotFound ? 0 : NSMaxRange(c.lastFound)
            var f = s.range(of: jump.needle, options: .caseInsensitive,
                            range: NSRange(location: from, length: s.length - from))
            if f.location == NSNotFound {
                f = s.range(of: jump.needle, options: .caseInsensitive)
            }
            guard f.location != NSNotFound else { return }
            c.lastFound = f
            tv.scrollRangeToVisible(f)
            tv.showFindIndicator(for: f)
        }
    }
}

/// The same styling as SwiftUI Text, for the offscreen preview (ImageRenderer can't draw NSViews).
func promptAttributedSwiftUI(_ prompt: String, acted: Set<Int>) -> AttributedString {
    let lines = PromptLine.classify(prompt, acted: acted)
    var out = AttributedString()
    for (i, l) in lines.enumerated() {
        var a = AttributedString(l.text + (i < lines.count - 1 ? "\n" : ""))
        a.font = .system(size: 11, weight: l.kind == .header ? .bold : .regular, design: .monospaced)
        a.foregroundColor = Color(nsColor: PromptLine.nsColor(l.kind))
        if l.acted {
            a.backgroundColor = Color(nsColor: PromptLine.actedBg)
        }
        out += a
    }
    return out
}

// MARK: - Views

public struct InspectorView: View {
    @ObservedObject var model: InspectorModel
    var preview = false
    @State private var search = ""
    @State private var jump = PromptTextView.Jump()
    @State private var pickerOpen = false
    @State private var copied = false

    public init(model: InspectorModel) { self.model = model }
    init(model: InspectorModel, preview: Bool) { self.model = model; self.preview = preview }

    public var body: some View {
        VStack(spacing: 0) {
            topBar
            Rectangle().fill(IC.line).frame(height: 1)
            if let cur = model.current, let step = cur.step {
                split(left: seesPane(cur.command, step), right: decisionPane(cur.command, step))
            } else {
                empty
            }
        }
        .background(IC.bg)
        .environment(\.colorScheme, .dark)
    }

    // MARK: Top bar

    private var topBar: some View {
        HStack(spacing: 12) {
            if let cur = model.current {
                commandButton(cur.command)
                Rectangle().fill(IC.line).frame(width: 1, height: 22)
                stepChips(cur.command, selected: cur.step?.number)
            } else {
                Text("Voxdom Inspector").font(.system(size: 13, weight: .semibold)).foregroundStyle(IC.text)
            }
            Spacer(minLength: 8)
            if !model.follow && !model.commands.isEmpty {
                barButton("Back to live", icon: "dot.radiowaves.left.and.right", tint: IC.blue) { model.follow = true }
            }
            if let cur = model.current, let step = cur.step {
                barButton(copied ? "Copied" : "Copy step", icon: copied ? "checkmark" : "doc.on.doc", tint: IC.text) {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(InspectorModel.dump(cur.command, step), forType: .string)
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { copied = false }
                }
                .help("Copy this step as plain text (prompt, output, actions, doubts, timing)")
            }
            if !model.commands.isEmpty {
                Button { model.clear() } label: {
                    Image(systemName: "trash").font(.system(size: 12)).foregroundStyle(IC.dim)
                        .frame(width: 26, height: 26).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Forget all commands shown here")
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 48)
        .background(IC.bar)
    }

    private func barButton(_ title: String, icon: String, tint: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 11, weight: .semibold))
                Text(title).font(.system(size: 12, weight: .medium))
            }
            .foregroundStyle(tint)
            .padding(.horizontal, 10).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color.white.opacity(0.08)))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.white.opacity(0.1)))
        }
        .buttonStyle(.plain)
    }

    private func statusChip(_ status: String?) -> some View {
        let s = status ?? "running"
        let label = ["ask_user": "asked", "max_steps": "too many steps", "answer": "answered",
                     "unwatched": "inspector was closed"][s] ?? s
        let c = status == nil ? IC.blue : IC.status(s)
        return Text(label)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(c)
            .padding(.horizontal, 7).padding(.vertical, 2.5)
            .background(Capsule().fill(c.opacity(0.16)))
            .fixedSize()
    }

    private func commandButton(_ c: InspectorModel.Command) -> some View {
        Button { pickerOpen.toggle() } label: {
            HStack(spacing: 8) {
                Text("“\(c.request)”")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(IC.text)
                    .lineLimit(1).truncationMode(.tail)
                    .frame(maxWidth: 300, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                statusChip(c.status)
                Image(systemName: "chevron.down").font(.system(size: 9, weight: .bold)).foregroundStyle(IC.dim)
            }
            .padding(.horizontal, 9).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color.white.opacity(0.06)))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(c.speech.isEmpty ? c.request : "\(c.request)\nSaid: \(c.speech)")
        .popover(isPresented: $pickerOpen, arrowEdge: .bottom) { commandList }
    }

    private var commandList: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("Recent commands (kept in memory only, last \(InspectorModel.maxCommands))")
                .font(.system(size: 10.5)).foregroundStyle(IC.faint).padding(.bottom, 4)
            ForEach(model.commands.reversed()) { c in
                Button {
                    model.select(command: c.id, step: nil)
                    pickerOpen = false
                } label: {
                    HStack(spacing: 8) {
                        Text(c.request).font(.system(size: 12.5)).foregroundStyle(IC.text).lineLimit(1)
                        Spacer(minLength: 10)
                        Text("\(c.steps.count) step\(c.steps.count == 1 ? "" : "s")")
                            .font(.system(size: 11)).foregroundStyle(IC.faint)
                        statusChip(c.status)
                        Text(c.started, style: .time).font(.system(size: 11)).foregroundStyle(IC.faint)
                    }
                    .padding(.horizontal, 8).padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 6)
                        .fill(c.id == model.current?.command.id ? Color.white.opacity(0.08) : .clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(10)
        .frame(width: 460)
    }

    private func stepChips(_ c: InspectorModel.Command, selected: Int?) -> some View {
        let chips = HStack(spacing: 5) {
            Text("Steps").font(.system(size: 11, weight: .medium)).foregroundStyle(IC.faint).padding(.trailing, 2)
            ForEach(c.steps) { s in
                let col = IC.color(s.state)
                let on = s.number == selected
                Button { model.select(command: c.id, step: s.number) } label: {
                    Text("\(s.number)")
                        .font(.system(size: 11.5, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(on ? Color.black.opacity(0.85) : col)
                        .frame(minWidth: 24, minHeight: 22)
                        .background(RoundedRectangle(cornerRadius: 6).fill(on ? col : col.opacity(0.15)))
                        .overlay(RoundedRectangle(cornerRadius: 6)
                            .stroke(s.state == .running ? col : .clear, style: StrokeStyle(lineWidth: 1, dash: [2, 2])))
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(chipHelp(s))
            }
        }
        return Group {
            if preview { chips } else { ScrollView(.horizontal, showsIndicators: false) { chips } }
        }
    }

    private func chipHelp(_ s: InspectorModel.Step) -> String {
        guard let a = s.actions.first else { return "Step \(s.number): model is writing…" }
        return "Step \(s.number): \(a.summary) → \(a.status)" + (a.detail.isEmpty ? "" : "\n\(a.detail)")
    }

    // MARK: Layout

    @ViewBuilder
    private func split<L: View, R: View>(left: L, right: R) -> some View {
        if preview {
            HStack(spacing: 0) {
                left.frame(width: 500)
                Rectangle().fill(IC.line).frame(width: 1)
                right.frame(width: 499)
            }
        } else {
            HSplitView {
                left.frame(minWidth: 340, idealWidth: 520, maxWidth: .infinity)
                right.frame(minWidth: 340, idealWidth: 480, maxWidth: .infinity)
            }
        }
    }

    private var empty: some View {
        VStack(spacing: 10) {
            Image(systemName: "eye").font(.system(size: 28, weight: .light)).foregroundStyle(IC.faint)
            Text("Waiting for a command").font(.system(size: 15, weight: .semibold)).foregroundStyle(IC.text)
            Text("Hold Right Option and speak (or Type a Command…). Each step shows here live:\nwhat the model read, what it wrote, where it was unsure, and what happened.")
                .font(.system(size: 12)).foregroundStyle(IC.dim).multilineTextAlignment(.center)
            Text("Nothing is saved: only the last \(InspectorModel.maxCommands) commands are kept, in memory.")
                .font(.system(size: 11)).foregroundStyle(IC.faint)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func sectionTitle(_ t: String, trailing: String? = nil) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(t.uppercased()).font(.system(size: 10.5, weight: .bold)).kerning(0.6).foregroundStyle(IC.dim)
            if let trailing { Text(trailing).font(.system(size: 11)).foregroundStyle(IC.faint) }
        }
    }

    // MARK: Left: what the model sees

    private func seesPane(_ c: InspectorModel.Command, _ s: InspectorModel.Step) -> some View {
        let acted = Set(s.actedIds)
        return VStack(spacing: 0) {
            HStack(spacing: 8) {
                sectionTitle("What the model sees", trailing: "\(IC.num(s.prompt.count)) chars")
                Spacer(minLength: 6)
                ForEach(s.actedIds.prefix(4), id: \.self) { id in
                    Button { jumpTo("[\(id)]") } label: {
                        Text("[\(id)]").font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(IC.yellow)
                            .padding(.horizontal, 6).padding(.vertical, 2)
                            .background(RoundedRectangle(cornerRadius: 4).fill(IC.yellow.opacity(0.14)))
                    }
                    .buttonStyle(.plain)
                    .help("Jump to element \(id)")
                }
                searchField
            }
            .padding(.horizontal, 12).frame(height: 38)
            .background(IC.bg)
            Rectangle().fill(IC.line).frame(height: 1)
            if preview {
                Text(promptAttributedSwiftUI(s.prompt, acted: acted))
                    .lineSpacing(2)
                    .padding(12)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    .clipped()
                    .background(IC.pane)
            } else {
                PromptTextView(prompt: s.prompt, acted: acted, search: search,
                               identity: "\(c.id)-\(s.number)", jump: jump)
            }
        }
    }

    private func jumpTo(_ needle: String) {
        jump = PromptTextView.Jump(needle: needle, seq: jump.seq + 1)
    }

    private var searchField: some View {
        HStack(spacing: 4) {
            Image(systemName: "magnifyingglass").font(.system(size: 10.5)).foregroundStyle(IC.faint)
            if preview {
                Text("Find").font(.system(size: 11.5)).foregroundStyle(IC.faint)
                    .frame(width: 110, alignment: .leading)
            } else {
                TextField("Find", text: $search)
                    .textFieldStyle(.plain)
                    .font(.system(size: 11.5))
                    .frame(width: 110)
                    .onSubmit { jumpTo(search) }
            }
        }
        .padding(.horizontal, 7).padding(.vertical, 4)
        .background(RoundedRectangle(cornerRadius: 6).fill(Color.white.opacity(0.07)))
        .help("Highlight text in the prompt; Return jumps to the next match")
    }

    // MARK: Right: the decision

    @ViewBuilder
    private func decisionPane(_ c: InspectorModel.Command, _ s: InspectorModel.Step) -> some View {
        let body = VStack(alignment: .leading, spacing: 18) {
            screenInfo(s)
            outputCard(s)
            if !s.doubts.isEmpty { doubtsList(s) }
            actionsList(c, s)
            if let t = s.timing { timingRow(t, settle: s.settleMs) }
            if let st = c.status, s.number == c.steps.last?.number { outcome(st, c.speech) }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        if preview {
            body.frame(maxHeight: .infinity, alignment: .top).clipped().background(IC.bg)
        } else {
            ScrollView { body }.background(IC.bg)
        }
    }

    private func badge(_ text: String, _ c: Color, icon: String? = nil) -> some View {
        HStack(spacing: 4) {
            if let icon { Image(systemName: icon).font(.system(size: 10, weight: .semibold)) }
            Text(text).font(.system(size: 11, weight: .semibold))
        }
        .foregroundStyle(c)
        .padding(.horizontal, 8).padding(.vertical, 3)
        .background(Capsule().fill(c.opacity(0.15)))
        .fixedSize()
    }

    private func screenInfo(_ s: InspectorModel.Step) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                if let n = s.changeCount {
                    badge(n == 0 ? "Earlier screen, no changes" : "Earlier screen + \(n) change\(n == 1 ? "" : "s")",
                          IC.blue, icon: "clock.arrow.circlepath")
                } else {
                    badge("Whole screen", IC.green, icon: "rectangle.on.rectangle")
                }
                Text("\(IC.num(s.elements)) elements").font(.system(size: 11.5)).foregroundStyle(IC.dim)
                if s.pageWaitMs > 0 {
                    Text("· waited \(IC.ms(s.pageWaitMs)) for the page").font(.system(size: 11.5)).foregroundStyle(IC.orange)
                }
            }
            HStack(spacing: 6) {
                Text(s.app.isEmpty ? "?" : s.app).font(.system(size: 11.5, weight: .medium)).foregroundStyle(IC.text)
                if !s.url.isEmpty {
                    Text(s.url).font(.system(size: 11.5)).foregroundStyle(IC.faint).lineLimit(1).truncationMode(.middle)
                }
            }
        }
    }

    private func outputText(_ s: InspectorModel.Step) -> AttributedString {
        let shown = s.shownOutput
        let mono = Font.system(size: 12, design: .monospaced)
        guard s.finished, !s.doubts.isEmpty else {
            var a = AttributedString(shown.isEmpty ? " " : shown)
            a.font = mono
            a.foregroundColor = IC.text
            if !s.prefix.isEmpty, let r = a.range(of: s.prefix), r.lowerBound == a.startIndex {
                a[r].foregroundColor = IC.dim
            }
            return a
        }
        let u = Array(shown.unicodeScalars)
        let base = s.prefix.unicodeScalars.count
        var out = AttributedString()
        var cursor = 0
        func piece(_ from: Int, _ to: Int) -> String {
            var v = String.UnicodeScalarView()
            v.append(contentsOf: u[from..<to])
            return String(v)
        }
        func plain(_ from: Int, _ to: Int) {
            guard to > from else { return }
            var a = AttributedString(piece(from, to))
            a.font = mono
            a.foregroundColor = from < base ? IC.dim : IC.text
            if from < base && to > base {   // prefix and normal text in one run: split
                var p = AttributedString(piece(from, base)); p.font = mono; p.foregroundColor = IC.dim
                var q = AttributedString(piece(base, to)); q.font = mono; q.foregroundColor = IC.text
                out += p; out += q
                return
            }
            out += a
        }
        for d in s.doubts.sorted(by: { $0.at < $1.at }) {
            let start = max(cursor, min(u.count, base + d.at))
            let end = min(u.count, start + max(1, d.text.unicodeScalars.count))
            guard end > start else { continue }
            plain(cursor, start)
            var a = AttributedString(piece(start, end))
            let col = IC.confidence(d.p)
            a.font = .system(size: 12, weight: .bold, design: .monospaced)
            a.foregroundColor = col
            a.backgroundColor = col.opacity(0.16)
            a.underlineStyle = Text.LineStyle(pattern: .solid, color: col)
            out += a
            cursor = end
        }
        plain(cursor, u.count)
        return out
    }

    private func outputCard(_ s: InspectorModel.Step) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                sectionTitle("Model output")
                if !s.finished {
                    HStack(spacing: 4) {
                        Circle().fill(IC.blue).frame(width: 6, height: 6)
                        Text("writing…").font(.system(size: 11)).foregroundStyle(IC.blue)
                    }
                } else if !s.doubts.isEmpty {
                    HStack(spacing: 8) {
                        legendDot(IC.yellow, "60–80%"); legendDot(IC.orange, "40–60%"); legendDot(IC.red, "<40%")
                    }
                }
                Spacer()
                if s.reasoningCut { badge("reasoning cut (too long)", IC.orange, icon: "scissors") }
            }
            Text(outputText(s))
                .lineSpacing(3)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(RoundedRectangle(cornerRadius: 8).fill(IC.pane))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(IC.line))
        }
    }

    private func legendDot(_ c: Color, _ t: String) -> some View {
        HStack(spacing: 3) {
            RoundedRectangle(cornerRadius: 2).fill(c).frame(width: 8, height: 3)
            Text(t).font(.system(size: 10)).foregroundStyle(IC.faint)
        }
    }

    private func doubtsList(_ s: InspectorModel.Step) -> some View {
        let shown = s.shownOutput
        let base = s.prefix.unicodeScalars.count
        let mono = { (w: Font.Weight) in Font.system(size: 11.5, weight: w, design: .monospaced) }
        return VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Unsure about", trailing: "\(s.doubts.count) token\(s.doubts.count == 1 ? "" : "s") under 80%")
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(s.doubts.enumerated()), id: \.offset) { i, d in
                    let col = IC.confidence(d.p)
                    HStack(alignment: .firstTextBaseline, spacing: 0) {
                        Text("…" + DoubtText.context(shown, at: base + d.at))
                            .font(mono(.regular)).foregroundStyle(IC.faint)
                            .lineLimit(1).truncationMode(.head)
                            .frame(width: 150, alignment: .trailing)
                        Text(DoubtText.visible(d.text))
                            .font(mono(.bold)).foregroundStyle(col)
                            .padding(.horizontal, 2)
                            .background(col.opacity(0.16))
                            .fixedSize()
                            .layoutPriority(2)
                        doubtAlts(d)
                        .fixedSize(horizontal: false, vertical: true)
                        .layoutPriority(1)
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 10).padding(.vertical, 6)
                    .background(i % 2 == 0 ? Color.white.opacity(0.025) : .clear)
                }
            }
            .background(RoundedRectangle(cornerRadius: 8).fill(IC.card.opacity(0.6)))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(IC.line))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
    }

    private func doubtAlts(_ d: InspectorModel.Doubt) -> Text {
        let col = IC.confidence(d.p)
        let mono = { (w: Font.Weight) -> Font in Font.system(size: 11.5, weight: w, design: .monospaced) }
        var t: Text = Text("  →  ").font(.system(size: 11)).foregroundColor(IC.faint)
        t = t + Text(DoubtText.pct(d.p)).font(mono(.semibold)).foregroundColor(col)
        for a in d.alts {
            let alt: Text = Text(DoubtText.visible(a.text)).font(mono(.semibold)).foregroundColor(IC.text)
            let pct: Text = Text(" " + DoubtText.pct(a.p)).font(mono(.regular)).foregroundColor(IC.dim)
            t = t + Text("  ·  ").font(.system(size: 11)).foregroundColor(IC.faint) + alt + pct
        }
        return t
    }

    private func actionIcon(_ status: String) -> (String, Color) {
        switch status {
        case "ok": return ("checkmark.circle.fill", IC.green)
        case "repeat", "blocked": return ("hand.raised.fill", IC.orange)
        case "cancelled": return ("stop.circle.fill", IC.gray)
        case "skipped": return ("flag.checkered", IC.gray)
        default: return ("xmark.octagon.fill", IC.red)
        }
    }

    private func statusWord(_ a: InspectorModel.Action) -> String {
        switch a.status {
        case "repeat": return "refused by a guard"
        case "blocked": return "blocked"
        case "skipped": return a.tool == "done" ? "finished" : "no screen action"
        default: return a.status
        }
    }

    private func actionsList(_ c: InspectorModel.Command, _ s: InspectorModel.Step) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionTitle("What happened", trailing: s.actions.count > 1 ? "\(s.actions.count) actions on one screen" : nil)
            if s.actions.isEmpty {
                Text(s.finished ? "No action." : "Waiting for the action…")
                    .font(.system(size: 12)).foregroundStyle(IC.faint)
            }
            ForEach(Array(s.actions.enumerated()), id: \.offset) { i, a in
                let (icon, col) = actionIcon(a.status)
                let refused = a.status == "repeat" || a.status == "blocked"
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: icon).font(.system(size: 14)).foregroundStyle(col).frame(width: 18)
                        .padding(.top, 1)
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(a.summary).font(.system(size: 12.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(IC.text).lineLimit(2)
                            Text(statusWord(a)).font(.system(size: 11, weight: .semibold)).foregroundStyle(col)
                            if i > 0 { Text("extra").font(.system(size: 10)).foregroundStyle(IC.faint) }
                        }
                        if let id = a.elementId, let line = s.elementLine(id) {
                            Text(line).font(.system(size: 11, design: .monospaced)).foregroundStyle(IC.dim)
                                .lineLimit(2).truncationMode(.tail)
                        }
                        if !a.detail.isEmpty {
                            Text(a.detail)
                                .font(.system(size: 12))
                                .foregroundStyle(refused ? IC.orange : (a.status == "ok" ? IC.dim : IC.red))
                                .fixedSize(horizontal: false, vertical: true)
                                .textSelection(.enabled)
                        }
                    }
                    Spacer(minLength: 0)
                }
                .padding(10)
                .background(RoundedRectangle(cornerRadius: 8).fill(refused ? IC.orange.opacity(0.09) : IC.card))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(refused ? IC.orange.opacity(0.35) : IC.line))
            }
            if !s.note.isEmpty {
                Text("Note: \(s.note)").font(.system(size: 11.5)).foregroundStyle(IC.dim)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func timingRow(_ t: InspectorModel.Timing, settle: Int?) -> some View {
        func cell(_ label: String, _ value: String, _ hot: Bool = false) -> some View {
            VStack(alignment: .leading, spacing: 2) {
                Text(value).font(.system(size: 12, weight: .semibold)).monospacedDigit()
                    .foregroundStyle(hot ? IC.orange : IC.text)
                Text(label).font(.system(size: 10)).foregroundStyle(IC.faint)
            }
            .fixedSize()
        }
        return VStack(alignment: .leading, spacing: 8) {
            sectionTitle("Timing")
            FlowLayout(spacing: 18, lineSpacing: 10) {
                cell("read screen", IC.ms(t.snapshotMs), t.snapshotMs > 800)
                if t.pageWaitMs > 0 { cell("page wait", IC.ms(t.pageWaitMs), true) }
                cell("first token", IC.ms(t.ttftMs), t.ttftMs > 1500)
                cell("model total", IC.ms(t.genMs), t.genMs > 4000)
                cell("settle", settle.map { IC.ms($0) } ?? "–")
                cell("tokens new / cached", "\(IC.num(t.newTokens)) / \(IC.num(t.cachedTokens))")
                cell("written", "\(t.genTokens) tok")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12).padding(.vertical, 9)
            .background(RoundedRectangle(cornerRadius: 8).fill(IC.card))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(IC.line))
        }
    }

    private func outcome(_ status: String, _ speech: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("Command ended").font(.system(size: 11.5, weight: .medium)).foregroundStyle(IC.dim)
            statusChip(status)
            if !speech.isEmpty {
                Text("“\(speech)”").font(.system(size: 12)).foregroundStyle(IC.text)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// Lays children out left to right, wrapping onto new lines.
struct FlowLayout: Layout {
    var spacing: CGFloat = 8
    var lineSpacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(width: proposal.width ?? .infinity, subviews)
        let w = rows.map { $0.width }.max() ?? 0
        let h = rows.reduce(0) { $0 + $1.height } + lineSpacing * CGFloat(max(0, rows.count - 1))
        return CGSize(width: w, height: h)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in arrange(width: bounds.width, subviews) {
            var x = bounds.minX
            for i in row.items {
                let sz = subviews[i].sizeThatFits(.unspecified)
                subviews[i].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(sz))
                x += sz.width + spacing
            }
            y += row.height + lineSpacing
        }
    }

    private struct Row { var items: [Int] = []; var width: CGFloat = 0; var height: CGFloat = 0 }

    private func arrange(width: CGFloat, _ subviews: Subviews) -> [Row] {
        var rows: [Row] = [Row()]
        for (i, v) in subviews.enumerated() {
            let sz = v.sizeThatFits(.unspecified)
            if !rows[rows.count - 1].items.isEmpty && rows[rows.count - 1].width + spacing + sz.width > width {
                rows.append(Row())
            }
            var r = rows[rows.count - 1]
            r.width += (r.items.isEmpty ? 0 : spacing) + sz.width
            r.height = max(r.height, sz.height)
            r.items.append(i)
            rows[rows.count - 1] = r
        }
        return rows
    }
}

// MARK: - Preview

public enum InspectorPreview {
    /// Sample data: a Brave/YouTube command where step 2 (earlier screen + changes) was refused as a repeat
    /// and the model nearly chose a different element number.
    public static func sampleModel() -> InspectorModel {
        let m = InspectorModel()
        let screen = """
        Page: "lofi hip hop radio 📚 beats to relax/study to - YouTube" | youtube.com/watch?v=jfKfPfyJRdk
        banner:
          [7] combobox "Search" value="lofi beats"
          [8] button "Search"
        main:
          [13] button "Pause (k)"
          heading "lofi hip hop radio 📚 beats to relax/study to"
          [19] link "Lofi Girl"
          14.2M subscribers
          [21] button "Subscribe"
          [22] button "Join"
          [24] button "like this video along with 1.2M other people"
          [27] button "Dislike this video"
          [28] button "Share"
          [29] button "Save to playlist"
        complementary "Up next":
          [32] link "synthwave radio 🌌 beats to chill/game to" (in: Lofi Girl · 9.4K watching)
        --- 41 more items below (scroll down) ---
        """
        let memory = """
        Earlier in this conversation (oldest first):
        - "search youtube for lofi beats" -> searched YouTube for "lofi beats", opened the first live stream

        """
        func prompt(_ steps: String, changes: String?) -> String {
            memory + "\nScreen:\n" + screen + "\n\n" + steps
                + (changes.map { "\nScreen now: the Screen above with these changes; where they differ, this list is what is on screen now (element numbers above are still valid):\n" + $0 } ?? "")
                + "\nRequest: like this video and subscribe"
        }
        let changes2 = """
        - was: [24] button "like this video along with 1.2M other people"
          now: [24] button "like this video along with 1.2M other people" (pressed)
        - new after "[29] button "Save to playlist"": status "Added to Liked videos"
        - gone: [22] button "Join"
        """

        var c = InspectorModel.Command(request: "like this video and subscribe")
        c.heard = "like this video and subscribe"
        c.started = Date()

        var s1 = InspectorModel.Step(number: 1)
        s1.app = "Brave Browser"; s1.url = "youtube.com/watch?v=jfKfPfyJRdk"; s1.mode = "whole"
        s1.prompt = prompt("Steps so far: none", changes: nil); s1.elements = 34
        s1.output = "click 24\nsay: Liking it and subscribing."
        s1.actions = [.init(tool: "click", elementId: 24, text: nil, status: "ok", detail: "")]
        s1.timing = .init(snapshotMs: 212, pageWaitMs: 0, prepMs: 4, ttftMs: 640, genMs: 1180, genTokens: 12,
                          promptTokens: 5_980, cachedTokens: 4_410)
        s1.settleMs = 240

        var s2 = InspectorModel.Step(number: 2)
        s2.app = s1.app; s2.url = s1.url; s2.mode = "changes"; s2.elements = 35
        s2.prompt = prompt("Steps so far (already done, do not repeat them):\n1. click [24] \"like this video along with 1.2M other people\" -> ok",
                           changes: changes2)
        s2.prefix = "why:"
        let out2 = " Liked it in step 1; subscribe is left, its button is next.\nclick 24\nsay: Subscribing to Lofi Girl."
        s2.output = out2
        s2.live = "why:" + out2
        func at(_ needle: String, plus: Int = 0) -> Int {
            let r = out2.range(of: needle)!
            return out2.unicodeScalars.distance(from: out2.unicodeScalars.startIndex, to: r.lowerBound) + plus
        }
        s2.doubts = [
            .init(at: at(" subscribe"), text: " subscribe", p: 0.66, alts: [.init(text: " now", p: 0.18), .init(text: " the", p: 0.07)]),
            .init(at: at(" next"), text: " next", p: 0.41, alts: [.init(text: " [", p: 0.33), .init(text: " 2", p: 0.12)]),
            .init(at: at("click 24", plus: 6), text: "2", p: 0.71, alts: [.init(text: "3", p: 0.17), .init(text: "1", p: 0.06)]),
            .init(at: at("click 24", plus: 7), text: "4", p: 0.52, alts: [.init(text: "1", p: 0.31), .init(text: "7", p: 0.09)]),
        ]
        s2.actions = [.init(tool: "click", elementId: 24, text: nil, status: "repeat",
                            detail: "not repeated: step 1 already did exactly this and it succeeded (some actions show no change on screen). If that completes the request, use done; otherwise do the next part")]
        s2.timing = .init(snapshotMs: 46, pageWaitMs: 0, prepMs: 3, ttftMs: 182, genMs: 940, genTokens: 27,
                          promptTokens: 6_120, cachedTokens: 5_890)

        var s3 = InspectorModel.Step(number: 3)
        s3.app = s1.app; s3.url = s1.url; s3.mode = "changes"; s3.prompt = s2.prompt; s3.elements = 35
        s3.prefix = "why:"; s3.output = " Like is done; Subscribe [21] is left.\nclick 21\nsay: Subscribing."
        s3.actions = [.init(tool: "click", elementId: 21, text: nil, status: "ok", detail: "")]
        s3.timing = .init(snapshotMs: 51, pageWaitMs: 0, prepMs: 3, ttftMs: 175, genMs: 820, genTokens: 19,
                          promptTokens: 6_190, cachedTokens: 5_890)
        s3.settleMs = 310

        var s4 = InspectorModel.Step(number: 4)
        s4.app = s1.app; s4.url = s1.url; s4.mode = "changes"; s4.prompt = s2.prompt; s4.elements = 35
        s4.prefix = "why:"; s4.output = " Liked and subscribed.\ndone\nsay: Liked and subscribed."
        s4.actions = [.init(tool: "done", elementId: nil, text: nil, status: "skipped", detail: "")]
        s4.timing = .init(snapshotMs: 48, pageWaitMs: 0, prepMs: 2, ttftMs: 170, genMs: 610, genTokens: 12,
                          promptTokens: 6_240, cachedTokens: 5_890)

        c.steps = [s1, s2, s3, s4]
        c.status = "done"
        c.speech = "Liked and subscribed."
        var older = InspectorModel.Command(request: "search youtube for lofi beats")
        older.status = "done"
        m.commands = [older, c]
        m.select(command: c.id, step: 2)
        return m
    }

    /// A command still running: step 1, whole screen after waiting for the page, model mid-sentence.
    static func streamingModel() -> InspectorModel {
        let m = InspectorModel()
        let prompt = """
        Screen:
        Page: "Inbox (3) - Gmail" | mail.google.com/mail/u/0/#inbox
        [1] button "Main menu"
        [2] combobox "Search mail"
        [3] button "Compose"
        main:
          Row: [10] checkbox "Select" · [11] link "Priya Shah  Lunch Thursday? - Are you free at 1?" · [12] button "Archive"
          Row: [13] checkbox "Select" · [14] link "GitHub  [voxdom] CI passed on master" · [15] button "Archive"

        Steps so far: none
        Request: reply to Priya saying Thursday works
        """
        m.handle(["type": "transcript", "text": "reply to Priya saying Thursday works"])
        m.handle(["type": "inspect_step", "step": 1, "request": "reply to Priya saying Thursday works",
                  "app": "Safari", "url": "mail.google.com/mail/u/0/#inbox", "mode": "whole", "prompt": prompt,
                  "elements": 15, "page_wait_ms": 620])
        m.handle(["type": "inspect_text", "step": 1, "text": "", "start": true])
        m.handle(["type": "inspect_text", "step": 1, "text": "why: Priya's row is [11]; open it, then"])
        m.handle(["type": "inspect_text", "step": 1, "text": " reply"])
        m.handle(["type": "inspect_text", "step": 1, "text": " there"])
        return m
    }

    @MainActor
    public static func render(to path: String) throws {
        let live = streamingModel()
        let view = VStack(spacing: 0) {
            InspectorView(model: sampleModel(), preview: true).frame(width: 1000, height: 680)
            Rectangle().fill(Color.black).frame(width: 1000, height: 14)
            InspectorView(model: live, preview: true).frame(width: 1000, height: 360)
        }
        // Streamed pieces are coalesced on the main queue; flush them before drawing.
        RunLoop.main.run(until: Date().addingTimeInterval(0.15))
        let r = ImageRenderer(content: view)
        r.scale = 2
        guard let img = r.nsImage, let tiff = img.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            throw NSError(domain: "InspectorPreview", code: 1)
        }
        try png.write(to: URL(fileURLWithPath: path))
    }
}
