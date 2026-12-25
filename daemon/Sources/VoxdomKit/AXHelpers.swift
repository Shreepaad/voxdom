import AppKit
import ApplicationServices

/// Thin, safe wrappers over the C accessibility API.
public enum AX {
    public static func isTrusted(prompt: Bool = false) -> Bool {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        return AXIsProcessTrustedWithOptions([key: prompt] as CFDictionary)
    }

    public static func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
        var v: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(el, name as CFString, &v)
        return err == .success ? v : nil
    }

    /// What the app answers when asked about the element (.invalidUIElement: it's gone).
    static func error(_ el: AXUIElement) -> AXError {
        var v: CFTypeRef?
        return AXUIElementCopyAttributeValue(el, kAXRoleAttribute as CFString, &v)
    }

    public static func string(_ el: AXUIElement, _ name: String) -> String? {
        attr(el, name) as? String
    }

    public static func element(_ el: AXUIElement, _ name: String) -> AXUIElement? {
        guard let v = attr(el, name), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return (v as! AXUIElement)
    }

    public static func elements(_ el: AXUIElement, _ name: String) -> [AXUIElement] {
        guard let arr = attr(el, name) as? [AnyObject] else { return [] }
        return arr.compactMap { CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil }
    }

    /// Fetch many attributes in one IPC round trip. Missing values come back as nil.
    public static func multi(_ el: AXUIElement, _ names: [String]) -> [String: AnyObject] {
        var values: CFArray?
        let err = AXUIElementCopyMultipleAttributeValues(el, names as CFArray, AXCopyMultipleAttributeOptions(rawValue: 0), &values)
        guard err == .success, let arr = values as? [AnyObject] else { return [:] }
        var out: [String: AnyObject] = [:]
        for (i, name) in names.enumerated() where i < arr.count {
            let v = arr[i]
            if CFGetTypeID(v) == AXValueGetTypeID() && AXValueGetType(v as! AXValue) == .axError { continue }
            out[name] = v
        }
        return out
    }

    public static func point(_ v: AnyObject?) -> CGPoint? {
        guard let v, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero
        return AXValueGetValue(v as! AXValue, .cgPoint, &p) ? p : nil
    }

    public static func size(_ v: AnyObject?) -> CGSize? {
        guard let v, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        var s = CGSize.zero
        return AXValueGetValue(v as! AXValue, .cgSize, &s) ? s : nil
    }

    public static func frame(_ el: AXUIElement) -> CGRect? {
        let m = multi(el, [kAXPositionAttribute, kAXSizeAttribute])
        guard let p = point(m[kAXPositionAttribute]), let s = size(m[kAXSizeAttribute]) else { return nil }
        return CGRect(origin: p, size: s)
    }

    /// What the app has at a point of the screen.
    static func at(_ p: CGPoint, in app: AXUIElement) -> AXUIElement? {
        var el: AXUIElement?
        return AXUIElementCopyElementAtPosition(app, Float(p.x), Float(p.y), &el) == .success ? el : nil
    }

    static func number(_ el: AXUIElement, _ name: String) -> Double? { (attr(el, name) as? NSNumber)?.doubleValue }

    public static func actions(_ el: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(el, &names) == .success, let arr = names as? [String] else { return [] }
        return arr
    }

    @discardableResult
    public static func perform(_ el: AXUIElement, _ action: String) -> AXError {
        AXUIElementPerformAction(el, action as CFString)
    }

    @discardableResult
    public static func set(_ el: AXUIElement, _ name: String, _ value: CFTypeRef) -> AXError {
        AXUIElementSetAttributeValue(el, name as CFString, value)
    }

    public static func isSettable(_ el: AXUIElement, _ name: String) -> Bool {
        var settable: DarwinBoolean = false
        return AXUIElementIsAttributeSettable(el, name as CFString, &settable) == .success && settable.boolValue
    }

    public static func pid(_ el: AXUIElement) -> pid_t {
        var p: pid_t = 0
        AXUIElementGetPid(el, &p)
        return p
    }

    /// The text currently visible in a text area (terminal output, editor viewport).
    public static func visibleText(_ el: AXUIElement) -> String? {
        guard let rv = attr(el, kAXVisibleCharacterRangeAttribute), CFGetTypeID(rv) == AXValueGetTypeID() else { return nil }
        var out: CFTypeRef?
        let err = AXUIElementCopyParameterizedAttributeValue(el, kAXStringForRangeParameterizedAttribute as CFString, rv, &out)
        return err == .success ? out as? String : nil
    }

    /// Text that represents a value attribute (strings, numbers, booleans).
    public static func valueText(_ v: AnyObject?) -> String? {
        switch v {
        case let s as String: return s
        case let n as NSNumber: return n.stringValue
        case let u as NSURL: return u.absoluteString
        default: return nil
        }
    }
}

public extension String {
    func clipped(_ n: Int) -> String {
        let collapsed = self.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        return collapsed.count <= n ? collapsed : String(collapsed.prefix(n - 1)) + "…"
    }
}

public struct FrontApp {
    public let pid: pid_t
    public let name: String
    public let bundle: String

    public static func current(excluding own: pid_t = ProcessInfo.processInfo.processIdentifier) -> FrontApp? {
        guard let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != own else { return nil }
        return FrontApp(pid: app.processIdentifier, name: app.localizedName ?? "", bundle: app.bundleIdentifier ?? "")
    }

    /// The apps running with a Dock icon, as macOS names them.
    public static func running() -> [String] {
        NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
            .compactMap(\.localizedName).sorted()
    }

    public static func of(pid: pid_t) -> FrontApp? {
        guard let app = NSRunningApplication(processIdentifier: pid) else { return nil }
        return FrontApp(pid: pid, name: app.localizedName ?? "", bundle: app.bundleIdentifier ?? "")
    }
}

/// Which app to read after an action. A command stays on the app it is working in, so switching
/// to another app yourself while it thinks doesn't redirect it. But an action can put another app
/// in front (a link that opens Zoom): then that one is the screen now.
public struct FrontFollow {
    var started = Date()
    var frontAtAction: pid_t?

    public init() {}

    /// A new command begins.
    public mutating func reset() { self = FrontFollow() }

    public mutating func actionBegins(front: pid_t? = FrontApp.current()?.pid) { frontAtAction = front }

    /// Its result has been read: an app that comes to the front from here on was put there by you.
    public mutating func actionOver() { frontAtAction = nil }

    /// `launched`: when the app in front was started (one opened by the command can take seconds
    /// to appear, longer than the wait after the action).
    public func target(pinned: pid_t, front: pid_t?, launched: Date?) -> pid_t {
        guard let front, front != pinned, let before = frontAtAction else { return pinned }
        if front != before { return front }
        if let launched, launched > started { return front }
        return pinned
    }

    public func target(pinned: pid_t) -> pid_t {
        let front = FrontApp.current()?.pid
        return target(pinned: pinned, front: front,
                      launched: front.flatMap { NSRunningApplication(processIdentifier: $0)?.launchDate })
    }
}
