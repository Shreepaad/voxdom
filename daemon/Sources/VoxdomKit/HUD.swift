import AppKit
import SwiftUI

/// Observable state shown in the floating card.
public final class HUDModel: ObservableObject {
    public enum Phase: String {
        case idle, listening, transcribing, thinking, acting, settling, looking, confirm, done, error
    }
    public struct Step: Identifiable, Equatable {
        public enum State { case running, ok, failed }
        public let id = UUID()
        public var text: String
        public var state: State
    }
    @Published public var phase: Phase = .idle
    /// What the user said (live while the key is held, final after).
    @Published public var heard: String = ""
    @Published public var heardLive = false
    /// Actions taken so far for this request.
    @Published public var steps: [Step] = []
    /// The answer, result or message, shown at the bottom.
    @Published public var line: String = ""
    @Published public var visible = false
    /// Recent mic levels, newest last, for the waveform.
    @Published public var levels: [CGFloat] = Array(repeating: 0, count: 5)
    /// The mic is actually delivering audio (it takes a moment to start after the key goes down).
    @Published public var micLive = true
    /// Offscreen previews can't draw the system blur.
    var preview = false
    public init() {}

    var tint: Color {
        switch phase {
        case .listening: return Color(red: 0.35, green: 0.65, blue: 1.0)
        case .transcribing, .thinking, .settling: return Color(red: 1.0, green: 0.7, blue: 0.3)
        case .looking: return Color(red: 0.4, green: 0.85, blue: 0.95)
        case .acting: return Color(red: 0.4, green: 0.85, blue: 0.55)
        case .done: return Color(red: 0.35, green: 0.85, blue: 0.5)
        case .confirm, .error: return Color(red: 1.0, green: 0.4, blue: 0.4)
        case .idle: return Color.white.opacity(0.6)
        }
    }

    var title: String {
        switch phase {
        case .idle: return "Voxdom"
        case .listening: return micLive ? "Listening" : "Starting mic…"
        case .transcribing: return "Got it"
        case .thinking: return "Thinking"
        case .acting, .settling: return "Working"
        case .looking: return "Looking at the screen"
        case .confirm: return "Needs your OK"
        case .done: return "Done"
        case .error: return "Couldn't finish"
        }
    }

    var hint: String {
        switch phase {
        case .listening: return micLive ? "Speak now · release ⌥ when done" : "One moment…"
        case .transcribing: return "Reading what you said…"
        case .thinking: return steps.isEmpty ? "Working out what to do…" : "Planning the next step…"
        case .settling: return "Waiting for the app to update…"
        case .looking: return "Using vision to find it…"
        case .confirm: return "Check this before I continue"
        default: return ""
        }
    }
}

// MARK: - Card

struct PillView: View {
    @ObservedObject var model: HUDModel
    private let spring = Animation.spring(response: 0.36, dampingFraction: 0.85)
    static let width: CGFloat = 400

    var body: some View {
        VStack {
            if model.visible {
                card
                    .transition(.asymmetric(
                        insertion: .scale(scale: 0.9, anchor: .top).combined(with: .opacity).combined(with: .offset(y: -8)),
                        removal: .scale(scale: 0.96, anchor: .top).combined(with: .opacity)))
            }
            Spacer(minLength: 0)
        }
        .frame(width: HUD.panelSize.width, height: HUD.panelSize.height, alignment: .top)
        .padding(.top, 6)
        .animation(spring, value: model.visible)
    }

    private var card: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            if !model.heard.isEmpty { heard }
            if !model.steps.isEmpty {
                divider
                stepList
            }
            if !model.line.isEmpty {
                divider
                Text(model.line)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(.white)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
                    .transition(.opacity.combined(with: .offset(y: 4)))
            }
            if model.phase == .confirm { keyHints }
        }
        .padding(14)
        .frame(width: PillView.width, alignment: .leading)
        .background(
            ZStack {
                if model.preview { Color(white: 0.16) } else { VisualEffect() }
                Color.black.opacity(0.45)
            }
            .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(model.tint.opacity(0.55), lineWidth: 1)
        )
        .shadow(color: model.tint.opacity(0.25), radius: 14, y: 2)
        .shadow(color: .black.opacity(0.35), radius: 10, y: 6)
        .animation(spring, value: model.phase)
        .animation(spring, value: model.steps)
        .animation(spring, value: model.line)
        .animation(.easeOut(duration: 0.15), value: model.heard)
    }

    private var divider: some View {
        Rectangle().fill(.white.opacity(0.1)).frame(height: 1)
    }

    private var header: some View {
        HStack(spacing: 10) {
            Indicator(model: model).frame(width: 28, height: 28)
            VStack(alignment: .leading, spacing: 1) {
                Text(model.title)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(model.tint)
                    .contentTransition(.opacity)
                if !model.hint.isEmpty {
                    Text(model.hint)
                        .font(.system(size: 11))
                        .foregroundStyle(.white.opacity(0.55))
                        .contentTransition(.opacity)
                }
            }
            Spacer(minLength: 0)
            if model.steps.count > 1 {
                Text("\(model.steps.count) steps")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.6))
                    .padding(.horizontal, 7).padding(.vertical, 2)
                    .background(Capsule().fill(.white.opacity(0.1)))
            }
        }
    }

    private var heard: some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: "quote.opening")
                .font(.system(size: 10, weight: .bold))
                .foregroundStyle(.white.opacity(0.35))
                .padding(.top, 3)
            Text(model.heard + (model.heardLive ? " ▍" : ""))
                .font(.system(size: 14))
                .foregroundStyle(.white.opacity(model.heardLive ? 0.95 : 0.75))
                .lineLimit(3)
                .truncationMode(.head)
                .fixedSize(horizontal: false, vertical: true)
                .contentTransition(.interpolate)
        }
    }

    /// The last few steps; older ones fade so the current one stands out.
    private var stepList: some View {
        let shown = Array(model.steps.suffix(5))
        let hidden = model.steps.count - shown.count
        return VStack(alignment: .leading, spacing: 6) {
            if hidden > 0 {
                Text("+ \(hidden) earlier")
                    .font(.system(size: 11)).foregroundStyle(.white.opacity(0.4))
            }
            ForEach(Array(shown.enumerated()), id: \.element.id) { i, st in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    StepIcon(state: st.state).frame(width: 14)
                    Text(st.text)
                        .font(.system(size: 13, weight: st.state == .running ? .medium : .regular))
                        .foregroundStyle(.white.opacity(st.state == .running ? 1 : (i == shown.count - 1 ? 0.85 : 0.6)))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
    }

    private var keyHints: some View {
        HStack(spacing: 12) {
            KeyCap(key: "return", label: "Yes, do it")
            KeyCap(key: "esc", label: "No")
            Spacer(minLength: 0)
            Text("or say yes / no")
                .font(.system(size: 11))
                .foregroundStyle(.white.opacity(0.5))
        }
        .padding(.top, 2)
    }
}

struct StepIcon: View {
    let state: HUDModel.Step.State
    var body: some View {
        switch state {
        case .running:
            Spinner(color: .white, size: 10, lineWidth: 1.8)
        case .ok:
            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold))
                .foregroundStyle(Color(red: 0.4, green: 0.85, blue: 0.55))
        case .failed:
            Image(systemName: "xmark").font(.system(size: 10, weight: .bold))
                .foregroundStyle(Color(red: 1.0, green: 0.45, blue: 0.45))
        }
    }
}

struct KeyCap: View {
    let key: String
    let label: String
    var body: some View {
        HStack(spacing: 5) {
            Text(key)
                .font(.system(size: 11, weight: .semibold, design: .rounded))
                .foregroundStyle(.white)
                .padding(.horizontal, 6).padding(.vertical, 2)
                .background(RoundedRectangle(cornerRadius: 5).fill(.white.opacity(0.18)))
                .overlay(RoundedRectangle(cornerRadius: 5).stroke(.white.opacity(0.25), lineWidth: 0.5))
            Text(label).font(.system(size: 12, weight: .medium)).foregroundStyle(.white.opacity(0.85))
        }
    }
}

// MARK: - Phase indicators

struct Indicator: View {
    @ObservedObject var model: HUDModel

    var body: some View {
        ZStack {
            Circle().fill(model.tint.opacity(0.16))
            Group {
                switch model.phase {
                case .listening: MicBars(levels: model.levels, color: model.tint)
                case .transcribing, .thinking, .settling: Spinner(color: model.tint)
                case .acting:
                    Image(systemName: "cursorarrow.click.2").symbolEffect(.bounce, value: model.steps.count)
                case .looking:
                    Image(systemName: "eye").symbolEffect(.pulse)
                case .confirm:
                    Image(systemName: "exclamationmark.shield.fill").symbolEffect(.pulse)
                case .done:
                    Image(systemName: "checkmark").fontWeight(.bold).transition(.scale.combined(with: .opacity))
                case .error:
                    Image(systemName: "exclamationmark.triangle.fill")
                case .idle:
                    Image(systemName: "waveform")
                }
            }
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(model.tint)
            .transition(.scale(scale: 0.6).combined(with: .opacity))
            .id(model.phase)
        }
        .animation(.spring(response: 0.3, dampingFraction: 0.7), value: model.phase)
    }
}

/// Five bars driven by recent mic levels.
struct MicBars: View {
    let levels: [CGFloat]
    let color: Color
    var body: some View {
        HStack(spacing: 2.5) {
            ForEach(0..<5, id: \.self) { i in
                Capsule()
                    .fill(color)
                    .frame(width: 2.5, height: 4 + 14 * min(1, levels[safe: i] ?? 0))
            }
        }
        .animation(.spring(response: 0.16, dampingFraction: 0.6), value: levels)
    }
}

struct Spinner: View {
    let color: Color
    var size: CGFloat = 16
    var lineWidth: CGFloat = 2.5
    var body: some View {
        TimelineView(.animation) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            Circle()
                .trim(from: 0.0, to: 0.7)
                .stroke(AngularGradient(colors: [color.opacity(0), color], center: .center),
                        style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
                .frame(width: size, height: size)
                .rotationEffect(.radians(t * 2 * .pi * 1.1))
        }
    }
}

struct VisualEffect: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        v.appearance = NSAppearance(named: .darkAqua)
        return v
    }
    func updateNSView(_ v: NSVisualEffectView, context: Context) {}
}

extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}

// MARK: - Panel

/// Non-activating floating panel: never steals focus from the app being controlled.
/// The panel has a fixed size and is transparent; the pill animates inside it.
public final class HUD {
    public let model = HUDModel()
    static let panelSize = NSSize(width: 460, height: 420)
    private let panel: NSPanel
    private let highlight: NSPanel
    private var hideWork: DispatchWorkItem?
    private var highlightGen = 0

    public init() {
        panel = HUD.makePanel()
        let host = NSHostingView(rootView: PillView(model: model))
        host.frame = NSRect(origin: .zero, size: HUD.panelSize)
        panel.contentView = host
        highlight = HUD.makePanel()
        highlight.contentView = HighlightView()
    }

    static func makePanel() -> NSPanel {
        let p = NSPanel(contentRect: .zero, styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: false)
        p.level = .statusBar
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.ignoresMouseEvents = true
        p.hidesOnDeactivate = false
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        return p
    }

    public func setMicLive(_ on: Bool) {
        DispatchQueue.main.async { [self] in model.micLive = on }
    }

    /// Start of a new request: clear the previous one's text.
    public func begin() {
        DispatchQueue.main.async { [self] in
            model.micLive = false
            model.heard = ""
            model.heardLive = false
            model.line = ""
            model.steps = []
        }
    }

    /// A new action started; the previous one (if still running) succeeded.
    public func addStep(_ text: String) {
        DispatchQueue.main.async { [self] in
            if let i = model.steps.lastIndex(where: { $0.state == .running }) { model.steps[i].state = .ok }
            model.steps.append(.init(text: text, state: .running))
        }
    }

    /// The running action finished.
    public func finishStep(ok: Bool) {
        DispatchQueue.main.async { [self] in
            if let i = model.steps.lastIndex(where: { $0.state == .running }) { model.steps[i].state = ok ? .ok : .failed }
        }
    }

    public func set(_ phase: HUDModel.Phase, line: String? = nil) {
        DispatchQueue.main.async { [self] in
            hideWork?.cancel()
            if phase == .idle {
                // Keep a finished/failed state on screen a moment, then fade out.
                if ![.done, .error].contains(model.phase) || line != nil {
                    model.phase = .idle
                }
                if let line { model.line = line }
                let linger: TimeInterval = model.phase == .error ? 5 : (model.line.isEmpty ? 1.2 : 3)
                scheduleHide(after: linger)
                return
            }
            model.phase = phase
            if let line { model.line = line }
            if phase == .done || phase == .error {
                if let i = model.steps.lastIndex(where: { $0.state == .running }) {
                    model.steps[i].state = phase == .done ? .ok : .failed
                }
                scheduleHide(after: phase == .error ? 6 : (model.steps.count > 1 || model.line.count > 40 ? 4 : 2.5))
            }
            show()
        }
    }

    /// Speech started: don't fade out while it's being read.
    public func keepVisible() {
        DispatchQueue.main.async { [self] in
            hideWork?.cancel()
            show()
        }
    }

    public func setLine(_ line: String) { DispatchQueue.main.async { self.model.line = line } }

    public func setHeard(_ text: String, live: Bool) {
        DispatchQueue.main.async {
            self.model.heard = text
            self.model.heardLive = live
        }
    }


    public func setLevel(_ level: Float) {
        DispatchQueue.main.async {
            // Map roughly -50…-10 dB to 0…1, as a rolling window.
            let db = 20 * log10(max(Double(level), 1e-5))
            let v = CGFloat(max(0, min(1, (db + 50) / 40)))
            var l = self.model.levels
            l.removeFirst()
            l.append(v)
            self.model.levels = l
        }
    }

    private func scheduleHide(after: TimeInterval) {
        hideWork?.cancel()
        let w = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.model.visible = false
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) {
                if !self.model.visible { self.panel.orderOut(nil) }
            }
        }
        hideWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + after, execute: w)
    }

    private func show() {
        guard let screen = NSScreen.main else { return }
        let s = HUD.panelSize
        let f = screen.visibleFrame
        panel.setFrame(NSRect(x: f.midX - s.width / 2, y: f.maxY - s.height, width: s.width, height: s.height), display: false)
        panel.orderFrontRegardless()
        if !model.visible { model.visible = true }
    }

    /// Flash a box around a target. `rect` is in global top-left-origin points (AX/CG coordinates).
    public func flash(_ rect: [Double], color: NSColor = .systemGreen, duration: TimeInterval = 1.1, label: String? = nil) {
        guard rect.count == 4 else { return }
        DispatchQueue.main.async { [self] in
            highlightGen += 1
            let gen = highlightGen
            let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
            let box = NSRect(x: rect[0] - 5, y: primaryHeight - rect[1] - rect[3] - 5, width: rect[2] + 10, height: rect[3] + 10)
            let view = highlight.contentView as? HighlightView
            view?.color = color
            view?.label = label
            // Room above the box for the label tag.
            let tagH: CGFloat = label == nil ? 0 : HighlightView.tagHeight + 4
            let target = NSRect(x: box.minX, y: box.minY, width: max(box.width, view?.tagWidth ?? 0), height: box.height + tagH)
            view?.boxHeight = box.height
            highlight.contentView?.needsDisplay = true
            // Start slightly larger and transparent, then settle onto the target.
            highlight.setFrame(target.insetBy(dx: -10, dy: -10), display: true)
            highlight.alphaValue = 0
            highlight.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.2
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                highlight.animator().setFrame(target, display: true)
                highlight.animator().alphaValue = 1
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + duration) { [weak self] in
                guard let self, self.highlightGen == gen else { return }
                NSAnimationContext.runAnimationGroup({ ctx in
                    ctx.duration = 0.3
                    self.highlight.animator().alphaValue = 0
                }, completionHandler: {
                    if self.highlightGen == gen { self.highlight.orderOut(nil) }
                })
            }
        }
    }
}

final class HighlightView: NSView {
    static let tagHeight: CGFloat = 20
    var color: NSColor = .systemGreen
    var label: String?
    var boxHeight: CGFloat = 0

    private var attrs: [NSAttributedString.Key: Any] {
        [.font: NSFont.systemFont(ofSize: 11, weight: .semibold), .foregroundColor: NSColor.white]
    }

    var tagWidth: CGFloat {
        guard let label else { return 0 }
        return min(320, (label as NSString).size(withAttributes: attrs).width + 16)
    }

    override func draw(_ dirtyRect: NSRect) {
        // Box at the bottom of the view, tag above it.
        let boxRect = NSRect(x: 0, y: 0, width: bounds.width, height: boxHeight > 0 ? boxHeight : bounds.height)
        let path = NSBezierPath(roundedRect: boxRect.insetBy(dx: 2, dy: 2), xRadius: 8, yRadius: 8)
        color.withAlphaComponent(0.12).setFill()
        path.fill()
        color.withAlphaComponent(0.95).setStroke()
        path.lineWidth = 2.5
        path.stroke()
        guard let label, boxHeight > 0 else { return }
        let tag = NSRect(x: 2, y: boxRect.maxY + 2, width: tagWidth, height: Self.tagHeight)
        color.withAlphaComponent(0.95).setFill()
        NSBezierPath(roundedRect: tag, xRadius: 6, yRadius: 6).fill()
        let text = NSAttributedString(string: label, attributes: attrs)
        text.draw(with: tag.insetBy(dx: 8, dy: 3), options: [.truncatesLastVisibleLine, .usesLineFragmentOrigin])
    }
}

// MARK: - Preview (renders sample states to a PNG, for checking the layout)

public enum HUDPreview {
    @MainActor
    public static func render(to path: String) throws {
        func model(_ phase: HUDModel.Phase, heard: String, live: Bool = false,
                   steps: [(String, HUDModel.Step.State)] = [], line: String = "") -> HUDModel {
            let m = HUDModel()
            m.phase = phase; m.heard = heard; m.heardLive = live; m.line = line; m.visible = true; m.preview = true
            m.levels = [0.3, 0.7, 1.0, 0.6, 0.4]
            m.steps = steps.map { HUDModel.Step(text: $0.0, state: $0.1) }
            return m
        }
        let samples = [
            model(.listening, heard: "reply to Priya saying Thursday", live: true),
            model(.acting, heard: "Reply to Priya saying Thursday works for me.",
                  steps: [("Clicking “Reply”", .ok), ("Typing “Thursday works for me.” into “Message body”", .running)],
                  line: "Replying to Priya."),
            model(.confirm, heard: "Reply to Priya saying Thursday works for me.",
                  steps: [("Clicking “Reply”", .ok), ("Typing “Thursday works for me.” into “Message body”", .ok),
                          ("Clicking “Send”", .running)], line: "Click “Send”?"),
            model(.done, heard: "Sign me up as Ada Lovelace", steps: [
                ("Typing “Ada” into “First name”", .ok), ("Typing “Lovelace” into “Last name”", .ok),
                ("Clicking “Subscribe to newsletter”", .ok), ("Clicking “Create account”", .ok)],
                line: "Signed you up as Ada Lovelace."),
            model(.error, heard: "open the quarterly report", steps: [("Opening “Finder”", .ok), ("Clicking “Reports”", .failed)],
                  line: "I couldn't find a quarterly report."),
        ]
        let column = VStack(spacing: 16) {
            ForEach(Array(samples.enumerated()), id: \.offset) { _, m in
                PillView(model: m).frame(height: 300, alignment: .top)
            }
        }
        .padding(20)
        .background(LinearGradient(colors: [Color(white: 0.75), Color(white: 0.45)], startPoint: .top, endPoint: .bottom))
        let r = ImageRenderer(content: column)
        r.scale = 2
        guard let img = r.nsImage, let tiff = img.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            throw NSError(domain: "HUDPreview", code: 1)
        }
        try png.write(to: URL(fileURLWithPath: path))
    }
}
