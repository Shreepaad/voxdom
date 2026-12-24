import AppKit
import SwiftUI

/// Observable state shown in the floating card.
public final class HUDModel: ObservableObject {
    public enum Phase: String {
        case idle, listening, transcribing, reading, thinking, acting, settling, looking, confirm, done, error
    }
    public struct Step: Identifiable, Equatable {
        public enum State { case running, ok, failed }
        public let id = UUID()
        public var text: String
        public var state: State
    }
    /// A part that has to load before Voxdom works (shown as a checklist while starting).
    public struct Part: Identifiable, Equatable {
        public enum State { case loading, ready, failed }
        public var id: String { name }
        public var name: String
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
    /// Voxdom is reading its reply out loud (the card stays up until it's finished).
    @Published public var speaking = false
    @Published public var hovering = false
    @Published public var parts: [Part] = []
    /// When this request started, and when it finished (for the timer in the header).
    @Published public var startedAt: Date?
    @Published public var finishedAt: Date?
    /// What's said is written at the cursor instead of done as a command.
    @Published public var dictating = false
    /// Offscreen previews can't draw the system glass.
    var preview = false
    public init() {}

    var starting: Bool { parts.contains { $0.state != .ready } }

    var isActive: Bool {
        [.listening, .transcribing, .reading, .thinking, .acting, .settling, .looking, .confirm].contains(phase)
    }

    var tint: Color {
        switch phase {
        case .listening: return Color(red: 0.42, green: 0.7, blue: 1.0)
        case .transcribing, .reading, .thinking, .settling: return Color(red: 1.0, green: 0.76, blue: 0.4)
        case .looking: return Color(red: 0.45, green: 0.84, blue: 0.96)
        case .acting: return Color(red: 0.48, green: 0.87, blue: 0.62)
        case .done: return Color(red: 0.45, green: 0.87, blue: 0.6)
        case .confirm, .error: return PillView.red
        case .idle: return starting ? Color(red: 1.0, green: 0.76, blue: 0.4) : Color.white.opacity(0.7)
        }
    }

    var title: String {
        switch phase {
        case .idle:
            if parts.contains(where: { $0.state == .failed }) { return "Something didn't load" }
            return starting ? "Starting Voxdom" : (parts.isEmpty ? "Voxdom" : "Ready")
        case .listening: return micLive ? (dictating ? "Dictating" : "Listening") : "Starting mic…"
        case .transcribing: return "Got it"
        case .reading: return "Reading the screen"
        case .thinking: return "Thinking"
        case .acting: return "Working"
        case .settling: return "Waiting for the app"
        case .looking: return "Looking at the screen"
        case .confirm: return "Needs your OK"
        case .done: return speaking ? "Speaking" : "Done"
        case .error: return "Couldn't finish"
        }
    }

    var hint: String {
        switch phase {
        case .idle: return starting ? "Loading models, one moment" : (parts.isEmpty ? "" : "Hold Right Option to talk")
        case .listening: return micLive ? "Release ⌥ when done" : "One moment"
        case .transcribing: return "Turning speech into text"
        case .reading: return steps.isEmpty ? "Taking in this window" : "Taking in what changed"
        case .thinking: return steps.isEmpty ? "Working out what to do" : "Planning the next step"
        case .acting: return ""
        case .settling: return "Letting it update"
        case .looking: return "Using vision"
        case .confirm: return "Check this before I continue"
        default: return ""
        }
    }
}

// MARK: - Card

struct PillView: View {
    @ObservedObject var model: HUDModel
    var onConfirm: ((Bool) -> Void)?
    var onClose: (() -> Void)?
    var onSize: ((CGSize) -> Void)?
    @State private var answerHeight: CGFloat = 0
    private let spring = Animation.spring(response: 0.34, dampingFraction: 0.9)
    static let width: CGFloat = 384
    static let radius: CGFloat = 22
    static let margin: CGFloat = 22      // room for the shadow around the card
    static let maxAnswer: CGFloat = 300  // longer answers scroll
    static let red = Color(red: 1.0, green: 0.45, blue: 0.42)

    var body: some View {
        VStack(spacing: 0) {
            if model.visible {
                card
                    .background(GeometryReader { g in Color.clear.preference(key: CardSize.self, value: g.size) })
                    .transition(.asymmetric(
                        insertion: .scale(scale: 0.96, anchor: .top).combined(with: .opacity).combined(with: .offset(y: -4)),
                        removal: .scale(scale: 0.98, anchor: .top).combined(with: .opacity)))
            }
            Spacer(minLength: 0)
        }
        .padding(PillView.margin)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .animation(spring, value: model.visible)
        .onPreferenceChange(CardSize.self) { onSize?($0) }
        .environment(\.colorScheme, .dark)
    }

    private var isConfirm: Bool { model.phase == .confirm }

    private var card: some View {
        let shape = RoundedRectangle(cornerRadius: PillView.radius, style: .continuous)
        return VStack(alignment: .leading, spacing: 0) {
            header
            if model.phase == .idle && !model.parts.isEmpty && model.heard.isEmpty {
                partList.padding(.top, 12)
            }
            if !model.heard.isEmpty {
                heard.padding(.top, 10)
            }
            if !model.steps.isEmpty {
                stepList.padding(.top, 12)
            }
            if !model.line.isEmpty {
                answer.padding(.top, model.steps.isEmpty ? 10 : 14)
            }
            if isConfirm { confirmButtons.padding(.top, 14) }
        }
        .padding(.horizontal, 16)
        .padding(.top, 13)
        .padding(.bottom, 15)
        .frame(width: PillView.width, alignment: .leading)
        .background(background(shape))
        .overlay(shape.strokeBorder(.white.opacity(0.12), lineWidth: 0.75))
        .overlay(shape.strokeBorder(PillView.red.opacity(isConfirm ? 0.6 : 0), lineWidth: 1.2))
        .shadow(color: .black.opacity(0.3), radius: 18, y: 8)
        .animation(spring, value: model.phase)
        .animation(spring, value: model.steps)
        .animation(spring, value: model.line)
        .animation(spring, value: model.parts)
        .animation(.easeOut(duration: 0.15), value: model.heard)
    }

    @ViewBuilder
    private func background(_ shape: RoundedRectangle) -> some View {
        if model.preview {
            shape.fill(Color(white: 0.13).opacity(0.94))
        } else if #available(macOS 26.0, *) {
            Color.clear.glassEffect(.regular.tint(.black.opacity(0.42)), in: shape)
        } else {
            ZStack { VisualEffect(); Color.black.opacity(0.3) }.clipShape(shape)
        }
    }

    private var header: some View {
        HStack(alignment: .center, spacing: 10) {
            Indicator(model: model).frame(width: 26, height: 26)
            VStack(alignment: .leading, spacing: 1) {
                Text(model.title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(isConfirm ? PillView.red : .white)
                    .lineLimit(1)
                    .contentTransition(.opacity)
                if !model.hint.isEmpty {
                    Text(model.hint)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.white.opacity(0.5))
                        .lineLimit(1)
                        .contentTransition(.opacity)
                }
            }
            Spacer(minLength: 6)
            Elapsed(model: model)
            if model.hovering && !model.preview {
                Button(action: { onClose?() }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(.white.opacity(0.7))
                        .frame(width: 20, height: 20)
                        .background(Circle().fill(.white.opacity(0.12)))
                }
                .buttonStyle(.plain)
                .help("Hide (Esc stops a running task)")
                .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.15), value: model.hovering)
    }

    private var heard: some View {
        Text(model.heard + (model.heardLive ? " ▍" : ""))
            .font(.system(size: 13))
            .foregroundStyle(.white.opacity(model.heardLive ? 0.9 : 0.62))
            .lineLimit(4)
            .truncationMode(.head)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.leading, 10)
            .overlay(alignment: .leading) {
                Capsule().fill(.white.opacity(0.18)).frame(width: 2)
            }
            .contentTransition(.interpolate)
    }

    /// The last few steps; finished ones recede so the current one stands out.
    private var stepList: some View {
        let shown = Array(model.steps.suffix(5))
        let hidden = model.steps.count - shown.count
        return VStack(alignment: .leading, spacing: 6) {
            if hidden > 0 {
                Text("\(hidden) earlier step\(hidden == 1 ? "" : "s")")
                    .font(.system(size: 11)).foregroundStyle(.white.opacity(0.32))
                    .padding(.leading, 20)
            }
            ForEach(shown) { st in
                HStack(alignment: .top, spacing: 8) {
                    StepIcon(state: st.state).frame(width: 12, height: 15)
                    Text(st.text)
                        .font(.system(size: 12, weight: st.state == .running ? .medium : .regular))
                        .foregroundStyle(.white.opacity(st.state == .running ? 0.95 : (st.state == .failed ? 0.8 : 0.5)))
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .transition(.opacity.combined(with: .offset(y: -3)))
            }
        }
    }

    /// The whole answer. It grows with the text; past maxAnswer it scrolls (and the card stays
    /// up while the mouse is over it, so there's time to read).
    private var answer: some View {
        let text = Text(model.line)
            .font(.system(size: 14, weight: .medium))
            .foregroundStyle(.white.opacity(0.96))
            .lineSpacing(2)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
        return Group {
            if answerHeight > PillView.maxAnswer {
                ScrollView(.vertical) { text.textSelection(.enabled) }
                    .frame(height: PillView.maxAnswer)
            } else {
                text.textSelection(.enabled)
            }
        }
        // Measure the text's natural height (hidden copy), to decide whether it needs scrolling.
        .background(alignment: .topLeading) {
            text.hidden().background(GeometryReader { g in
                Color.clear.preference(key: AnswerHeight.self, value: g.size.height)
            })
        }
        .onPreferenceChange(AnswerHeight.self) { answerHeight = $0 }
        .transition(.opacity.combined(with: .offset(y: 3)))
    }

    private var partList: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(model.parts) { p in
                HStack(spacing: 8) {
                    Group {
                        switch p.state {
                        case .loading: Spinner(color: .white.opacity(0.85), size: 9, lineWidth: 1.6)
                        case .ready: Image(systemName: "checkmark").font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(Color(red: 0.45, green: 0.87, blue: 0.6))
                        case .failed: Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(PillView.red)
                        }
                    }
                    .frame(width: 12, height: 14)
                    Text(p.name)
                        .font(.system(size: 12))
                        .foregroundStyle(.white.opacity(p.state == .loading ? 0.9 : 0.55))
                }
            }
        }
    }

    private var confirmButtons: some View {
        HStack(spacing: 8) {
            ConfirmButton(label: "Do it", key: "return", primary: true) { onConfirm?(true) }
            ConfirmButton(label: "Don't", key: "esc", primary: false) { onConfirm?(false) }
            Spacer(minLength: 0)
            Text("or say yes / no")
                .font(.system(size: 11))
                .foregroundStyle(.white.opacity(0.4))
        }
    }
}

struct CardSize: PreferenceKey {
    static let defaultValue: CGSize = .zero
    static func reduce(value: inout CGSize, nextValue: () -> CGSize) { value = nextValue() }
}

struct AnswerHeight: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = nextValue() }
}

/// Seconds since the request started: ticking while it works, frozen when it's finished.
struct Elapsed: View {
    @ObservedObject var model: HUDModel
    var body: some View {
        if let start = model.startedAt, model.phase != .idle || model.finishedAt != nil {
            TimelineView(.periodic(from: .now, by: 0.1)) { ctx in
                let end = model.finishedAt ?? ctx.date
                Text(String(format: "%.1fs", max(0, end.timeIntervalSince(start))))
                    .font(.system(size: 11, weight: .medium).monospacedDigit())
                    .foregroundStyle(.white.opacity(0.4))
            }
        }
    }
}

struct ConfirmButton: View {
    let label: String
    let key: String
    let primary: Bool
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Text(label).font(.system(size: 12, weight: .semibold))
                Text(key).font(.system(size: 10, weight: .medium)).opacity(0.6)
            }
            .foregroundStyle(.white)
            .padding(.horizontal, 12)
            .frame(height: 28)
            .background(Capsule().fill(primary ? PillView.red.opacity(0.85) : .white.opacity(0.12)))
        }
        .buttonStyle(.plain)
    }
}

struct StepIcon: View {
    let state: HUDModel.Step.State
    var body: some View {
        switch state {
        case .running:
            Spinner(color: .white.opacity(0.9), size: 9, lineWidth: 1.6)
        case .ok:
            Image(systemName: "checkmark").font(.system(size: 9, weight: .semibold))
                .foregroundStyle(.white.opacity(0.4))
        case .failed:
            Image(systemName: "xmark").font(.system(size: 9, weight: .bold))
                .foregroundStyle(PillView.red)
        }
    }
}

// MARK: - Phase indicators

struct Indicator: View {
    @ObservedObject var model: HUDModel

    var body: some View {
        ZStack {
            Circle().fill(model.tint.opacity(0.2))
            Group {
                switch model.phase {
                case .listening: MicBars(levels: model.levels, color: model.tint)
                case .transcribing, .thinking, .settling: Spinner(color: model.tint, size: 12, lineWidth: 1.8)
                case .reading:
                    Image(systemName: "text.viewfinder").symbolEffect(.pulse)
                case .acting:
                    Image(systemName: "cursorarrow.click.2").symbolEffect(.bounce, value: model.steps.count)
                case .looking:
                    Image(systemName: "eye").symbolEffect(.pulse)
                case .confirm:
                    Image(systemName: "exclamationmark").fontWeight(.heavy).symbolEffect(.pulse)
                case .done:
                    if model.speaking {
                        Image(systemName: "speaker.wave.2.fill").symbolEffect(.variableColor.iterative)
                    } else {
                        Image(systemName: "checkmark").fontWeight(.bold).transition(.scale.combined(with: .opacity))
                    }
                case .error:
                    Image(systemName: "xmark").fontWeight(.bold)
                case .idle:
                    if model.starting { Spinner(color: model.tint, size: 12, lineWidth: 1.8) }
                    else { Image(systemName: "waveform") }
                }
            }
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(model.tint)
            .transition(.scale(scale: 0.7).combined(with: .opacity))
            .id("\(model.phase)\(model.speaking)\(model.starting)")
        }
        .animation(.spring(response: 0.3, dampingFraction: 0.8), value: model.phase)
    }
}

/// Five bars driven by recent mic levels.
struct MicBars: View {
    let levels: [CGFloat]
    let color: Color
    var body: some View {
        HStack(spacing: 1.5) {
            ForEach(0..<5, id: \.self) { i in
                Capsule()
                    .fill(color)
                    .frame(width: 2, height: 3 + 10 * min(1, levels[safe: i] ?? 0))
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

/// Hosts the card. Drag it anywhere to move it (double-click puts it back); it takes clicks
/// without activating Voxdom, so the app being controlled keeps the focus.
final class CardHostingView<Content: View>: NSHostingView<Content> {
    var onHover: ((Bool) -> Void)?
    var onDoubleClick: (() -> Void)?
    private var tracking: NSTrackingArea?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { onDoubleClick?() }
        super.mouseDown(with: event)
    }

    override func mouseDragged(with event: NSEvent) {
        window?.performDrag(with: event)
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        // activeAlways: Voxdom is never the active app.
        let t = NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                               owner: self, userInfo: nil)
        addTrackingArea(t)
        tracking = t
    }

    override func mouseEntered(with event: NSEvent) { onHover?(true) }
    override func mouseExited(with event: NSEvent) { onHover?(false) }
}

/// Lets the mouse through the card while Voxdom uses it, so the card never catches Voxdom's own click.
/// Yours reach it again `delay` after the last event: macOS delivers them a moment after they're sent.
final class ClickThrough {
    private let delay: TimeInterval
    private let set: (Bool) -> Void
    private var turn = 0   // main thread only

    init(delay: TimeInterval = 0.1, set: @escaping (Bool) -> Void) { self.delay = delay; self.set = set }

    /// From any thread. With true, it's in effect when this returns.
    func callAsFunction(_ on: Bool) {
        let apply = { [self] in
            turn += 1
            if on { set(true); return }
            let mine = turn
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [self] in if turn == mine { set(false) } }
        }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.sync(execute: apply) }
        if on { usleep(10_000) }   // the window server hears of it on its own time
    }
}

/// Non-activating floating panel: never steals focus from the app being controlled.
/// It's sized to the card, so it only covers what you see, and you can move it.
public final class HUD {
    public let model = HUDModel()
    /// Clicked "Do it" / "Don't" on a confirmation.
    public var onConfirm: ((Bool) -> Void)?
    private let panel: NSPanel
    private let highlight: NSPanel
    private var hideWork: DispatchWorkItem?
    private var highlightGen = 0
    private var cardSize = NSSize(width: PillView.width, height: 60)
    private var moving = false
    /// The card stepped aside from where Voxdom was working; it goes home on the next request.
    private var movedAway = false
    private static let posKey = "hud.position"   // top-left corner, screen points

    public init() {
        panel = HUD.makePanel()
        highlight = HUD.makePanel()
        highlight.ignoresMouseEvents = true
        highlight.contentView = HighlightView()
        let host = CardHostingView(rootView: PillView(model: model, onConfirm: { [weak self] ok in
            self?.onConfirm?(ok)
        }, onClose: { [weak self] in
            self?.hideNow()
        }, onSize: { [weak self] size in
            self?.resize(to: size)
        }))
        host.onHover = { [weak self] on in
            guard let self else { return }
            self.model.hovering = on
            self.updateHide()
        }
        host.onDoubleClick = { [weak self] in
            UserDefaults.standard.removeObject(forKey: HUD.posKey)
            self?.place()
        }
        panel.contentView = host
        let through = ClickThrough { [weak self] on in
            guard let self else { return }
            self.panel.ignoresMouseEvents = on
            // The pointer may have left meanwhile without the card being told: it would never fade.
            if !on, self.model.hovering, !self.panel.frame.contains(NSEvent.mouseLocation) {
                self.model.hovering = false
                self.updateHide()
            }
        }
        Input.onMouse = { through($0) }
        panel.isMovableByWindowBackground = true
        NotificationCenter.default.addObserver(forName: NSWindow.didMoveNotification, object: panel, queue: .main) { [weak self] _ in
            guard let self, !self.moving else { return }
            let f = self.panel.frame
            UserDefaults.standard.set([f.minX, f.maxY], forKey: HUD.posKey)   // the user dragged it
        }
    }

    static func makePanel() -> NSPanel {
        let p = NSPanel(contentRect: .zero, styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: false)
        p.level = .statusBar
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = true
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        return p
    }

    // MARK: state

    public func setMicLive(_ on: Bool) {
        DispatchQueue.main.async { [self] in model.micLive = on }
    }

    /// Start of a new request: clear the previous one's text.
    public func begin(dictating: Bool = false) {
        DispatchQueue.main.async { [self] in
            model.dictating = dictating
            model.micLive = false
            model.heard = ""
            model.heardLive = false
            model.line = ""
            model.steps = []
            model.startedAt = Date()
            model.finishedAt = nil
            if movedAway { movedAway = false; if panel.isVisible { glide(to: savedTopLeft() ?? defaultTopLeft()) } }
        }
    }

    /// A part that loads at startup (language model, speech, voice): shown as a checklist.
    public func setPart(_ name: String, _ state: HUDModel.Part.State) {
        DispatchQueue.main.async { [self] in
            if let i = model.parts.firstIndex(where: { $0.name == name }) { model.parts[i].state = state }
            else { model.parts.append(.init(name: name, state: state)) }
            if model.phase == .idle {
                if state == .loading || state == .failed { show() }
                updateHide()
            }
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
            if phase == .idle {
                // A finished or failed request stays as it is until the card fades.
                if ![.done, .error].contains(model.phase) || line != nil { model.phase = .idle }
                if let line { model.line = line }
                if model.finishedAt == nil, model.startedAt != nil { model.finishedAt = Date() }
                if !model.line.isEmpty || model.starting { show() }
                updateHide()
                return
            }
            model.phase = phase
            if let line { model.line = line }
            if phase == .done || phase == .error {
                if let i = model.steps.lastIndex(where: { $0.state == .running }) {
                    model.steps[i].state = phase == .done ? .ok : .failed
                }
                if model.finishedAt == nil { model.finishedAt = Date() }
            }
            show()
            updateHide()
        }
    }

    /// Voxdom started / stopped reading its reply out loud. The card stays up while it talks.
    public func setSpeaking(_ on: Bool) {
        DispatchQueue.main.async { [self] in
            guard model.speaking != on else { return }
            model.speaking = on
            if on { show() }
            updateHide()
        }
    }

    /// Speech started: make sure the card is up.
    public func keepVisible() {
        DispatchQueue.main.async { [self] in
            show()
            updateHide()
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

    // MARK: showing and hiding

    /// The one place that decides when the card fades: never while it's working, talking,
    /// loading or under the mouse; otherwise after long enough to read what it says.
    /// (Before, a fixed timer ran during speech: the card vanished and came back between phrases.)
    private func updateHide() {
        hideWork?.cancel()
        hideWork = nil
        guard model.visible else { return }
        if model.isActive || model.speaking || model.hovering || model.starting { return }
        let readTime = Double(model.line.count) / 18          // ~18 characters a second
        let linger = model.phase == .error ? 7 : min(14, 2.2 + readTime + (model.steps.count > 1 ? 1 : 0))
        let w = DispatchWorkItem { [weak self] in self?.hideNow() }
        hideWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + linger, execute: w)
    }

    private func hideNow() {
        hideWork?.cancel()
        model.visible = false
        model.hovering = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) { [weak self] in
            guard let self, !self.model.visible else { return }
            self.panel.orderOut(nil)
        }
    }

    private func show() {
        if !panel.isVisible { place() }
        panel.orderFrontRegardless()
        if !model.visible { model.visible = true }
    }

    /// Size the panel to the card, keeping its top-left corner where it is.
    func resize(to card: CGSize) {
        guard card.height > 1 else { return }
        cardSize = card
        let m = PillView.margin
        let size = NSSize(width: card.width + 2 * m, height: card.height + 2 * m)
        let top = panel.isVisible ? panel.frame.maxY : (savedTopLeft()?.y ?? defaultTopLeft().y)
        let x = panel.isVisible ? panel.frame.minX : (savedTopLeft()?.x ?? defaultTopLeft().x)
        moving = true
        panel.setFrame(NSRect(x: x, y: top - size.height, width: size.width, height: size.height), display: true)
        moving = false
    }

    private func place() {
        let m = PillView.margin
        let size = NSSize(width: cardSize.width + 2 * m, height: cardSize.height + 2 * m)
        let tl = savedTopLeft() ?? defaultTopLeft()
        moving = true
        panel.setFrame(NSRect(x: tl.x, y: tl.y - size.height, width: size.width, height: size.height), display: true)
        moving = false
    }

    /// Keep the card off `target` (screen points, bottom-left origin): the element Voxdom is
    /// about to use. If it's covered, slide to the first free spot: home, then the screen's
    /// other top and bottom corners. Leaves room below the card for it to grow.
    func keepClear(of target: NSRect) {
        guard panel.isVisible else { return }
        let avoid = target.insetBy(dx: -28, dy: -28)
        let size = panel.frame.size
        let grow: CGFloat = 140
        func frame(_ tl: NSPoint) -> NSRect { NSRect(x: tl.x, y: tl.y - size.height - grow, width: size.width, height: size.height + grow) }
        if !frame(panel.frame.topLeft).intersects(avoid) { return }
        let screen = NSScreen.screens.first(where: { $0.frame.intersects(target) }) ?? NSScreen.main
        guard let vf = screen?.visibleFrame else { return }
        let w = size.width, h = size.height + grow
        let spots = [savedTopLeft() ?? defaultTopLeft(),
                     NSPoint(x: vf.maxX - w + 8, y: vf.maxY + 4), NSPoint(x: vf.minX - 8, y: vf.maxY + 4),
                     NSPoint(x: vf.maxX - w + 8, y: vf.minY + h), NSPoint(x: vf.minX - 8, y: vf.minY + h),
                     NSPoint(x: vf.midX - w / 2, y: vf.minY + h)]
        guard let spot = spots.first(where: { !frame($0).intersects(avoid) && vf.insetBy(dx: -30, dy: -30).contains(frame($0)) }) else { return }
        movedAway = true
        glide(to: spot)
    }

    private func glide(to topLeft: NSPoint) {
        let f = panel.frame
        let target = NSRect(x: topLeft.x, y: topLeft.y - f.height, width: f.width, height: f.height)
        guard target.origin != f.origin else { return }
        moving = true
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.28
            ctx.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            panel.animator().setFrame(target, display: true)
        }, completionHandler: { [weak self] in self?.moving = false })
    }

    private func defaultTopLeft() -> NSPoint {
        let f = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? .zero
        return NSPoint(x: f.midX - (PillView.width / 2 + PillView.margin), y: f.maxY + 4)
    }

    /// Where the user left it, if that's still on a screen.
    private func savedTopLeft() -> NSPoint? {
        guard let v = UserDefaults.standard.array(forKey: HUD.posKey) as? [Double], v.count == 2 else { return nil }
        let p = NSPoint(x: v[0], y: v[1])
        let probe = NSPoint(x: p.x + 60, y: p.y - 40)
        return NSScreen.screens.contains(where: { $0.frame.contains(probe) }) ? p : nil
    }


    /// Flash a box around a target. `rect` is in global top-left-origin points (AX/CG coordinates).
    public func flash(_ rect: [Double], color: NSColor = .systemGreen, duration: TimeInterval = 1.1, label: String? = nil) {
        guard rect.count == 4 else { return }
        DispatchQueue.main.async { [self] in
            highlightGen += 1
            let gen = highlightGen
            let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
            let box = NSRect(x: rect[0] - 5, y: primaryHeight - rect[1] - rect[3] - 5, width: rect[2] + 10, height: rect[3] + 10)
            keepClear(of: box)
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
        func model(_ phase: HUDModel.Phase, heard: String = "", live: Bool = false,
                   steps: [(String, HUDModel.Step.State)] = [], line: String = "", speaking: Bool = false,
                   parts: [(String, HUDModel.Part.State)] = [], secs: Double? = nil) -> HUDModel {
            let m = HUDModel()
            m.phase = phase; m.heard = heard; m.heardLive = live; m.line = line; m.visible = true; m.preview = true
            m.levels = [0.3, 0.7, 1.0, 0.6, 0.4]
            m.speaking = speaking
            m.steps = steps.map { HUDModel.Step(text: $0.0, state: $0.1) }
            m.parts = parts.map { HUDModel.Part(name: $0.0, state: $0.1) }
            if let secs { m.startedAt = Date(timeIntervalSinceNow: -secs); m.finishedAt = Date() }
            return m
        }
        let samples = [
            model(.idle, parts: [("Language model", .ready), ("Speech recognition", .loading), ("Voice", .loading)]),
            model(.listening, heard: "reply to Priya saying Thursday", live: true, secs: 1.4),
            model(.reading, heard: "Open YouTube and play Crab Rave.", secs: 0.9),
            model(.confirm, heard: "Reply to Priya saying Thursday works for me.",
                  steps: [("Clicking “Reply”", .ok), ("Typing “Thursday works for me.” into “Message body”", .ok),
                          ("Clicking “Send”", .running)], line: "Send “Thursday works for me.” to Priya in Messages?", secs: 5.2),
            model(.done, heard: "What does this article say about battery life?",
                  steps: [("Reading the page", .ok)],
                  line: "It says the new model lasts about 22 hours of video playback, four more than last year, mostly thanks to the more efficient display and a slightly bigger battery. Charging is also faster: 50% in 30 minutes with a 30 W adapter. The reviewer measured 19 hours in their own mixed-use test, which is still the best they've recorded for a laptop this size.",
                  speaking: true, secs: 6.8),
            model(.error, heard: "open the quarterly report", steps: [("Opening “Finder”", .ok), ("Clicking “Reports”", .failed)],
                  line: "I couldn't find a quarterly report.", secs: 4.1),
        ]
        let column = VStack(spacing: 0) {
            ForEach(Array(samples.enumerated()), id: \.offset) { _, m in
                PillView(model: m).fixedSize()
            }
        }
        .padding(10)
        .background(LinearGradient(colors: [Color(red: 0.55, green: 0.62, blue: 0.75), Color(white: 0.35)],
                                   startPoint: .top, endPoint: .bottom))
        let r = ImageRenderer(content: column)
        r.scale = 2
        guard let img = r.nsImage, let tiff = img.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            throw NSError(domain: "HUDPreview", code: 1)
        }
        try png.write(to: URL(fileURLWithPath: path))
    }
}

extension NSRect {
    var topLeft: NSPoint { NSPoint(x: minX, y: maxY) }
}
