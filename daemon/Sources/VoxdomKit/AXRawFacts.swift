import AppKit
import ApplicationServices

/// Raw accessibility facts added to the screen text, the same way for every app: what an
/// element can do (its AX actions), its subrole, tooltip and developer identifier, and the
/// app's menu shortcuts. Nothing here interprets labels or knows about specific apps.
extension AXScraper {
    /// Action lookups per snapshot (one call to the app each).
    static let maxActionChecks = 300   // new (uncached) lookups per read

    /// Roles for which "press" is what the role already says.
    static let pressImplied: Set<String> = ["AXButton", "AXLink", "AXMenuItem", "AXMenuBarItem", "AXCheckBox",
                                            "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXDisclosureTriangle",
                                            "AXDockItem"]
    /// Subroles already spelled out by the short role name, or the default for their role.
    static let quietSubroles: Set<String> = ["AXTableRow", "AXOutlineRow", "AXUnknown", "AXTabButton", "AXSwitch",
                                             "AXSearchField", "AXSecureTextField", ""]

    /// "AXConfirm" -> "confirm"; a custom action ("Name:Reply\nTarget:...") -> "Reply".
    static func actionLabel(_ raw: String) -> String? {
        if raw == "AXScrollToVisible" { return nil }   // every element can be scrolled to
        if raw.hasPrefix("Name:") {
            let name = raw.dropFirst(5).split(separator: "\n", maxSplits: 1).first.map(String.init) ?? ""
            return name.isEmpty ? nil : "\"\(name.clipped(30))\""
        }
        return raw.hasPrefix("AX") ? String(raw.dropFirst(2)).lowercased() : raw.lowercased()
    }

    /// Actions that make an element do something (a context menu alone doesn't: browsers give it to everything).
    static func isActionable(_ raw: [String]) -> Bool {
        raw.contains { a in
            ["AXPress", "AXConfirm", "AXIncrement", "AXDecrement", "AXPick"].contains(a) || a.hasPrefix("Name:")
        }
    }

    /// Time a read may spend asking whether table cells can be edited or pressed.
    static let maxCellSeconds: TimeInterval = 0.2

    /// A field that can't be edited may still say it can be confirmed: that does nothing.
    static func isOnlyText(editable: Bool, actions: () -> [String]) -> Bool {
        !editable && !isActionable(actions().filter { $0 != "AXConfirm" })
    }

    /// Text the row's line leaves out: only a row with a title of its own isn't named by its cells.
    static func missing(_ text: String, from title: String) -> Bool { !text.isEmpty && !title.isEmpty && !title.contains(text) }

    /// What text is typed into, as macOS and as the screen name it.
    static let fieldRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"]
    static let textRoles: Set<String> = ["textfield", "textarea", "combobox", "searchfield", "passwordfield"]

    /// The number of the element with the focus: itself, or for a text field the listed field
    /// around it (a search field's inner editor).
    static func focusedId(_ f: AXUIElement, isField: Bool, in snap: AXSnapshot, parent: (AXUIElement) -> AXUIElement?) -> Int? {
        var el: AXUIElement? = f
        for hop in 0..<(isField ? 7 : 1) {
            guard let e = el else { return nil }
            if let id = snap.number(of: e), hop == 0 || textRoles.contains(snap.elements[id]?.role ?? "") { return id }
            el = parent(e)
        }
        return nil
    }

    /// A list to choose from (a dropdown's), not a page's bullet or definition list.
    static func isChoiceList(subrole: String) -> Bool { !["AXContentList", "AXDescriptionList", "AXDefinitionList"].contains(subrole) }

    /// A collection whose clickable groups are its rows (not a page's list: those are links and text).
    static func holdsItems(role: String, subrole: String) -> Bool {
        (role == "AXList" && isChoiceList(subrole: subrole)) || subrole == "AXOpaqueProviderGroup"
    }

    /// Something around many others that can be pressed only because it listens for all of them (apps
    /// made of web pages): a pane taller than half the window, not a row or a card.
    static func isPane(_ f: CGRect?, children: Int, in window: CGRect?) -> Bool {
        guard let f, let window, children > 0 else { return false }
        return f.height > max(200, window.height / 2)
    }

    /// The columns of three or more boxes of one width and about one height, each below the last.
    static func stacks(_ boxes: [(id: Int, box: [Double])]) -> [[Int]] {
        Dictionary(grouping: boxes) { "\(Int($0.box[0] / 4)) \(Int($0.box[2] / 4))" }.values.compactMap { column in
            let c = column.sorted { $0.box[1] < $1.box[1] }, heights = c.map(\.box[3])
            guard c.count >= 3, heights.max()! <= min(200, 3 * heights.min()!),
                  zip(c, c.dropFirst()).allSatisfy({ $1.box[1] >= $0.box[1] + $0.box[3] - 4 }) else { return nil }
            return c.map(\.id)
        }
    }

    /// Which of many things below each other are in sight or close to it, asking only a few where they
    /// are. Nil: they aren't in order, or all fit.
    static func inSight(_ count: Int, _ clip: CGRect, _ frame: (Int) -> CGRect?) -> [Int]? {
        guard count > 10, let top = frame(1), let bottom = frame(count - 2), bottom.minY - top.minY > clip.height * 2 else { return nil }
        var inOrder = true
        func first(_ fits: (CGRect) -> Bool) -> Int {
            var (lo, hi) = (1, count - 1)
            while lo < hi, inOrder {
                let mid = (lo + hi) / 2
                guard let f = frame(mid), f.minY >= top.minY, f.minY <= bottom.minY else { inOrder = false; break }
                if fits(f) { hi = mid } else { lo = mid + 1 }
            }
            return lo
        }
        let from = first { $0.maxY > clip.minY }, to = first { $0.minY >= clip.maxY }
        guard inOrder, from <= to else { return nil }
        // The ends too: a header that stays in place, a box at the bottom.
        return (0..<count).filter { $0 < 3 || $0 >= count - 3 || ($0 >= from - 3 && $0 < to + 3) }
    }

    /// Controls that have their label beside them when they have none themselves. Not a button: text next
    /// to an icon is usually what it is about, not what it does.
    static let labelled: Set<String> = ["AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXComboBox", "AXTextField", "AXTextArea",
                                        "AXSlider", "AXIncrementor", "AXColorWell", "AXDateField"]

    /// The text before it on its line, else over it (a field) or after it (a tick box).
    static func labelBeside(_ f: CGRect, _ role: String, _ texts: [(String, CGRect)]) -> String? {
        let onLine = texts.filter { abs($0.1.midY - f.midY) < max($0.1.height, f.height) / 2 }
        if let left = onLine.filter({ $0.1.maxX <= f.minX + 4 }).max(by: { $0.1.maxX < $1.1.maxX }) { return left.0 }
        if fieldRoles.contains(role) {
            return texts.first { f.minY - $0.1.maxY > -4 && f.minY - $0.1.maxY < 14 && abs($0.1.minX - f.minX) < 12 }?.0
        }
        guard ["AXCheckBox", "AXRadioButton"].contains(role) else { return nil }
        return onLine.first { $0.1.minX >= f.maxX - 4 && $0.1.minX - f.maxX < 20 }?.0
    }

    /// Controls with a number on a scale.
    static let rangeRoles: Set<String> = ["AXSlider", "AXIncrementor"]

    /// "30 (0 to 100)", or in the app's own words ("1 minute, 31 seconds").
    static func rangeText(_ el: AXUIElement, _ value: AnyObject?) -> String? {
        let m = AX.multi(el, [kAXValueDescriptionAttribute, kAXMinValueAttribute, kAXMaxValueAttribute])
        if let words = m[kAXValueDescriptionAttribute] as? String, !words.isEmpty { return words.clipped(60) }
        guard let v = value as? NSNumber else { return AX.valueText(value) }
        guard let lo = m[kAXMinValueAttribute] as? NSNumber, let hi = m[kAXMaxValueAttribute] as? NSNumber, hi.doubleValue > lo.doubleValue
        else { return plain(v.doubleValue) }
        return "\(plain(v.doubleValue)) (\(plain(lo.doubleValue)) to \(plain(hi.doubleValue)))"
    }

    static func plain(_ v: Double) -> String { v == v.rounded() && abs(v) < 1e15 ? String(Int(v)) : String(format: "%.2f", v) }

    static func shortRole(_ role: String) -> String {
        if let s = interactive[role] { return s }
        return role.hasPrefix("AX") ? String(role.dropFirst(2)).lowercased() : role.lowercased()
    }

    static func cleanIdentifier(_ id: String) -> String? {
        let t = id.trimmingCharacters(in: .whitespaces)
        if t.isEmpty || t.hasPrefix("_NS:") || t.contains("0x") || t.count > 60 { return nil }
        if t.allSatisfy({ $0.isNumber || $0 == "-" || $0 == ":" }) { return nil }   // generated numbers
        return t
    }

    static func addRawFacts(_ info: inout AXElementInfo, _ n: Node, actions raw: [String], label: String) {
        var acts = raw.compactMap(actionLabel)
        if pressImplied.contains(n.role) { acts.removeAll { $0 == "press" } }
        var seen = Set<String>()
        acts = acts.filter { seen.insert($0).inserted }
        info.actions = acts.isEmpty ? nil : acts
        info.subrole = quietSubroles.contains(n.subrole) ? nil : n.subrole
        let help = n.help.trimmingCharacters(in: .whitespacesAndNewlines)
        if !help.isEmpty, help != label, help != n.name { info.help = help.clipped(80) }
        info.identifier = cleanIdentifier(n.identifier)
    }

    /// Actions shared by nearly every element (a browser gives "showmenu" to all of them) are
    /// listed once instead of on every line.
    static func commonActions(_ elements: [AXElementInfo]) -> [String] {
        guard elements.count >= 10 else { return [] }
        var counts: [String: Int] = [:]
        for e in elements { for a in e.actions ?? [] { counts[a, default: 0] += 1 } }
        return counts.filter { Double($0.value) >= 0.8 * Double(elements.count) }.keys.sorted()
    }

    // MARK: - Menu shortcuts

    /// Keyboard shortcuts of the app's enabled menu items, in the key tool's syntax
    /// ("New Message Meta+N"). Read from the menu bar; cached per app for a minute.
    func menuShortcuts(_ appEl: AXUIElement, pid: pid_t) -> [String] {
        if let c = shortcutCache[pid], Date().timeIntervalSince(c.0) < 60 { return c.1 }
        var out: [String] = []
        let deadline = Date().addingTimeInterval(0.35)
        if let bar = AX.element(appEl, kAXMenuBarAttribute) {
            for top in AX.elements(bar, kAXChildrenAttribute).dropFirst() {   // skip the Apple menu
                for menu in AX.elements(top, kAXChildrenAttribute) {
                    collectShortcuts(menu, depth: 0, into: &out, deadline: deadline)
                }
                if out.count >= 80 || Date() > deadline { break }
            }
        }
        shortcutCache[pid] = (Date(), out)
        return out
    }

    /// All of them, for checking what a key press would do (the screen shows the model up to 80).
    /// Disabled ones too: Mail's Send is only enabled once a draft is open.
    public func allShortcuts(pid: pid_t) -> [String] {
        if let c = allShortcutCache[pid], Date().timeIntervalSince(c.0) < 60 { return c.1 }
        var out: [String] = []
        let deadline = Date().addingTimeInterval(1.5)
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.25)
        if let bar = AX.element(app, kAXMenuBarAttribute) {
            for menu in AX.elements(bar, kAXChildrenAttribute).dropFirst().flatMap({ AX.elements($0, kAXChildrenAttribute) }) {
                collectShortcuts(menu, depth: 0, into: &out, deadline: deadline, limit: 1000, disabledToo: true)
            }
        }
        if Date() < deadline { allShortcutCache[pid] = (Date(), out) }
        return out
    }

    private func collectShortcuts(_ menu: AXUIElement, depth: Int, into out: inout [String], deadline: Date,
                                  limit: Int = 80, disabledToo: Bool = false) {
        for item in AX.elements(menu, kAXChildrenAttribute) {
            if out.count >= limit || Date() > deadline { return }
            let m = AX.multi(item, [kAXTitleAttribute, kAXEnabledAttribute, kAXMenuItemCmdCharAttribute,
                                    kAXMenuItemCmdModifiersAttribute, kAXMenuItemCmdGlyphAttribute, kAXChildrenAttribute])
            let title = (m[kAXTitleAttribute] as? String ?? "").trimmingCharacters(in: .whitespaces)
            let enabled = (m[kAXEnabledAttribute] as? NSNumber)?.boolValue ?? true
            if depth < 1, let subs = m[kAXChildrenAttribute] as? [AXUIElement], !subs.isEmpty {
                for sub in subs {
                    collectShortcuts(sub, depth: depth + 1, into: &out, deadline: deadline, limit: limit, disabledToo: disabledToo)
                }
                continue
            }
            guard enabled || disabledToo, !title.isEmpty,
                  let key = Self.shortcut(char: m[kAXMenuItemCmdCharAttribute] as? String,
                                          glyph: (m[kAXMenuItemCmdGlyphAttribute] as? NSNumber)?.intValue,
                                          modifiers: (m[kAXMenuItemCmdModifiersAttribute] as? NSNumber)?.intValue ?? 0)
            else { continue }
            out.append("\(title.clipped(40)) \(key)")
        }
    }

    /// Menu shortcut -> "Meta+Shift+N". Modifier bits: 1 Shift, 2 Option, 4 Control, 8 no Command.
    static func shortcut(char: String?, glyph: Int?, modifiers: Int) -> String? {
        let glyphs = [2: "Tab", 9: "Space", 10: "Delete", 11: "Enter", 23: "Backspace", 27: "Escape",
                      100: "Left", 101: "Right", 104: "Up", 106: "Down"]
        var key: String
        if let c = char?.trimmingCharacters(in: .whitespaces), !c.isEmpty, c.unicodeScalars.allSatisfy({ $0.value >= 32 && $0.value < 0xF700 }) {
            key = c.uppercased()
        } else if let g = glyph, let name = glyphs[g] {
            key = name
        } else {
            return nil
        }
        var parts: [String] = []
        if modifiers & 4 != 0 { parts.append("Ctrl") }
        if modifiers & 2 != 0 { parts.append("Alt") }
        if modifiers & 1 != 0 { parts.append("Shift") }
        if modifiers & 8 == 0 { parts.insert("Meta", at: 0) }
        if parts.isEmpty { return nil }   // a bare key isn't a menu shortcut
        parts.append(key)
        return parts.joined(separator: "+")
    }
}
