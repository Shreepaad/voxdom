import AppKit
import Carbon.HIToolbox
import XCTest
@testable import VoxdomKit

/// A made-up app: answers accessibility questions about a tree of nodes and takes the mouse and
/// keyboard, so reading and acting are tested without touching a real one.
final class FakeApp: AXSource {
    final class Node {
        let el: AXUIElement
        var attrs: [String: Any]
        var actions: [String]
        var settable: Set<String> = []
        var children: [Node] { didSet { children.forEach { $0.parent = self } } }
        var opens: (at: Date, children: [Node])?   // children that appear a moment later
        weak var parent: Node?
        var gone = false
        var frame: CGRect? { didSet { if let old = oldValue, let f = frame { children.forEach { $0.move(f.minX - old.minX, f.minY - old.minY) } } } }
        var onAction: ((String) -> AXError)?
        var onSet: ((String, Any) -> AXError)?
        var onClick: ((Int) -> Void)?
        var onScroll: ((CGFloat) -> Void)?
        var onReturn: (() -> Void)?
        var onType: ((String) -> Void)?   // instead of adding it to the value

        private static var made: pid_t = 910_000
        private struct Weak { weak var node: Node? }
        private static var known: [pid_t: Weak] = [:]
        static func of(_ el: AXUIElement) -> Node? { var p: pid_t = 0; AXUIElementGetPid(el, &p); return known[p]?.node }
        init(_ role: String, _ frame: CGRect?, _ attrs: [String: Any], _ actions: [String], _ children: [Node]) {
            Self.made += 1
            el = AXUIElementCreateApplication(Self.made)   // a process that doesn't exist: compared, never asked
            self.attrs = attrs.merging([kAXRoleAttribute: role]) { a, _ in a }
            (self.actions, self.frame, self.children) = (actions, frame, children)
            children.forEach { $0.parent = self }
            Self.known[Self.made] = Weak(node: self)
        }

        var role: String { attrs[kAXRoleAttribute] as? String ?? "" }
        var value: String { get { attrs[kAXValueAttribute] as? String ?? "" } set { attrs[kAXValueAttribute] = newValue } }

        func move(_ dx: CGFloat, _ dy: CGFloat) { frame = frame?.offsetBy(dx: dx, dy: dy) }
        func all() -> [Node] { [self] + children.flatMap { $0.all() } }
    }

    let app: Node
    let window: Node
    var focused: Node?
    var reportsFocus = true
    var asked: [String: Int] = [:]   // questions by kind: each is a round trip to a real app
    var calls: Int { asked.values.reduce(0, +) }
    var clicked: [(node: Node, count: Int)] = []
    var keys: [String] = []
    private var allSelected = false

    init(_ window: Node, others: [Node] = [], menus: [Node] = []) {
        self.window = window
        app = Node("AXApplication", nil, [:], [], [window] + others + menus)
        app.attrs[kAXFocusedWindowAttribute] = window
        app.attrs[kAXWindowsAttribute] = [window] + others
    }

    private func node(_ el: AXUIElement) -> Node? {
        guard let n = Node.of(el) else { return nil }
        if let o = n.opens, o.at < Date() { (n.children, n.opens) = (o.children, nil) }
        var top: Node? = n
        while let t = top, !t.gone, t !== app { top = t.parent }
        return top === app ? n : nil
    }

    func value(_ n: Node, _ name: String) -> CFTypeRef? {
        switch name {
        case kAXChildrenAttribute: return n.children.map(\.el) as CFArray
        case kAXParentAttribute: return n.parent?.el
        case kAXFocusedUIElementAttribute where n === app: return reportsFocus ? focused?.el : nil
        case kAXFocusedAttribute: return (reportsFocus && n === focused) as CFBoolean
        case kAXPositionAttribute: return n.frame.flatMap { var p = $0.origin; return AXValueCreate(.cgPoint, &p) }
        case kAXSizeAttribute: return n.frame.flatMap { var s = $0.size; return AXValueCreate(.cgSize, &s) }
        default:
            switch n.attrs[name] {
            case let o as Node: return o.el
            case let o as [Node]: return o.map(\.el) as CFArray
            case let b as Bool: return b as CFBoolean
            case let v?: return v as AnyObject
            case nil: return nil
            }
        }
    }

    func copy(_ el: AXUIElement, _ name: String) -> (AXError, CFTypeRef?) {
        asked[name, default: 0] += 1
        guard let n = node(el) else { return (.invalidUIElement, nil) }
        let v = value(n, name)
        return (v == nil ? .noValue : .success, v)
    }

    func copy(_ el: AXUIElement, _ names: [String]) -> [AnyObject]? {
        asked["\(names.count) at once", default: 0] += 1
        guard let n = node(el) else { return nil }
        return names.map { name in
            if let v = value(n, name) { return v }
            var e = AXError.noValue
            return AXValueCreate(.axError, &e)!
        }
    }

    func text(_ el: AXUIElement, in range: CFTypeRef) -> String? { nil }

    func actions(_ el: AXUIElement) -> [String] { asked["actions", default: 0] += 1; return node(el)?.actions ?? [] }

    func perform(_ el: AXUIElement, _ action: String) -> AXError {
        guard let n = node(el) else { return .invalidUIElement }
        guard n.actions.contains(action) else { return .actionUnsupported }
        return n.onAction?(action) ?? .success
    }

    func set(_ el: AXUIElement, _ name: String, _ value: CFTypeRef) -> AXError {
        guard let n = node(el) else { return .invalidUIElement }
        if name == kAXFocusedAttribute, n.settable.contains(name) { focused = n; return .success }
        guard n.settable.contains(name) else { return .attributeUnsupported }
        if let onSet = n.onSet { return onSet(name, value) }
        n.attrs[name] = value
        return .success
    }

    func isSettable(_ el: AXUIElement, _ name: String) -> Bool { asked["settable", default: 0] += 1; return node(el)?.settable.contains(name) ?? false }

    /// The last one drawn there, inside everything around it that cuts it off.
    func at(_ p: CGPoint) -> Node? {
        func hit(_ n: Node) -> Node? {
            if n.role == "AXScrollArea", n.frame?.contains(p) != true { return nil }
            for c in n.children.reversed() { if let h = hit(c) { return h } }
            return n.frame?.contains(p) == true ? n : nil
        }
        return hit(app)
    }

    func at(_ p: CGPoint, in app: AXUIElement) -> AXUIElement? { at(p)?.el }
    func pid(_ el: AXUIElement) -> pid_t { var p: pid_t = 0; AXUIElementGetPid(app.el, &p); return p }

    func receive(_ e: CGEvent) {
        switch e.type {
        case .leftMouseDown, .rightMouseDown:
            guard let n = at(e.location) else { return }
            clicked.append((n, Int(e.getIntegerValueField(.mouseEventClickState))))
            if AXScraper.fieldRoles.contains(n.role) { focused = n }
            n.onClick?(Int(e.getIntegerValueField(.mouseEventClickState)))
        case .scrollWheel:
            var n = at(e.location)
            while n != nil, n?.onScroll == nil { n = n?.parent }
            n?.onScroll?(CGFloat(e.getIntegerValueField(.scrollWheelEventPointDeltaAxis1)))
        case .keyDown:
            let code = Int(e.getIntegerValueField(.keyboardEventKeycode)), cmd = e.flags.contains(.maskCommand)
            var units = [UniChar](repeating: 0, count: 32), count = 0
            e.keyboardGetUnicodeString(maxStringLength: 32, actualStringLength: &count, unicodeString: &units)
            if code == kVK_Return { keys.append("Return"); focused?.onReturn?() }
            else if code == kVK_Escape { keys.append("Escape") }
            else if code == kVK_ANSI_A, cmd { keys.append("Cmd+A"); allSelected = true }
            else if code == kVK_Delete { keys.append("Backspace"); if allSelected { focused?.value = "" }; allSelected = false }
            else if code == kVK_ANSI_V, cmd { keys.append("Cmd+V"); insert(Input.pasteboard.string(forType: .string) ?? "") }
            else if code == 0 { insert(String(utf16CodeUnits: units, count: count)) }
        default: break
        }
    }

    private func insert(_ s: String) {
        guard let f = focused else { return }
        if let onType = f.onType { onType(s) } else { f.value = (allSelected ? "" : f.value) + s }
        allSelected = false
    }

    // MARK: - Reading and acting on it

    func read(_ scraper: AXScraper = AXScraper()) -> AXSnapshot {
        let snap = scraper.read(FrontApp(pid: pid(app.el), name: "Made up", bundle: ""), dialogs: [])
        scraper.last = snap
        return snap
    }
}

func node(_ role: String, _ title: String = "", at frame: CGRect? = nil, value: Any? = nil, _ attrs: [String: Any] = [:],
          actions: [String] = [], _ children: [FakeApp.Node] = []) -> FakeApp.Node {
    var a = attrs
    if !title.isEmpty { a[kAXTitleAttribute] = title }
    if let value { a[kAXValueAttribute] = value }
    return FakeApp.Node(role, frame, a, actions, children)
}

func node(_ role: String, _ title: String = "", at frame: CGRect? = nil, value: Any? = nil,
          actions: [String] = [], _ children: [FakeApp.Node]) -> FakeApp.Node {
    node(role, title, at: frame, value: value, [:], actions: actions, children)
}

func text(_ s: String, at frame: CGRect) -> FakeApp.Node { node("AXStaticText", at: frame, value: s) }
func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect { CGRect(x: x, y: y, width: w, height: h) }

/// Tests on a made-up app: no question, click, key or clipboard reaches the Mac.
class FakeAppCase: XCTestCase {
    private let own = NSPasteboard(name: NSPasteboard.Name("voxdom-tests-\(ProcessInfo.processInfo.processIdentifier)"))
    let press = [kAXPressAction as String]
    var fake: FakeApp!
    var scraper: AXScraper!

    override func setUp() {
        Input.pasteboard = own
        Input.post = { _ in XCTFail("input without a made-up app") }
        Stop.begin(Stop.asks)
    }

    /// Shows this window in the made-up app and reads it.
    @discardableResult
    func show(_ window: FakeApp.Node, others: [FakeApp.Node] = [], menus: [FakeApp.Node] = []) -> AXSnapshot {
        fake = FakeApp(window, others: others, menus: menus)
        AX.source = fake
        Input.post = { [fake] in fake!.receive($0) }
        scraper = AXScraper()
        return fake.read(scraper)
    }

    func id(_ name: String) -> Int { scraper.last?.elements.first { $0.value.name == name }?.key ?? -1 }

    func act(_ tool: String, _ id: Int? = nil, _ text: String = "") -> ActionResult {
        var a: [String: Any] = ["tool": tool, "text": text]
        if let id { a["element_id"] = id }
        return AXActions(scraper: scraper).execute(a, pid: scraper.last?.pid)
    }

    override func tearDown() {
        AX.source = MacAX()
        Input.pasteboard = .general
        Input.post = { $0.post(tap: .cghidEventTap) }
        Stop.begin(Stop.asks)
        own.releaseGlobally()
    }
}
