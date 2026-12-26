import AppKit
import ApplicationServices

/// Making sure of the element an action is for: that it is still the one the model saw, where it
/// shows, and what became of pressing it.
extension AXActions {
    // MARK: - Still the same one?

    /// The element with this number, unless the app has put something else in its place since the
    /// screen was read. Chat, mail and music apps draw their lists again all the time: then the same
    /// one is looked for in a fresh read.
    func element(_ id: Int?) throws -> AXUIElement {
        guard let snap = scraper.last else { throw VoxdomError.noSnapshot }
        guard let id, let el = snap.refs[id] else { throw VoxdomError.noElement(id ?? -1) }
        guard let was = snap.elements[id] else { return el }
        let gone = AX.error(el) == .invalidUIElement
        let now = gone ? "" : Self.nameNow(el)
        if !gone, Self.sameName(snap.said[id] ?? "", now, row: ["row", "group", "cell"].contains(was.role)) { return el }
        if let again = scraper.findAgain(id) {
            snap.refs[id] = again
            return again
        }
        throw VoxdomError.failed("nothing done: [\(id)] " + (gone ? "\"\(was.name.clipped(60))\" is gone from the screen"
            : "was \"\(was.name.clipped(60))\" when the screen was read and is \"\(now.clipped(60))\" now"))
    }

    /// What it calls itself, or for a row the text in it. "" if it doesn't say.
    static func nameNow(_ el: AXUIElement) -> String {
        let n = AXScraper.Walker.ask(el)
        if !n.title.isEmpty || !n.name.isEmpty { return n.name }
        return ["AXRow", "AXGroup"].contains(n.role) ? AXScraper.Walker.rowText(n.children) : ""
    }

    /// Half the words are the same: a count or a time in it may have changed, "Play" and "Pause" are two
    /// things. A row also has to begin the same: "Alex 9" isn't "Alex 1". No name: nothing to compare.
    static func sameName(_ was: String, _ now: String, row: Bool = false) -> Bool {
        let words = { (s: String) in s.lowercased().split { !$0.isLetter && !$0.isNumber }.map(String.init) }
        let a = words(was), b = words(now)
        if a.isEmpty || b.isEmpty { return true }
        if row, a.prefix(2) != b.prefix(2) { return false }
        let bare = { (w: [String]) in Set(w.filter { !$0.allSatisfy(\.isNumber) }) }
        let x = bare(a), y = bare(b)
        if x.isEmpty, y.isEmpty { return a == b }   // a day in a calendar
        return Double(x.intersection(y).count) >= Double(max(1, min(x.count, y.count))) / 2
    }

    // MARK: - Pressing

    enum Pressed { case yes, late, no }

    /// An app that opens a dialog or menu may not answer until that closes (.cannotComplete): it was
    /// pressed all the same, and a click after it would be the second one.
    static func press(_ el: AXUIElement, _ action: String = kAXPressAction) -> Pressed {
        switch AX.perform(el, action) {
        case .success: return .yes
        case .cannotComplete: return .late
        default: return .no
        }
    }

    static let late = "; the app hasn't answered yet (it may be showing a dialog or menu)"

    /// What pressing it came to, for something that is on or off. Nil: a tab or radio button that
    /// didn't react, which can be clicked without harm.
    static func pressed(_ el: AXUIElement, _ role: String, was: Int?, late: Bool) -> ActionResult? {
        guard ["AXCheckBox", "AXRadioButton"].contains(role), let was, !late else {
            return ActionResult(true, "pressed \(role)" + (late ? Self.late : ""))
        }
        let value = { (AX.attr(el, kAXValueAttribute) as? NSNumber)?.intValue }
        if role == "AXRadioButton" {
            if was == 1 { return ActionResult(true, "it was selected already") }
            return wait(0.6, { value() != 0 }) ? ActionResult(true, "pressed \(role)") : nil
        }
        let changed = wait(0.5) { value() != was }
        guard let now = value() else { return ActionResult(true, "pressed \(role)") }
        let state = now == 0 ? "off" : now == 1 ? "on" : "partly on"
        return ActionResult(true, "pressed \(role)" + (changed ? "; it is \(state) now" : ", but it is still \(state)"))
    }

    // MARK: - Where it shows

    /// What cuts the element off: the scroll areas around it, and the window or popover they are in.
    func around(_ el: AXUIElement) -> (areas: [(area: AXUIElement, content: AXUIElement)], window: AXUIElement?) {
        var areas: [(area: AXUIElement, content: AXUIElement)] = []
        var up = AX.element(el, kAXParentAttribute), below = el
        for _ in 0..<40 {
            guard let e = up else { break }
            let role = AX.string(e, kAXRoleAttribute) ?? ""
            if role == kAXWindowRole || AXScraper.overlays.contains(role) { return (areas, e) }
            if role == kAXScrollAreaRole { areas.append((e, below)) }
            (below, up) = (e, AX.element(e, kAXParentAttribute))
        }
        return (areas, nil)
    }

    /// The middle of the part of it that shows: the middle of a row half under a toolbar is the
    /// toolbar's. Scrolled into view first if too little shows.
    func clickPoint(_ el: AXUIElement) -> CGPoint? {
        guard let f = AX.frame(el), f.width > 0, f.height > 0 else { return nil }
        let (areas, window) = around(el)
        let boxes = { (areas.map(\.area) + (window.map { [$0] } ?? [])).compactMap(AX.frame) }
        if let p = Self.middle(f, in: boxes(), atLeast: 0.3) { return p }
        _ = reveal(el)
        if let p = AX.frame(el).flatMap({ Self.middle($0, in: boxes(), atLeast: 0) }) { return p }
        // A field's list of suggestions can hang out of the window: then the app says that it is there.
        guard let p = center(el), let there = AX.at(p, in: AXUIElementCreateApplication(AX.pid(el))), related(there, el) else { return nil }
        return p
    }

    static func middle(_ f: CGRect, in boxes: [CGRect], atLeast part: CGFloat) -> CGPoint? {
        let shown = boxes.filter { $0.width > 0 }.reduce(f) { $0.intersection($1) }
        guard !shown.isNull, shown.width > 0, shown.height > 0, shown.height >= min(f.height * part, 40) else { return nil }
        return CGPoint(x: shown.midX, y: shown.midY)
    }

    // MARK: - Sliders and steppers

    /// Puts a slider or stepper on a number: "70", "35%", "max".
    func setNumber(_ el: AXUIElement, _ text: String) -> ActionResult {
        let m = AX.multi(el, [kAXValueAttribute, kAXMinValueAttribute, kAXMaxValueAttribute])
        let number = { (k: String) in (m[k] as? NSNumber)?.doubleValue }
        let low = number(kAXMinValueAttribute), high = number(kAXMaxValueAttribute)
        let shows = { AXScraper.rangeText(el, AX.attr(el, kAXValueAttribute)) ?? "a value it doesn't say" }
        guard let goal = Self.goal(text, low, high) else {
            return ActionResult(false, "can't set it to \"\(text)\": it takes a number" + (low.flatMap { l in high.map { " from \(AXScraper.plain(l)) to \(AXScraper.plain($0))" } } ?? ""))
        }
        let now = { AX.number(el, kAXValueAttribute) }
        let near = max(abs((high ?? 0) - (low ?? 0)) / 100, 0.001)
        let there = { now().map { abs($0 - goal) <= near } ?? false }
        if AX.isSettable(el, kAXValueAttribute), AX.set(el, kAXValueAttribute, goal as CFNumber) == .success, Self.wait(0.4, there) {
            return ActionResult(true, "set to \(shows())")
        }
        // Step by step, as with its arrows, until it's there or stops moving.
        for _ in 0..<200 {
            guard !Stop.asked, let v = now(), !there() else { break }
            let up = v < goal
            guard Self.press(el, up ? kAXIncrementAction : kAXDecrementAction) != .no, Self.wait(0.3, { now() != v }) else { break }
            if let w = now(), (w < goal) != up { break }   // past it: its steps are bigger
        }
        return there() ? ActionResult(true, "set to \(shows())") : ActionResult(false, "couldn't set it to \(text); it is at \(shows())")
    }

    /// The value meant on this control's scale. A percentage, or more than a 0-to-1 scale has, is a part of it.
    static func goal(_ text: String, _ low: Double?, _ high: Double?) -> Double? {
        let t = text.lowercased().trimmingCharacters(in: .whitespaces)
        if ["max", "maximum"].contains(t) { return high }
        if ["min", "minimum"].contains(t) { return low }
        let percent = t.hasSuffix("%")
        guard let v = Double((percent ? String(t.dropLast()) : t).trimmingCharacters(in: .whitespaces)) else { return nil }
        guard let low, let high, high > low else { return v }
        if percent || (low == 0 && high == 1 && v > 1) { return (0...100).contains(v) ? low + (high - low) * v / 100 : nil }
        return (low...high).contains(v) ? v : nil
    }
}

extension AXScraper {
    /// The element that had this number, in a fresh read: the only one of its kind and name, or the one
    /// in its place. The numbers the model knows stay as they are.
    func findAgain(_ id: Int) -> AXUIElement? {
        guard let old = last, let was = old.elements[id] else { return nil }
        let dialogs = was.states.contains("system-dialog") ? Self.systemDialogOwners(excluding: old.pid) : []
        let fresh = read(FrontApp(pid: old.pid, name: old.app, bundle: ""), dialogs: dialogs)
        let same = fresh.elements.values.filter { ($0.role, $0.name, $0.identifier) == (was.role, was.name, was.identifier) }
        let alike = old.elements.values.filter { ($0.role, $0.name, $0.identifier) == (was.role, was.name, was.identifier) }
        if same.count == 1, alike.count == 1, !was.name.isEmpty { return fresh.refs[same[0].id] }
        let here = same.filter { e in
            guard let a = e.bounds, let b = was.bounds else { return false }
            return e.context == was.context && zip(a, b).allSatisfy { abs($0 - $1) <= 4 }
        }
        return here.count == 1 ? fresh.refs[here[0].id] : nil
    }
}
