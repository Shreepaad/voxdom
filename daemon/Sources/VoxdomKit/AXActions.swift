import Carbon.HIToolbox
import AppKit
import ApplicationServices

public struct ActionResult {
    public let ok: Bool
    public let detail: String
    public var launched: pid_t?   // the app open_app opened, which may not be in front yet
    public init(_ ok: Bool, _ detail: String, launched: pid_t? = nil) { self.ok = ok; self.detail = detail; self.launched = launched }
    public var json: [String: Any] {
        var out: [String: Any] = ["ok": ok, "detail": detail]
        if let launched { out["launched"] = Int(launched) }
        return out
    }
}

/// Executes agent actions against native apps using the last snapshot's element refs.
public final class AXActions {
    let scraper: AXScraper
    var typedInto: AXUIElement?   // the last field text was typed into

    public init(scraper: AXScraper) { self.scraper = scraper }

    public func execute(_ action: [String: Any], pid: pid_t?) -> ActionResult {
        let tool = action["tool"] as? String ?? ""
        let text = action["text"] as? String ?? ""
        let eid = (action["element_id"] as? NSNumber)?.intValue
        if Stop.asked { return ActionResult(false, "stopped before it began") }
        do {
            switch tool {
            case "click": return try click(element(eid), count: 1)
            case "double_click": return try click(element(eid), count: 2)
            case "type":   // type ID "" empties the field
                return try typeText(eid.map { try element($0) }, text,
                                    clear: (action["clear"] as? Bool ?? false) || (eid != nil && text.isEmpty), submit: false)
            case "type_submit": return try typeText(eid.map { try element($0) }, text, clear: false, submit: true)
            case "key":
                activateTarget(pid)
                try Input.combo((action["keys"] as? String) ?? text)
                return ActionResult(true, "pressed \(text)")
            case "scroll": return try scroll(eid.map { try element($0) }, text.isEmpty ? "down" : text)
            case "select": return try select(element(eid), text)
            case "find": return find(text, pid: pid ?? scraper.last?.pid)
            case "click_text":
                return try clickText(text, count: (action["count"] as? NSNumber)?.intValue ?? 1, pid: pid ?? scraper.last?.pid)
            case "close_tabs":
                return closeAll(try (action["ids"] as? [NSNumber] ?? []).map { try element($0.intValue) })
            case "quit_app": return quitApp(text, pid: pid ?? scraper.last?.pid)
            case "read": return read(text, pid: pid ?? scraper.last?.pid)
            case "right_click_text":
                switch locate(text, pid: pid ?? scraper.last?.pid, atWord: true) {
                case .failure(let why): return ActionResult(false, why.detail)
                case .success(let found):
                    if AX.actions(found.el).contains("AXShowMenu"), Self.press(found.el, "AXShowMenu") != .no {
                        return ActionResult(true, "opened the context menu of \"\(found.text)\"")
                    }
                    guard let p = clickPoint(found.el) else { return ActionResult(false, "\"\(found.text)\" has no position") }
                    activateTarget(pid)
                    Input.click(at: p, right: true)
                    return ActionResult(true, "right-clicked \"\(found.text)\"")
                }
            case "hover_text":
                switch locate(text, pid: pid ?? scraper.last?.pid, atWord: true) {
                case .failure(let why): return ActionResult(false, why.detail)
                case .success(let found):
                    guard let p = clickPoint(found.el) else { return ActionResult(false, "\"\(found.text)\" has no position") }
                    activateTarget(pid)
                    Input.move(to: p)
                    return ActionResult(true, "pointer over \"\(found.text)\"")
                }
            case "hover":
                let el = try element(eid)
                guard let p = clickPoint(el) else { return ActionResult(false, "element has no position") }
                activateTarget(AX.pid(el))
                Input.move(to: p)
                return ActionResult(true, "pointer over the element")
            case "right_click":
                let el = try element(eid)
                if AX.actions(el).contains("AXShowMenu"), Self.press(el, "AXShowMenu") != .no {
                    return ActionResult(true, "opened the context menu")
                }
                guard let p = clickPoint(el) else { return ActionResult(false, "element has no position") }
                activateTarget(AX.pid(el))
                Input.click(at: p, right: true)
                return ActionResult(true, "right-clicked at (\(Int(p.x)),\(Int(p.y)))")
            case "drag":
                // "x1,y1 x2,y2" in screen points (the engine resolves element IDs to points).
                let nums = text.split(whereSeparator: { $0 == " " || $0 == "," }).compactMap { Double($0) }
                guard nums.count == 4 else { return ActionResult(false, "drag needs \"x1,y1 x2,y2\"") }
                activateTarget(pid)
                Input.drag(from: CGPoint(x: nums[0], y: nums[1]), to: CGPoint(x: nums[2], y: nums[3]))
                return ActionResult(true, "dragged from (\(Int(nums[0])),\(Int(nums[1]))) to (\(Int(nums[2])),\(Int(nums[3])))")
            case "menu_search": return menuSearch(text, pid: pid ?? scraper.last?.pid, risky: action["risky"] as? [String] ?? [])
            case "back":
                activateTarget(pid)
                try Input.combo("Cmd+[")
                return ActionResult(true, "went back")
            case "open_app": return openApp(text)
            case "navigate":
                guard let url = URL(string: text.contains("://") ? text : "https://" + text),
                      ["http", "https"].contains(url.scheme ?? "") else {
                    return ActionResult(false, "bad URL \"\(text)\": write it as navigate https://www.example.com")
                }
                // In the browser you're using, not always the default one ("open Chrome", then
                // "go to YouTube" opened Brave).
                if let pid, let app = NSRunningApplication(processIdentifier: pid), let appURL = app.bundleURL,
                   NSWorkspace.shared.urlsForApplications(toOpen: url).contains(where: { $0.standardizedFileURL == appURL.standardizedFileURL }) {
                    let cfg = NSWorkspace.OpenConfiguration()
                    cfg.activates = true
                    NSWorkspace.shared.open([url], withApplicationAt: appURL, configuration: cfg)
                    return ActionResult(true, "opened \(url.absoluteString) in \(app.localizedName ?? "the browser")")
                }
                NSWorkspace.shared.open(url)
                return ActionResult(true, "opened \(url.absoluteString)")
            case "click_point":
                let parts = text.split(separator: ",").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
                guard parts.count == 2 else { return ActionResult(false, "click_point needs \"x,y\"") }
                activateTarget(pid)
                Input.click(at: CGPoint(x: parts[0], y: parts[1]))
                return ActionResult(true, "clicked at (\(Int(parts[0])),\(Int(parts[1])))")
            default:
                return ActionResult(false, "unsupported tool \(tool) in native apps")
            }
        } catch {
            return ActionResult(false, "\(error)")
        }
    }

    // MARK: - Elements

    public func activateTarget(_ pid: pid_t?) {
        guard let pid = pid ?? scraper.last?.pid, let app = NSRunningApplication(processIdentifier: pid),
              !app.isActive else { return }
        app.activate()
        usleep(150_000)
    }

    func center(_ el: AXUIElement) -> CGPoint? {
        guard let f = AX.frame(el), f.width > 0 else { return nil }
        return CGPoint(x: f.midX, y: f.midY)
    }

    func click(_ el: AXUIElement, count: Int) throws -> ActionResult {
        let role = AX.string(el, kAXRoleAttribute) ?? ""
        if role == kAXWindowRole { return raise(el) }
        if AXScraper.rangeRoles.contains(role) {   // its middle would set it to half
            return ActionResult(false, "not clicked: this is a \(AXScraper.shortRole(role)); type its new value into it instead (now \(AXScraper.rangeText(el, AX.attr(el, kAXValueAttribute)) ?? "unknown"))")
        }
        let grey = (AX.attr(el, kAXEnabledAttribute) as? NSNumber)?.boolValue == false ? " (it is greyed out, so probably nothing happened)" : ""
        let actions = AX.actions(el)
        if count == 1 {
            if actions.contains(kAXPressAction) {
                let was = (AX.attr(el, kAXValueAttribute) as? NSNumber)?.intValue
                let pressed = Self.press(el)
                if pressed != .no, let r = Self.pressed(el, role, was: was, late: pressed == .late) { return ActionResult(r.ok, r.detail + grey) }
            }
            // Through the list, so this row alone is selected: added to a selection, "delete" would take both.
            let had = isSelected(el)
            if role == "AXRow", let list = AX.element(el, kAXParentAttribute), AX.isSettable(list, kAXSelectedRowsAttribute),
               AX.set(list, kAXSelectedRowsAttribute, [el] as CFArray) == .success, Self.wait(0.3, { self.isSelected(el) }) {
                return ActionResult(true, "selected row" + (had ? " (it was selected already)" : ""))
            }
            if role == "AXRow" || role == "AXCell", AX.isSettable(el, kAXSelectedAttribute),
               AX.set(el, kAXSelectedAttribute, kCFBooleanTrue) == .success, Self.wait(0.3, { self.isSelected(el) }) {
                return ActionResult(true, "selected row" + (had ? " (it was selected already)" : ""))
            }
            if actions.contains("AXPick"), Self.press(el, "AXPick") != .no {
                return ActionResult(true, "picked")
            }
        } else if actions.contains("AXOpen"), Self.press(el, "AXOpen") != .no {
            return ActionResult(true, "opened it")
        }
        // Fallback: a real mouse click where it shows.
        activateTarget(AX.pid(el))
        guard let p = clickPoint(el) else { return ActionResult(false, "element has no position on screen") }
        Input.click(at: p, count: count)
        return ActionResult(true, "clicked at (\(Int(p.x)),\(Int(p.y)))" + grey)
    }

    /// Closes tabs (or windows) one after another, stopping at the first that doesn't close: a page
    /// may be asking whether to leave. A tab is selected first and closed with Cmd+W only once it
    /// says it is the selected one, so a slow browser never closes a different tab.
    func closeAll(_ els: [AXUIElement]) -> ActionResult {
        for (n, el) in els.enumerated() {
            let halted = ActionResult(false, "stopped: closed \(n) of \(els.count)")
            if Stop.asked { return halted }
            let name = (AX.string(el, kAXTitleAttribute) ?? AX.string(el, kAXDescriptionAttribute) ?? "").clipped(40)
            let stopped = { (why: String) in ActionResult(false, "closed \(n) of \(els.count), then \"\(name)\" \(why)") }
            if AX.string(el, kAXRoleAttribute) == kAXWindowRole {
                guard let button = AX.element(el, kAXCloseButtonAttribute), Self.press(button) != .no else {
                    return stopped("has no close button")
                }
            } else {
                let pid = AX.pid(el)
                activateTarget(pid)
                guard Self.press(el) != .no, Self.wait(1, { self.isSelected(el) && FrontApp.current()?.pid == pid }) else {
                    return stopped("didn't come to the front")
                }
                if Stop.asked { return halted }
                do { try Input.combo("Cmd+W") } catch { return stopped("\(error)") }
            }
            guard Self.wait(1.5, { Self.isGone(AX.error(el), appRunning: kill(AX.pid(el), 0) == 0) }) else {
                return stopped("didn't close; it may be asking something")
            }
        }
        return ActionResult(!els.isEmpty, "closed \(els.count) tab(s)")
    }

    /// An app too busy to answer hasn't closed anything (it may be asking whether to leave the page).
    static func isGone(_ err: AXError, appRunning: Bool) -> Bool {
        err != .success && (err != .cannotComplete || !appRunning)
    }

    func isSelected(_ el: AXUIElement) -> Bool {
        (AX.attr(el, kAXValueAttribute) as? NSNumber)?.intValue == 1 || (AX.attr(el, kAXSelectedAttribute) as? NSNumber)?.boolValue == true
    }

    static func wait(_ seconds: TimeInterval, _ done: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while !done() {
            if Date() > end { return false }
            usleep(30_000)
        }
        return true
    }

    /// Brings another window of the app forward, like clicking it.
    func raise(_ win: AXUIElement) -> ActionResult {
        if (AX.attr(win, kAXMinimizedAttribute) as? NSNumber)?.boolValue == true {
            AX.set(win, kAXMinimizedAttribute, kCFBooleanFalse)
        }
        activateTarget(AX.pid(win))
        let raised = AX.perform(win, kAXRaiseAction) == .success
        let main = AX.set(win, kAXMainAttribute, kCFBooleanTrue) == .success
        return ActionResult(raised || main, raised || main ? "brought the window to the front" : "the window didn't come forward")
    }

    /// Puts the keyboard focus in `el`. Returns nil when it's there (or the app doesn't say),
    /// else a description of the text field that has it instead. Asking for focus isn't enough:
    /// Messages' search box accepted it but the cursor stayed in the message box, so
    /// "Pri Yanta" was typed there twice and Enter sent it.
    @discardableResult
    func focus(_ el: AXUIElement) -> String? {
        activateTarget(AX.pid(el))
        let asked = AX.set(el, kAXFocusedAttribute, kCFBooleanTrue) == .success
        usleep(60_000)
        if asked, focusElsewhere(el) == nil { return nil }
        if let p = clickPoint(el) {
            Input.click(at: p)
            usleep(120_000)
        }
        return focusElsewhere(el)
    }

    /// The other text field holding the keyboard focus instead of `el`, if the app reports one.
    /// Focus on `el` itself, inside it or around it counts as `el` (a search field's inner editor).
    func focusElsewhere(_ el: AXUIElement) -> String? {
        guard let cursor = cursorField(AX.pid(el)), !related(cursor.el, el) else { return nil }
        return cursor.name
    }

    /// The text field with the cursor and what the screen calls it, if the app reports one.
    func cursorField(_ pid: pid_t) -> (el: AXUIElement, name: String)? {
        guard let f = AX.element(AXUIElementCreateApplication(pid), kAXFocusedUIElementAttribute) else { return nil }
        let role = AX.string(f, kAXRoleAttribute) ?? ""
        guard AXScraper.fieldRoles.contains(role) else { return nil }
        let id = scraper.last.flatMap { AXScraper.focusedId(f, isField: true, in: $0) { AX.element($0, kAXParentAttribute) } }
        let name = AX.string(f, kAXDescriptionAttribute) ?? AX.string(f, kAXTitleAttribute)
            ?? AX.string(f, kAXPlaceholderValueAttribute) ?? ""
        return (f, Self.fieldName(id, role: id.flatMap { scraper.last?.elements[$0]?.role } ?? AXScraper.shortRole(role), name))
    }

    /// `[7] searchfield "Search"`, with how to write there: told only that the cursor stayed in the
    /// search field, the model tried the same thing four times.
    static func fieldName(_ id: Int?, role: String, _ name: String) -> String {
        (id.map { "[\($0)] " } ?? "") + role + (name.isEmpty ? "" : " \"\(name.clipped(40))\"")
            + (id.map { " (type into [\($0)], or type without a number, writes there)" } ?? " (type without a number writes there)")
    }

    func related(_ a: AXUIElement, _ b: AXUIElement) -> Bool {
        if CFEqual(a, b) { return true }
        for (x, y) in [(a, b), (b, a)] {
            var p = AX.element(x, kAXParentAttribute)
            var hops = 0
            while let cur = p, hops < 6 {
                if CFEqual(cur, y) { return true }
                p = AX.element(cur, kAXParentAttribute)
                hops += 1
            }
        }
        return false
    }

    func focusFailure(_ el: AXUIElement, _ other: String) -> ActionResult {
        let name = AX.string(el, kAXDescriptionAttribute) ?? AX.string(el, kAXTitleAttribute) ?? "the field"
        return ActionResult(false, "nothing typed: couldn't put the cursor in \"\(name.clipped(40))\"; "
                            + "it stayed in \(other), so the text would have gone there")
    }

    func typeText(_ el: AXUIElement?, _ text: String, clear: Bool, submit: Bool) throws -> ActionResult {
        var clear = clear
        var note = ""
        let cursor = el ?? scraper.last.flatMap { AX.element(AXUIElementCreateApplication($0.pid), kAXFocusedUIElementAttribute) }
        if cursor.flatMap({ AX.string($0, kAXSubroleAttribute) }) == "AXSecureTextField" {
            return ActionResult(false, "refusing to type into a password field")
        }
        if let el {
            let role = AX.string(el, kAXRoleAttribute) ?? ""
            if AXScraper.rangeRoles.contains(role) { return setNumber(el, text) }
            let id = scraper.last?.number(of: el), shown = id.flatMap { scraper.last?.elements[$0]?.role }
            if Self.isPressed(role, shown: shown) {
                return ActionResult(false, Self.notAField(id, shown ?? AXScraper.shortRole(role), cursor: cursorField(AX.pid(el))?.name))
            }
            typedInto = el
            // Look at what is already in the field. Typing used to add to it blindly:
            // "transcription modelgithub.com", the same message typed twice.
            let current = (AX.valueText(AX.attr(el, kAXValueAttribute)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let wasFocused = (AX.attr(el, kAXFocusedAttribute) as? Bool) ?? false
            if !clear, !text.isEmpty, Self.alreadyHas(current, text) {
                if let other = focus(el) { return focusFailure(el, other) }
                if submit {
                    try Input.combo("Enter")
                    return ActionResult(true, "the text was already in the field, so it was not typed again; pressed Enter" + afterSubmit(el))
                }
                return ActionResult(true, "not typed: the field already contains this text")
            }
            if let other = focus(el) { return focusFailure(el, other) }
            if !clear, !text.isEmpty, !current.isEmpty {
                if ["AXTextField", "AXComboBox", "AXSearchField"].contains(role) {
                    clear = true   // one-line field (search box, address bar): the new text replaces the old
                    note = " (replaced \"\(current.clipped(40))\")"
                } else {
                    if !wasFocused { caretToEnd(el, current) }
                    note = " after the text already there (\"\(current.clipped(40))\")"
                }
            }
            if clear, !current.isEmpty, try !empty(el) {
                return ActionResult(false, "nothing typed: couldn't empty the field first (it shows \"\(current.clipped(40))\")")
            }
        } else {
            activateTarget(nil)
        }
        let length = text.utf16.count
        var typed = length
        let before = el.flatMap(value)
        // Pasted, a line break stays one: typed, it can send the first line of a message by itself.
        if text.count > 120 || text.contains("\n") { Input.paste(text) } else { typed = Input.type(text) }
        var sent = ""
        var arrived = true
        if let el, !text.isEmpty, before != nil, !Stop.asked { arrived = Self.arrived(text, before: before) { value(el) } }
        else if submit { usleep(80_000) }
        if Stop.asked, submit || typed < length {
            return ActionResult(false, "stopped: typed \(typed) of \(length) characters" + (submit ? ", Enter not pressed" : ""))
        }
        if !arrived, submit, let before, !before.isEmpty {
            return ActionResult(false, "typed \(text.count) chars, but the field still shows only \"\(before.clipped(40))\"; Enter not pressed")
        }
        if submit {
            try Input.combo("Enter")
            if let el { sent = afterSubmit(el) }
        }
        if clear && text.isEmpty && !submit { return ActionResult(true, "emptied the field") }
        return ActionResult(true, "typed \(text.count) chars" + note + (submit ? " and pressed Enter" + sent : "")
                            + (arrived || submit ? "" : ", but the field doesn't show it"))
    }

    func value(_ el: AXUIElement) -> String? {
        AX.valueText(AX.attr(el, kAXValueAttribute))?.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Whether the field took the text: it shows it, or something other than before (a number or date
    /// it writes in its own way).
    static func arrived(_ text: String, before: String?, _ now: () -> String?) -> Bool {
        let bare = { (s: String) in s.lowercased().filter { $0.isLetter || $0.isNumber } }   // quotes and spaces may be changed
        let start = String(bare(text).prefix(40)), long = (before ?? "").utf16.count > 20_000   // a terminal
        return wait(0.6) {
            guard let v = now() else { return true }
            return start.isEmpty || long ? v != before : bare(v).contains(start)
        } || now() != before
    }

    /// Empties the field with the cursor. A web page doesn't notice text that is set directly, so there
    /// it's done with keys, as in any field that doesn't take it. Only where the cursor is known to be:
    /// "select all" and Backspace in a list of mails would delete them.
    func empty(_ el: AXUIElement) throws -> Bool {
        if !isInWebArea(el), AX.isSettable(el, kAXValueAttribute), AX.set(el, kAXValueAttribute, "" as CFString) == .success,
           Self.wait(0.2, { (self.value(el) ?? "").isEmpty }) { return true }
        let focused = AX.element(AXUIElementCreateApplication(AX.pid(el)), kAXFocusedUIElementAttribute)
        guard (AX.attr(el, kAXFocusedAttribute) as? Bool) == true || focused.map({ related($0, el) }) == true else { return false }
        try Input.combo("Cmd+A")
        try Input.combo("Backspace")
        _ = Self.wait(0.2) { (self.value(el) ?? "").isEmpty }   // a hint in the empty field can count as its text
        return true
    }

    func isInWebArea(_ el: AXUIElement) -> Bool {
        var up = AX.element(el, kAXParentAttribute)
        for _ in 0..<40 {
            guard let e = up else { return false }
            let role = AX.string(e, kAXRoleAttribute)
            if role == "AXWebArea" { return true }
            if role == kAXWindowRole { return false }
            up = AX.element(e, kAXParentAttribute)
        }
        return false
    }

    /// Used by pressing it: asked to type there, focusing it ends in a real click on it (a window's
    /// close button). `shown`: a plain group can be listed as a row.
    static func isPressed(_ role: String, shown: String?) -> Bool {
        !takesText(role, editable: true) || shown == "row" || shown == "option"
            || ["AXMenuItem", "AXMenuBarItem", "AXDisclosureTriangle", "AXDockItem", "AXColorWell"].contains(role)
    }

    static func notAField(_ id: Int?, _ role: String, cursor: String?) -> String {
        "nothing typed: " + (id.map { "[\($0)]" } ?? "this") + " is \("aeiou".contains(role.first ?? "x") ? "an" : "a") \(role), not a text field; type into a text field "
            + "(if this opens one, click it first)" + (cursor.map { "; the cursor is in \($0)" } ?? "")
    }

    static func alreadyHas(_ current: String, _ text: String) -> Bool {
        let norm = { (s: String) in s.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").lowercased() }
        let t = norm(text), c = norm(current)
        return t.count >= 8 && c.count < 20000 && c.contains(String(t.prefix(60)))
    }

    /// Focusing a text area can leave the caret at the start: put it after the existing text.
    func caretToEnd(_ el: AXUIElement, _ current: String) {
        let full = AX.valueText(AX.attr(el, kAXValueAttribute)) ?? current
        var range = CFRange(location: (full as NSString).length, length: 0)
        if let v = AXValueCreate(.cfRange, &range), AX.isSettable(el, kAXSelectedTextRangeAttribute) {
            _ = AX.set(el, kAXSelectedTextRangeAttribute, v)
        } else {
            try? Input.combo("Cmd+Down")
        }
    }

    /// Chat and message boxes empty themselves when Enter sends: say which happened.
    func afterSubmit(_ el: AXUIElement) -> String {
        _ = Self.wait(0.3) { (self.value(el) ?? "").isEmpty }
        guard let v = value(el) else { return "" }
        return v.isEmpty
            ? "; the field is empty now (sent)" : "; the text is still in the field"
    }

    static let directions = ["up", "down", "left", "right", "top", "bottom"]

    func scroll(_ el: AXUIElement?, _ direction: String) throws -> ActionResult {
        let way = direction.lowercased().trimmingCharacters(in: .whitespaces)
        guard Self.directions.contains(way) else {
            return ActionResult(false, "can't scroll \"\(direction)\": use \(Self.directions.joined(separator: ", "))")
        }
        var p: CGPoint?
        var amount: Int32 = 400
        var up = el
        if let el {
            p = center(el)
            // Over the part of it that shows, and less than the area's height so nothing is skipped.
            for _ in 0..<8 where up != nil && AX.string(up!, kAXRoleAttribute) != kAXScrollAreaRole { up = AX.element(up!, kAXParentAttribute) }
            if let area = up.flatMap(AX.frame), let f = AX.frame(el), let s = Self.scrollSpot(f, in: area) { (p, amount) = s }
        }
        if p == nil, let snap = scraper.last {
            let appEl = AXUIElementCreateApplication(snap.pid)
            if let w = AX.element(appEl, kAXFocusedWindowAttribute), let f = AX.frame(w) { p = CGPoint(x: f.midX, y: f.midY) }
        }
        guard let p else { return ActionResult(false, "nothing to scroll") }
        if way == "top" || way == "bottom" { return scrollToEnd(way, at: p, area: up, pid: el.map(AX.pid)) }
        let (dy, dx): (Int32, Int32) = ["up": (amount, 0), "left": (0, amount), "right": (0, -amount)][way] ?? (-amount, 0)
        guard let pid = el.map(AX.pid) ?? scraper.last?.pid else { return ActionResult(false, "nothing to scroll") }
        let moved = wheel(at: p, dy: dy, dx: dx, box: up.flatMap(AX.frame), app: AXUIElementCreateApplication(pid), patience: 0.25)
        return ActionResult(true, "scrolled \(way)" + (moved == false ? ", but nothing moved: this is the end, or it doesn't scroll" : ""))
    }

    /// Turns the wheel there. Whether anything under it moved within `patience`; nil: can't tell.
    func wheel(at p: CGPoint, dy: Int32, dx: Int32 = 0, box: CGRect?, app: AXUIElement, patience: TimeInterval) -> Bool? {
        let points = [0, -0.25, 0.25].map { CGPoint(x: p.x, y: p.y + (box?.height ?? 0) * $0) }
        let seen = points.compactMap { AX.at($0, in: app) }, before = seen.map(AX.frame)
        Input.scroll(at: p, dy: dy, dx: dx)
        guard Self.moved(before, before, in: box) != nil else { return nil }
        return Self.wait(patience) { Self.moved(before, seen.map(AX.frame), in: box) == true }
    }

    /// To the very top or bottom: with the area's scroll bar, else with the wheel until nothing moves.
    func scrollToEnd(_ end: String, at p: CGPoint, area known: AXUIElement?, pid: pid_t?) -> ActionResult {
        guard let pid = pid ?? scraper.last?.pid else { return ActionResult(false, "nothing to scroll") }
        let app = AXUIElementCreateApplication(pid)
        var area = known ?? AX.at(p, in: app)
        for _ in 0..<20 where area != nil && AX.string(area!, kAXRoleAttribute) != kAXScrollAreaRole { area = AX.element(area!, kAXParentAttribute) }
        let goal = end == "top" ? 0.0 : 1.0
        if let bar = area.flatMap({ AX.element($0, kAXVerticalScrollBarAttribute) }), AX.isSettable(bar, kAXValueAttribute) {
            let r = Self.untilStill(seconds: 2, stopped: { Stop.asked }) {   // again if more was loaded at the end
                let before = AX.number(bar, kAXValueAttribute)
                guard AX.set(bar, kAXValueAttribute, goal as CFNumber) == .success else { return false }
                usleep(150_000)
                return before.map { abs($0 - goal) > 0.001 }
            }
            if r == .stopped || abs((AX.number(bar, kAXValueAttribute) ?? -1) - goal) < 0.01 { return Self.ended(r, end) }
        }
        let box = area.flatMap(AX.frame)
        return Self.ended(Self.untilStill(stopped: { Stop.asked }) {
            let moved = wheel(at: p, dy: end == "top" ? 4000 : -4000, box: box, app: app, patience: 0.15)
            if moved == nil { usleep(150_000) }
            return moved
        }, end)
    }

    /// Did what was under the pointer move? Nil: can't tell (only something as big as the area itself is there).
    static func moved(_ before: [CGRect?], _ after: [CGRect?], in area: CGRect?) -> Bool? {
        let known = zip(before, after).filter { $0.0 != nil }
        if known.contains(where: { $0.0 != $0.1 }) { return true }
        return known.contains { b, _ in area.map { b!.height < $0.height } ?? true } ? false : nil
    }

    enum End { case reached, stopped, unsure }

    /// Repeats `step` until it moved nothing twice in a row, with a limit: some pages never end.
    static func untilStill(seconds: TimeInterval = 4, stopped: () -> Bool, step: () -> Bool?) -> End {
        let until = Date().addingTimeInterval(seconds)
        var still = 0
        while Date() < until {
            if stopped() { return .stopped }
            guard let moved = step() else { continue }
            still = moved ? 0 : still + 1
            if still == 2 { return .reached }
        }
        return .unsure
    }

    static func ended(_ r: End, _ end: String) -> ActionResult {
        switch r {
        case .reached: return ActionResult(true, "scrolled to the \(end)")
        case .stopped: return ActionResult(false, "stopped while scrolling to the \(end)")
        case .unsure: return ActionResult(true, "scrolled far towards the \(end), but couldn't tell if this is the end")
        }
    }

    static func scrollSpot(_ f: CGRect, in area: CGRect) -> (CGPoint, Int32)? {
        let shown = f.intersection(area)
        guard !shown.isNull, shown.width > 0, shown.height > 0 else { return nil }
        return (CGPoint(x: shown.midX, y: shown.midY), Int32(max(40, min(400, area.height * 0.8))))
    }

    /// Find text anywhere in the front window (also off screen) and scroll it into view.
    func find(_ query: String, pid: pid_t?) -> ActionResult {
        switch locate(query, pid: pid) {
        case .failure(let why): return pid.flatMap { lookFurther(query, pid: $0) } ?? ActionResult(false, why.detail)
        case .success(let best):
            let more = best.matches > 1 ? " (\(best.matches) matches; showing the closest)" : ""
            return Self.foundIt(best.text, shown: reveal(best.el), more)
        }
    }

    /// Lists in chat, music and web-made apps hold only the rows near the ones in sight: scrolls them
    /// down, then up, reading as it goes. About where they were if it isn't there. Nil: no such list.
    func lookFurther(_ query: String, pid: pid_t) -> ActionResult? {
        let app = AXUIElementCreateApplication(pid)
        guard let win = AX.element(app, kAXFocusedWindowAttribute) else { return nil }
        let lists = partialLists(win).prefix(2)
        var all = true
        for list in lists {
            guard let box = AX.frame(list) else { continue }
            let p = CGPoint(x: box.midX, y: box.midY), step = Int32(max(40, box.height * 0.8))
            let bar = AX.element(list, kAXVerticalScrollBarAttribute), was = bar.flatMap { AX.attr($0, kAXValueAttribute) }
            let until = Date().addingTimeInterval(5 / Double(lists.count))
            var net: Int32 = 0, ends = 0
            for way in [-step, step] {
                while Date() < until, !Stop.asked {
                    guard wheel(at: p, dy: way, box: box, app: app, patience: 0.3) != false else { ends += 1; break }
                    net += way
                    usleep(60_000)   // new rows are filled in
                    if case .success(let hit) = locate(query, pid: pid, seconds: 0.5) { return Self.foundIt(hit.text, shown: reveal(hit.el), "") }
                }
            }
            if Stop.asked { return ActionResult(false, "stopped while looking for \"\(query)\"") }
            all = all && ends == 2
            if let bar, let was, AX.set(bar, kAXValueAttribute, was) == .success { continue }
            while net != 0 {
                let back = max(-4000, min(4000, -net))
                _ = wheel(at: p, dy: back, box: box, app: app, patience: 0.1)
                net += back
            }
        }
        return lists.isEmpty ? nil : ActionResult(false, "\"\(query)\" is not in this window, also not further down or up its list"
                                                  + (all ? "" : " as far as there was time to look"))
    }

    /// The scrolling lists, left to right, whose tree ends close to what is in sight. One that is there
    /// whole has been searched already.
    func partialLists(_ win: AXUIElement) -> [AXUIElement] {
        var found: [(el: AXUIElement, box: CGRect)] = [], ends: [CGRect] = []
        var queue = [win], head = 0
        let until = Date().addingTimeInterval(0.5)
        while head < queue.count, head < 4000, Date() < until {
            let n = AXScraper.Walker.ask(queue[head]); head += 1
            if let f = n.frame, f.width > 0, f.height > 0 {
                if [kAXScrollAreaRole, "AXWebArea", kAXListRole, kAXTableRole, kAXOutlineRole].contains(n.role), n.children.count > 0, f.height > 150 {
                    // The area around a list scrolls it.
                    if !found.contains(where: { $0.box.insetBy(dx: -4, dy: -4).contains(f) && $0.box.width < f.width * 1.5 }) { found.append((n.el, f)) }
                }
                if n.children.isEmpty || n.role == "AXRow" { ends.append(f) }
            }
            queue += n.children
        }
        return found.filter { list in
            !ends.contains { f in f.midX > list.box.minX && f.midX < list.box.maxX
                && (f.minY > list.box.maxY + list.box.height * 1.5 || f.maxY < list.box.minY - list.box.height * 1.5) }
        }.sorted { $0.box.minX < $1.box.minX }.map(\.el)
    }

    static func foundIt(_ text: String, shown: Bool?, _ more: String) -> ActionResult {
        switch shown {
        case true?: return ActionResult(true, "found \"\(text)\" and scrolled to it\(more)")
        case false?: return ActionResult(false, "found \"\(text)\", but couldn't scroll to it\(more)")
        case nil: return ActionResult(true, "found \"\(text)\", but couldn't tell if it is in view\(more)")
        }
    }

    /// Scrolls the element into view: with its own action or that of the nearest ancestor that has
    /// it, else with the scroll bars around it (native tables have no such action). Whether it is
    /// in view now; nil if it doesn't say where it is.
    func reveal(_ el: AXUIElement) -> Bool? {
        var up: AXUIElement? = el, asked = false
        for _ in 0..<6 where !asked {
            guard let e = up, AX.string(e, kAXRoleAttribute) != kAXWindowRole else { break }
            if AX.actions(e).contains("AXScrollToVisible") { asked = AX.perform(e, "AXScrollToVisible") == .success }
            up = AX.element(e, kAXParentAttribute)
        }
        let (areas, window) = around(el)
        let boxes = areas.map(\.area) + (window.map { [$0] } ?? [])
        let shown = { AX.frame(el).flatMap { $0.height > 0 ? Self.isShown($0, in: boxes.compactMap(AX.frame)) : nil } }
        if Self.wait(asked ? 0.5 : 0, { shown() == true }) { return true }
        for (area, content) in areas { bring(el, into: area, content: content) }
        return shown()
    }

    /// Moves the area's scroll bar until the element shows. How far the content moves per step of the
    /// bar comes from its height at first, then from how far the element really moved.
    func bring(_ el: AXUIElement, into area: AXUIElement, content: AXUIElement) {
        guard let bar = AX.element(area, kAXVerticalScrollBarAttribute), AX.isSettable(bar, kAXValueAttribute) else { return }
        var travel = (AX.frame(content)?.height ?? 0) - (AX.frame(area)?.height ?? 0)
        for _ in 0..<5 {
            guard !Stop.asked, let f = AX.frame(el), let box = AX.frame(area), !Self.isShown(f, in: [box]),
                  let v = AX.number(bar, kAXValueAttribute) else { return }
            let to = Self.barValue(v, showing: f, in: box, travel: travel)
            guard to != v, AX.set(bar, kAXValueAttribute, to as CFNumber) == .success else { return }
            _ = Self.wait(0.3) { AX.frame(el)?.minY != f.minY }
            if let g = AX.frame(el), let now = AX.number(bar, kAXValueAttribute),
               let t = Self.travel(moved: f.minY - g.minY, by: now - v) { travel = t }
        }
    }

    /// The scroll bar value (0 top, 1 bottom) that puts the element in the middle of the area.
    /// `travel`: how far the content moves from 0 to 1; not known yet (0), a tenth of the way is tried.
    static func barValue(_ now: Double, showing f: CGRect, in area: CGRect, travel: CGFloat) -> Double {
        let off = f.midY - area.midY
        return min(1, max(0, now + Double(off / (travel > 1 ? travel : abs(off) * 10))))
    }

    static func travel(moved: CGFloat, by step: Double) -> CGFloat? {
        guard abs(step) > 0.0001, moved / step > 1 else { return nil }
        return moved / step
    }

    /// All of it is inside every box, or for something taller than the space, enough to fill half of it.
    static func isShown(_ f: CGRect, in boxes: [CGRect]) -> Bool {
        guard let first = boxes.first else { return true }
        let box = boxes.dropFirst().reduce(first) { $0.intersection($1) }, part = f.intersection(box)
        guard !part.isNull, part.width > 0 else { return false }
        return part.height >= (f.height <= box.height ? f.height - 2 : box.height / 2)
    }

    /// Click the thing showing this text: for items the screen lists without an ID
    /// (search suggestions, plain text rows in web pages).
    func clickText(_ query: String, count: Int, pid: pid_t?) throws -> ActionResult {
        switch locate(query, pid: pid, atWord: true) {
        case .failure(let why): return ActionResult(false, why.detail)
        case .success(let best):
            // Press the nearest pressable element (the text itself is often inside a link or row).
            var el: AXUIElement? = best.el
            if count == 1 {
                let window = around(best.el).window.flatMap(AX.frame)
                for hop in 0..<5 {
                    // Not a whole pane that listens for clicks on what is in it: it wouldn't know on what.
                    guard let e = el, hop == 0 || !AXScraper.isPane(AX.frame(e), children: 1, in: window) else { break }
                    if AX.actions(e).contains(kAXPressAction) {
                        let pressed = Self.press(e)
                        if pressed != .no { return ActionResult(true, "pressed \"\(best.text)\"" + (pressed == .late ? Self.late : "")) }
                    }
                    el = AX.element(e, kAXParentAttribute)
                }
            }
            _ = reveal(best.el)
            guard let p = clickPoint(best.el) else { return ActionResult(false, "\"\(best.text)\" has no position on screen") }
            activateTarget(pid)
            Input.click(at: p, count: count)
            return ActionResult(true, "clicked \"\(best.text)\" at (\(Int(p.x)),\(Int(p.y)))")
        }
    }

    struct Located { let el: AXUIElement; let text: String; let matches: Int }
    struct NotFound: Error { let detail: String }

    /// Breadth-first search of the front window for text (title, value or description).
    /// Exact match beats whole word beats substring. `atWord` (to click it): never from the middle
    /// of a word, or "Follow" would press "Unfollow".
    func locate(_ query: String, pid: pid_t?, atWord: Bool = false, seconds: TimeInterval = 1.5) -> Result<Located, NotFound> {
        let q = query.lowercased().trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return .failure(NotFound(detail: "needs the text to look for")) }
        guard let pid else { return .failure(NotFound(detail: "no app to search")) }
        let app = AXUIElementCreateApplication(pid)
        guard let win = AX.element(app, kAXFocusedWindowAttribute) ?? AX.elements(app, kAXWindowsAttribute).first
        else { return .failure(NotFound(detail: "no window to search")) }
        let pattern = "(^|[^a-z0-9])" + NSRegularExpression.escapedPattern(for: q) + "($|[^a-z0-9])"
        let word = try? NSRegularExpression(pattern: pattern)
        let keys = [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute, kAXChildrenAttribute] as [String]
        var rows: [AXUIElement] = []
        var queue = [win], head = 0, matches = 0
        var best: (el: AXUIElement, score: Int, text: String)?, typed: (el: AXUIElement, score: Int, text: String)?
        let deadline = Date().addingTimeInterval(seconds)
        search: while head < queue.count && head < 8000 && Date() < deadline {
            let el = queue[head]; head += 1
            let v = AX.multi(el, keys + [kAXRoleAttribute, kAXSubroleAttribute, kAXFocusedAttribute])
            let typing = Self.isTyping(v[kAXRoleAttribute] as? String ?? "", subrole: v[kAXSubroleAttribute] as? String ?? "",
                                       focused: (v[kAXFocusedAttribute] as? NSNumber)?.boolValue ?? false,
                                       typedInto: typedInto.map { CFEqual($0, el) } ?? false)
            if v[kAXRoleAttribute] as? String == kAXRowRole { rows.append(el) }
            for key in keys.dropLast() {
                guard let s = v[key] as? String else { continue }
                let t = s.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
                guard atWord ? Self.startsAtWord(q, in: t) : Self.holds(q, in: t) else { continue }
                let score = t == q ? 3 : (word?.firstMatch(in: t, range: NSRange(t.startIndex..., in: t)) != nil ? 2 : 1)
                if typing, key == kAXValueAttribute {
                    if score > (typed?.score ?? 0) { typed = (el, score, String(s.prefix(80))) }
                    continue
                }
                matches += 1
                if score > (best?.score ?? 0) { best = (el, score, String(s.prefix(80))) }
                if score == 3 { break search }
            }
            if let kids = v[kAXChildrenAttribute] as? [AnyObject] {
                queue += kids.compactMap { CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil }
            }
        }
        if best == nil, q.count > 2 {
            // A row's name is the text of all its cells together, which no single element has.
            let until = Date().addingTimeInterval(seconds)
            for row in rows where Date() < until {
                let t = AXScraper.Walker.rowText(AX.elements(row, kAXChildrenAttribute))
                if t.lowercased().hasPrefix(q) { return .success(Located(el: row, text: t.clipped(80), matches: 1)) }
            }
        }
        guard let best = best ?? typed else { return .failure(NotFound(detail: "\"\(query)\" is not in this window")) }
        return .success(Located(el: best.el, text: best.text, matches: matches))
    }

    /// A field used to look for something: its own text is what was just typed there, so it only
    /// counts as found when nothing else in the window matches.
    static func isTyping(_ role: String, subrole: String, focused: Bool, typedInto: Bool) -> Bool {
        AXScraper.fieldRoles.contains(role) && (focused || typedInto || role == "AXSearchField" || subrole == "AXSearchField")
    }

    /// The text is in there, but not as part of a longer number: "Alex 1" isn't in "Alex 12".
    static func holds(_ q: String, in t: String) -> Bool {
        guard t.contains(q) else { return false }
        guard q.last?.isNumber == true else { return true }
        return t.range(of: NSRegularExpression.escapedPattern(for: q) + "(?!\\d)", options: .regularExpression) != nil
    }

    static func startsAtWord(_ q: String, in t: String) -> Bool {
        // Scripts written without spaces between words have no boundary to look for.
        guard let c = q.first, c.isCased || c.isNumber else { return t.contains(q) }
        return t.range(of: "(?<![\\p{L}\\p{N}])" + NSRegularExpression.escapedPattern(for: q), options: .regularExpression) != nil
    }

    /// The full text of what's in the window (a web page, PDF, document or note), in reading
    /// order and not limited to what is visible. With a query: the text starting near it.
    func read(_ query: String, pid: pid_t?) -> ActionResult {
        guard let pid else { return ActionResult(false, "no app to read") }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.5)
        guard let win = AX.element(app, kAXFocusedWindowAttribute) ?? AX.elements(app, kAXWindowsAttribute).first
        else { return ActionResult(false, "no window to read") }
        // Prefer the page/document areas over the app's toolbars and sidebars. A conversation in a mail
        // app has one for each mail.
        var roots: [AXUIElement] = []
        var queue = [win], head = 0
        let searching = Date().addingTimeInterval(1)
        while head < queue.count && head < 3000 && Date() < searching {
            let el = queue[head]; head += 1
            let m = AX.multi(el, [kAXRoleAttribute, kAXChildrenAttribute, kAXSizeAttribute])
            if m[kAXRoleAttribute] as? String == "AXWebArea" {
                if AX.size(m[kAXSizeAttribute]).map({ $0.width > 0 && $0.height > 0 }) ?? true { roots.append(el) }
                continue
            }
            queue += (m[kAXChildrenAttribute] as? [AnyObject] ?? []).compactMap { CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil }
        }
        if roots.isEmpty, let f = AX.element(app, kAXFocusedUIElementAttribute),
           ["AXTextArea", "AXTextField"].contains(AX.string(f, kAXRoleAttribute) ?? ""),
           let v = AX.string(f, kAXValueAttribute), v.count > 200 {
            return ActionResult(true, excerpt(v, query))  // a document or note being edited
        }
        var out = "", nodes = 0
        let deadline = Date().addingTimeInterval(2.0)
        func walk(_ el: AXUIElement, _ depth: Int) {
            guard depth < 60, nodes < 30000, out.count < 60000, Date() < deadline else { return }
            nodes += 1
            let v = AX.multi(el, [kAXRoleAttribute, kAXValueAttribute, kAXTitleAttribute, kAXChildrenAttribute, kAXDescriptionAttribute])
            let role = v[kAXRoleAttribute] as? String ?? ""
            if ["AXButton", "AXMenuButton", "AXPopUpButton", "AXScrollBar", "AXMenuBar", "AXToolbar"].contains(role) { return }
            if role == "AXStaticText" || role == "AXTextArea" || role == "AXTextField" {
                let said = [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute].lazy.compactMap { v[$0] as? String }
                if let t = role == "AXStaticText" ? said.first(where: { !$0.isEmpty }) : v[kAXValueAttribute] as? String, !t.isEmpty { out += t + (role == "AXStaticText" ? " " : "\n") }
                if role != "AXStaticText" { return }
            } else if role == "AXHeading" || role == "AXParagraph" || role == "AXRow" || role == "AXListItem" {
                if !out.hasSuffix("\n") { out += "\n" }
            }
            for c in (v[kAXChildrenAttribute] as? [AnyObject] ?? []) where CFGetTypeID(c) == AXUIElementGetTypeID() {
                walk(c as! AXUIElement, depth + 1)
            }
        }
        for root in roots.isEmpty ? [win] : roots {
            while out.last == " " { out.removeLast() }
            if !out.isEmpty, !out.hasSuffix("\n") { out += "\n" }
            walk(root, 0)
        }
        let text = out.replacingOccurrences(of: "[ \t]+", with: " ", options: .regularExpression)
            .replacingOccurrences(of: "\\n\\s*\\n+", with: "\n", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else {
            return ActionResult(false, "no readable text here (the content may be drawn as an image or canvas: use look)")
        }
        return ActionResult(true, excerpt(text, query))
    }

    func excerpt(_ text: String, _ query: String) -> String {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty, let r = text.range(of: q, options: .caseInsensitive) else { return text }
        let start = text.index(r.lowerBound, offsetBy: -min(200, text.distance(from: text.startIndex, to: r.lowerBound)))
        return "…" + String(text[start...])
    }

    /// Quit an app politely (it can still ask to save). No name = the app in front.
    func quitApp(_ name: String, pid: pid_t?) -> ActionResult {
        let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        let q = name.lowercased().replacingOccurrences(of: ".app", with: "").trimmingCharacters(in: .whitespaces)
        let target: NSRunningApplication?
        if q.isEmpty {
            target = pid.flatMap { NSRunningApplication(processIdentifier: $0) } ?? NSWorkspace.shared.frontmostApplication
        } else {
            let fits = Self.appsNamed(q, apps.map { $0.localizedName ?? "" })
            if fits.count > 1 {
                let names = fits.map { apps[$0].localizedName ?? "" }.joined(separator: ", ")
                return ActionResult(false, "\"\(name)\" could be \(names): say which one. Nothing was quit")
            }
            target = fits.first.map { apps[$0] }
        }
        guard let app = target else { return ActionResult(false, "no running app named \"\(name)\"") }
        let appName = app.localizedName ?? name
        if Bundle.main.bundleIdentifier != nil, app.bundleIdentifier == Bundle.main.bundleIdentifier {
            return ActionResult(false, "won't quit Voxdom itself")
        }
        guard app.terminate() else { return ActionResult(false, "\(appName) refused to quit") }
        for _ in 0..<20 where !app.isTerminated { usleep(100_000) }
        return app.isTerminated ? ActionResult(true, "quit \(appName); it is no longer running")
                                : ActionResult(true, "asked \(appName) to quit; it may be showing a save or confirm dialog")
    }

    /// Which of these apps the name means: exactly, else as whole words ("code" is not Xcode).
    static func appsNamed(_ query: String, _ names: [String]) -> [Int] {
        let words = { (s: String) in s.lowercased().split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init) }
        var q = words(query)
        if q.last == "app" { q.removeLast() }   // "the Music app"; "app" alone names none
        guard !q.isEmpty else { return [] }
        let exact = names.indices.filter { words(names[$0]) == q }
        return !exact.isEmpty ? exact : names.indices.filter { i in
            let n = words(names[i])
            return n.count > q.count && (0...(n.count - q.count)).contains { Array(n[$0..<($0 + q.count)]) == q }
        }
    }

    /// What came of choosing an option, from what the control shows now (nil: it doesn't say).
    static func chosen(_ option: String, accepted: Bool, shows: String?) -> ActionResult {
        if let s = shows?.lowercased(), !option.isEmpty, s.contains(option.lowercased()) { return ActionResult(true, "selected \(option)") }
        if !accepted { return ActionResult(false, "the app didn't accept \"\(option)\"") }
        return ActionResult(true, "chose \(option), but couldn't confirm it: "
                            + (shows == nil ? "the control doesn't show its value" : "the control shows something else"))
    }

    private func shown(_ el: AXUIElement, after option: String) -> String? {
        let now = { AX.valueText(AX.attr(el, kAXValueAttribute)) }
        _ = Self.wait(0.5) { now()?.lowercased().contains(option.lowercased()) ?? true }
        return now()
    }

    func select(_ el: AXUIElement, _ option: String) throws -> ActionResult {
        let role = AX.string(el, kAXRoleAttribute) ?? ""
        if role == "AXComboBox" || role == "AXTextField" {
            let accepted = AX.set(el, kAXValueAttribute, option as CFString) == .success
            AX.perform(el, kAXConfirmAction)
            let shows = shown(el, after: option)
            if shows?.lowercased().contains(option.lowercased()) == false { return try typeText(el, option, clear: true, submit: false) }
            return Self.chosen(option, accepted: accepted, shows: shows)
        }
        if AXScraper.rangeRoles.contains(role) { return setNumber(el, option) }
        let want = option.lowercased()
        if role == "AXPopUpButton", let now = AX.valueText(AX.attr(el, kAXValueAttribute)), now.lowercased() == want {
            return ActionResult(true, "\"\(now)\" is selected already")
        }
        guard Self.press(el) != .no else { return ActionResult(false, "no options here: this can't be opened") }
        // The menu hangs off the control or off the app, and can take a moment.
        let app = AXUIElementCreateApplication(AX.pid(el))
        var items: [(name: String, el: AXUIElement)] = []
        let opened = Self.wait(1) {
            let menus = (AX.elements(el, kAXChildrenAttribute) + AX.elements(app, kAXChildrenAttribute)).filter { AX.string($0, kAXRoleAttribute) == "AXMenu" }
            items = menus.flatMap { AX.elements($0, kAXChildrenAttribute) }.map { (AXScraper.Walker.ask($0).name, $0) }.filter { !$0.name.isEmpty }
            return !items.isEmpty
        }
        // Escape only for a menu: without one it would close the dialog this is in.
        guard opened else { return ActionResult(false, "pressed it, but it opened no menu: look at the new screen for \"\(option)\"") }
        guard let item = items.first(where: { $0.name.lowercased() == want }) ?? items.first(where: { $0.name.lowercased().contains(want) }) else {
            try Input.combo("Escape")
            return ActionResult(false, "no option \"\(option)\"; options: \(items.prefix(12).map(\.name).joined(separator: ", "))")
        }
        if (AX.attr(item.el, kAXEnabledAttribute) as? NSNumber)?.boolValue == false {
            try Input.combo("Escape")
            return ActionResult(false, "\"\(item.name)\" is greyed out and can't be chosen now")
        }
        return Self.chosen(item.name, accepted: Self.press(item.el) != .no, shows: shown(el, after: item.name))
    }

    // MARK: - Menu bar search

    public struct MenuEntry { public let path: [String]; public let el: AXUIElement; public let enabled: Bool }

    public func menuEntries(pid: pid_t) -> [MenuEntry] {
        let appEl = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(appEl, 0.5)
        guard let bar = AX.element(appEl, kAXMenuBarAttribute) else { return [] }
        var out: [MenuEntry] = []
        func visit(_ el: AXUIElement, path: [String], depth: Int) {
            guard depth < 5, out.count < 3000 else { return }
            for menu in AX.elements(el, kAXChildrenAttribute) {
                for item in AX.elements(menu, kAXChildrenAttribute) {
                    let m = AX.multi(item, [kAXTitleAttribute, kAXEnabledAttribute, kAXChildrenAttribute])
                    let title = m[kAXTitleAttribute] as? String ?? ""
                    if title.isEmpty { continue }
                    let enabled = (m[kAXEnabledAttribute] as? NSNumber)?.boolValue ?? true
                    let kids = m[kAXChildrenAttribute] as? [AnyObject] ?? []
                    // Services items hand the selection to *other* apps (e.g. Xcode Instruments): never run them.
                    if title == "Services" { continue }
                    if kids.isEmpty { out.append(MenuEntry(path: path + [title], el: item, enabled: enabled)) }
                    else { visit(item, path: path + [title], depth: depth + 1) }
                }
            }
        }
        for top in AX.elements(bar, kAXChildrenAttribute) {
            let t = AX.string(top, kAXTitleAttribute) ?? ""
            if t == "Apple" { continue }
            visit(top, path: [t], depth: 0)
        }
        return out
    }

    /// How well a menu item matches the request, 0–100 (150: named with its menus). `path` is the menus above it, e.g. ["File"].
    static func score(_ query: String, _ title: String, path: [String] = []) -> Double {
        let norm: (String) -> String = { $0.lowercased().replacingOccurrences(of: "…", with: "").replacingOccurrences(of: "...", with: "")
            .trimmingCharacters(in: .whitespaces) }
        let q = norm(query), t = norm(title)
        let split = { (s: String) in s.split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init) }
        // The menus and the item, all spelled out ("Window Fill"): nothing else can be meant.
        if !path.isEmpty, split(norm((path + [title]).joined(separator: " "))) == split(q) { return 150 }
        // Menus of the user's own things (bookmarks, history, open windows): only when asked for by name,
        // never as a loose match ("View" must not pick the bookmark "Top Interview 150").
        let userContent = ["bookmarks", "history", "window", "favorites", "profiles", "people"]
        let top = norm(path.first ?? "")
        let penalty: Double = userContent.contains(top) && !split(q).contains(top) ? 40 : 0
        if q == t { return 100 - penalty }
        let qa = split(q), ta = split(t)
        // Whole words only: the request's words in order at the start of the item, or anywhere in it.
        let startsWithWords = !qa.isEmpty && ta.count >= qa.count && Array(ta.prefix(qa.count)) == qa
        if startsWithWords { return 80 - penalty }
        let containsWords = !qa.isEmpty && ta.count >= qa.count
            && (0...(ta.count - qa.count)).contains { Array(ta[$0..<($0 + qa.count)]) == qa }
        if containsWords { return 60 - penalty }
        // Word match: most of the request's words must appear in the item or the menus above it
        // ("open file" -> File > Open…), with at least one in the item itself.
        let qw = Set(qa), tw = Set(ta), pw = Set(split(norm(path.joined(separator: " "))))
        guard !qw.isEmpty, !qw.isDisjoint(with: tw) else { return 0 }
        let covered = Double(qw.filter { tw.contains($0) || pw.contains($0) }.count) / Double(qw.count)
        guard covered >= 0.6 else { return 0 }
        let extra = Double(tw.subtracting(qw).count)  // prefer items without unrelated words
        return 50 * covered - min(extra, 5) - penalty
    }

    /// The request names a whole menu ("View"): list what is in it instead of guessing an item.
    static func menuListing(_ query: String, _ paths: [[String]]) -> String? {
        let q = query.lowercased().trimmingCharacters(in: .whitespaces)
        let inMenu = paths.filter { ($0.first ?? "").lowercased() == q }
        guard !inMenu.isEmpty else { return nil }
        let names = inMenu.prefix(40).map { $0.dropFirst().joined(separator: " > ") }
        return "\"\(inMenu[0][0])\" is a menu, not an item. Its items: " + names.joined(separator: "; ")
            + (inMenu.count > 40 ? "; …" : "") + ". Use menu_search with one of these"
    }

    /// The item that fits best; of equals the first (an app's own items come before its open windows).
    static func bestItem(_ query: String, _ items: [(path: [String], enabled: Bool)]) -> Int? {
        var best: (index: Int, score: Double)?
        for (i, item) in items.enumerated() {
            let s = score(query, item.path.last ?? "", path: Array(item.path.dropLast())) + (item.enabled ? 0 : -30)
            if s >= 25, s > best?.score ?? 0 { best = (i, s) }
        }
        return best?.index
    }

    /// The item found does something that needs a yes ("Move to Trash") which the words looked for ("Move to") don't say.
    static func unsaid(_ query: String, item: String, risky: [String]) -> Bool {
        let has = { (s: String, word: String) in
            s.range(of: "\\b\(NSRegularExpression.escapedPattern(for: word))\\b", options: [.regularExpression, .caseInsensitive]) != nil }
        return risky.contains { has(item, $0) } && !risky.contains { has(query, $0) }
    }

    func menuSearch(_ query: String, pid: pid_t?, risky: [String] = []) -> ActionResult {
        guard let pid else { return ActionResult(false, "no app") }
        let entries = menuEntries(pid: pid)
        if let listing = Self.menuListing(query, entries.map(\.path)) { return ActionResult(false, listing) }
        guard let best = Self.bestItem(query, entries.map { ($0.path, $0.enabled) }).map({ entries[$0] }) else {
            return ActionResult(false, "no menu item matches \"\(query)\"")
        }
        if !best.enabled { return ActionResult(false, "menu item \(best.path.joined(separator: " > ")) is disabled") }
        if Self.unsaid(query, item: best.path.last ?? "", risky: risky) {
            return ActionResult(false, "not chosen: that finds \"\(best.path.joined(separator: " > "))\". If that is meant, use its full name")
        }
        activateTarget(pid)
        let pressed = Self.press(best.el)
        return ActionResult(pressed != .no, "\(pressed != .no ? "chose" : "could not choose") \(best.path.joined(separator: " > "))"
                            + (pressed == .late ? Self.late : ""))
    }

    // MARK: - Apps, selection

    func openApp(_ query: String) -> ActionResult {
        guard let url = Self.findApp(query) else { return ActionResult(false, "no app named \(query)") }
        let name = url.deletingPathExtension().lastPathComponent
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = [url.path]
        try? p.run()
        p.waitUntilExit()
        guard p.terminationStatus == 0 else { return ActionResult(false, "could not open \(name)") }
        let isIt = { (a: NSRunningApplication) in a.bundleURL?.standardizedFileURL == url.standardizedFileURL }
        let inFront = Self.wait(3) { NSWorkspace.shared.frontmostApplication.map(isIt) ?? false }
        usleep(300_000)
        let app = NSWorkspace.shared.runningApplications.first(where: isIt)
        return ActionResult(true, "opened \(name)" + (inFront ? "" : "; it is still starting and not in front yet"), launched: app?.processIdentifier)
    }

    /// "Chrome" → Google Chrome.app, "word" → Microsoft Word.app (not Passwords), "vscode" → Visual Studio Code.app.
    static func findApp(_ query: String) -> URL? {
        let wanted = query.lowercased().replacingOccurrences(of: ".app", with: "").trimmingCharacters(in: .whitespaces)
        let fm = FileManager.default
        let dirs = ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
                    NSHomeDirectory() + "/Applications"]
        var apps: [URL] = []
        for d in dirs {
            for n in (try? fm.contentsOfDirectory(atPath: d)) ?? [] where n.hasSuffix(".app") {
                apps.append(URL(fileURLWithPath: d).appendingPathComponent(n))
            }
        }
        // An app with a Dock icon can be anywhere: Finder is in none of these folders.
        apps += NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }.compactMap(\.bundleURL)
        let name = { (u: URL) in u.deletingPathExtension().lastPathComponent.lowercased() }
        if let exact = apps.first(where: { name($0) == wanted }) { return exact }
        let words = wanted.split(separator: " ").map(String.init)
        guard !words.isEmpty else { return nil }
        let parts = { (u: URL) in name(u).split(separator: " ").map(String.init) }
        // The first words by their initials: "vs code".
        let short = { (u: URL) in
            (1..<max(parts(u).count, 1)).contains { n in
                parts(u).prefix(n).compactMap(\.first).map(String.init).joined() + parts(u).dropFirst(n).joined() == words.joined()
            }
        }
        let shortest = { (fits: (URL) -> Bool) in apps.filter(fits).min { name($0).count < name($1).count } }
        return shortest { u in words.allSatisfy(parts(u).contains) } ?? shortest(short)
            ?? shortest { u in words.allSatisfy { name(u).contains($0) } }
    }

    public static func focusedElement() -> AXUIElement? {
        let sys = AXUIElementCreateSystemWide()
        return AX.element(sys, kAXFocusedUIElementAttribute)
    }

    public static func selection() -> String {
        guard let el = focusedElement() else { return "" }
        return AX.string(el, kAXSelectedTextAttribute) ?? ""
    }

    /// Dictation: write text where the cursor is, in whatever app is in front.
    public static func insert(_ text: String, terminal: Bool) -> ActionResult {
        let el = focusedElement()
        if IsSecureEventInputEnabled() || el.flatMap({ AX.string($0, kAXSubroleAttribute) }) == kAXSecureTextFieldSubrole {
            return ActionResult(false, "Not in a password field")
        }
        // Shift and Option were just held to talk: wait until they're up, or they'd join the paste.
        for _ in 0..<40 where !CGEventSource.flagsState(.combinedSessionState).isDisjoint(with: [.maskShift, .maskAlternate]) {
            usleep(25_000)
        }
        if let el, !takesText(AX.string(el, kAXRoleAttribute) ?? "", editable: AX.isSettable(el, kAXValueAttribute)) {
            copy(text)
            return ActionResult(false, "No text field here. Copied: click where it goes and press ⌘V")
        }
        var out = text
        if terminal { out = out.replacingOccurrences(of: "\n", with: " ") }   // a line break would run it
        if let el, let v = AX.string(el, kAXValueAttribute), let r = AX.attr(el, kAXSelectedTextRangeAttribute),
           CFGetTypeID(r) == AXValueGetTypeID() {
            var range = CFRange()
            if AXValueGetValue(r as! AXValue, .cfRange, &range) { out = spaced(out, after: v as NSString, at: range.location) }
        }
        return replaceSelection(out)
    }

    /// Could typing go somewhere, with the focus on this? Unknown kinds may (many apps say little);
    /// a web page only when the page itself is being edited (a mail being written).
    static func takesText(_ role: String, editable: Bool) -> Bool {
        role == "AXWebArea" ? editable
            : !["AXWindow", "AXApplication", "AXButton", "AXList", "AXOutline", "AXTable", "AXRow", "AXLink", "AXImage",
                "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXSlider", "AXToolbar", "AXTabGroup"].contains(role)
    }

    public static func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    /// A space first when it would otherwise stick to the word before the cursor.
    static func spaced(_ text: String, after value: NSString, at i: Int) -> String {
        guard i > 0, i <= value.length, let c = text.first, c.isLetter || c.isNumber else { return text }
        let before = value.substring(with: NSRange(location: i - 1, length: 1))
        return before.rangeOfCharacter(from: CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "([{\"'/@#“‘-"))) == nil
            ? " " + text : text
    }

    public static func replaceSelection(_ text: String) -> ActionResult {
        let el = focusedElement()
        let before = el.flatMap { AX.string($0, kAXValueAttribute) }
        if let el, AX.isSettable(el, kAXSelectedTextAttribute) {
            if AX.set(el, kAXSelectedTextAttribute, text as CFString) == .success,
               wait(0.3, { AX.string(el, kAXValueAttribute) != before }) {   // some apps apply it a moment later
                return ActionResult(true, "replaced selection")
            }
        }
        Input.paste(text)
        let changed = el != nil && before != nil && wait(0.5, { AX.string(el!, kAXValueAttribute) != before })
        return ActionResult(true, changed ? "pasted replacement" : "pasted it, but couldn't confirm that the text changed")
    }
}
