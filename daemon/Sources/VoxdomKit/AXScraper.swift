import AppKit
import ApplicationServices

/// One actionable element in a native snapshot. Mirrors the Python `Element`.
public struct AXElementInfo: Codable {
    public let id: Int
    public let role: String
    public var name: String
    public var value: String?
    public var states: [String]
    public var context: String?
    public var bounds: [Double]?
    public var sensitive: Bool
    public var options: [String]?
    /// Raw accessibility facts, shown as-is: what the element can do beyond a click, its macOS
    /// subrole (AXCloseButton, AXSearchField...), tooltip and developer identifier.
    public var subrole: String? = nil
    public var actions: [String]? = nil
    public var help: String? = nil
    public var identifier: String? = nil
}

public final class AXSnapshot {
    public let pid: pid_t
    public let app: String
    public let window: String
    public var url = ""   // the web page shown in the window, if any
    public var lines: [String] = []
    public var elements: [Int: AXElementInfo] = [:]
    public var refs: [Int: AXUIElement] = [:]
    public var nodeCount = 0
    public var ms: Double = 0
    /// Where a read's time went (ms), for the trace log: shortcuts, action lookups, the rest.
    public var timings: [String: Double] = [:]

    init(pid: pid_t, app: String, window: String) {
        self.pid = pid; self.app = app; self.window = window
    }

    public var text: String { lines.joined(separator: "\n") }

    public func json() -> [String: Any] {
        let enc = JSONEncoder()
        var els: [String: Any] = [:]
        for (k, v) in elements {
            if let d = try? enc.encode(v), let o = try? JSONSerialization.jsonObject(with: d) { els[String(k)] = o }
        }
        return ["pid": Int(pid), "app": app, "window": window, "url": url, "lines": lines, "elements": els,
                "nodes": nodeCount, "ms": ms, "timings": timings]
    }
}

/// Walks an app's accessibility tree and produces the compact numbered format
/// the model reads (same conventions as the browser serializer).
public final class AXScraper {
    public var maxNodes = 4000
    public var maxDepth = 40
    public var timeBudget: TimeInterval = 0.8
    public var maxElements = 150
    public var maxTextLines = 60
    public private(set) var last: AXSnapshot?
    var shortcutCache: [pid_t: (Date, [String])] = [:]
    var allShortcutCache: [pid_t: (Date, [String])] = [:]
    /// Each element's AX action list, remembered between reads of the same app: asking the app
    /// costs one call per element (1-2 s on big screens) and the list doesn't change. Values,
    /// focus and states are still read fresh every time. Reset on app switch and every 30 s.
    var actionCache: [Int: [(AXUIElement, [String])]] = [:]
    var actionCachePid: pid_t = 0
    var actionCacheStart = Date()

    static let attrs = [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
                        kAXValueAttribute, kAXHelpAttribute, kAXEnabledAttribute, kAXFocusedAttribute,
                        kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute, kAXPlaceholderValueAttribute,
                        kAXSelectedAttribute, "AXExpanded", kAXRoleDescriptionAttribute, kAXIdentifierAttribute] as [String]

    static let interactive: [String: String] = [
        "AXButton": "button", "AXCheckBox": "checkbox", "AXRadioButton": "radio", "AXPopUpButton": "popup",
        "AXMenuButton": "menubutton", "AXComboBox": "combobox", "AXTextField": "textfield",
        "AXTextArea": "textarea", "AXLink": "link", "AXMenuItem": "menuitem", "AXMenuBarItem": "menu",
        "AXSlider": "slider", "AXIncrementor": "stepper", "AXDisclosureTriangle": "disclosure",
        "AXColorWell": "colorwell", "AXDateField": "datefield", "AXRow": "row", "AXDockItem": "dockitem",
        "AXCell": "cell",
    ]
    static let sections: [String: String] = [
        "AXSheet": "sheet", "AXToolbar": "toolbar", "AXTabGroup": "tabs", "AXPopover": "popover",
        "AXMenu": "menu", "AXTable": "table", "AXOutline": "outline", "AXList": "list",
        "AXBrowser": "browser", "AXWebArea": "webpage", "AXSplitGroup": "", "AXGroup": "",
    ]
    static let contextRoles: Set<String> = ["AXRow", "AXCell", "AXGroup", "AXSheet", "AXTabGroup", "AXList"]
    static let skipRoles: Set<String> = ["AXScrollBar", "AXSplitter", "AXGrowArea", "AXRuler", "AXValueIndicator",
                                         "AXMatte", "AXLayoutItem", "AXUnknown"]

    public init() {}

    // MARK: - Snapshot

    /// Apps we have already asked to build their accessibility tree (Electron/Chromium).
    var enhanced: Set<pid_t> = []

    /// The page the browser extension is reading: its web area is left out here, so what remains is
    /// the browser's own window (tabs, address bar, menus, pop-ups).
    var skipPage: (url: String, title: String)?

    public func snapshot(pid requested: pid_t? = nil, skipPage: (url: String, title: String)? = nil) throws -> AXSnapshot {
        self.skipPage = skipPage
        let snap = try scrape(pid: requested)
        // The first time an Electron app (VS Code, Spotify, Slack...) is asked for its tree it
        // builds it asynchronously and the first read comes back nearly empty: wait and read again.
        if !enhanced.contains(snap.pid) {
            enhanced.insert(snap.pid)
            if snap.elements.count < 5 {
                usleep(600_000)
                return try scrape(pid: snap.pid)
            }
        }
        return snap
    }

    func scrape(pid requested: pid_t?) throws -> AXSnapshot {
        let start = Date()
        guard let front = requested.flatMap({ FrontApp.of(pid: $0) }) ?? FrontApp.current() else {
            throw VoxdomError.noFrontApp
        }
        let appEl = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(appEl, 0.25)
        Self.enableEnhancedUI(appEl, bundle: front.bundle, pid: front.pid)

        let window = AX.element(appEl, kAXFocusedWindowAttribute) ?? AX.element(appEl, kAXMainWindowAttribute)
            ?? AX.elements(appEl, kAXWindowsAttribute).first
        let winTitle = window.flatMap { AX.string($0, kAXTitleAttribute) } ?? ""
        let snap = AXSnapshot(pid: front.pid, app: front.name, window: winTitle)
        if actionCachePid != front.pid || Date().timeIntervalSince(actionCacheStart) > 30 {
            actionCache = [:]; actionCachePid = front.pid; actionCacheStart = Date()
        }
        var w = Walker(scraper: self, snap: snap, deadline: start.addingTimeInterval(timeBudget))

        var header = ["App: \(front.name) | Window: \"\(winTitle.clipped(80))\""]
        let menus = Self.menuTitles(appEl)
        if !menus.isEmpty { header.append("Menus: " + menus.joined(separator: ", ")) }
        let t0 = Date()
        let shortcuts = menuShortcuts(appEl, pid: front.pid)
        snap.timings["shortcuts_ms"] = Date().timeIntervalSince(t0) * 1000
        if !shortcuts.isEmpty { header.append("Shortcuts: " + shortcuts.joined(separator: " · ")) }

        // Dialogs from background system processes (location / permission / password prompts,
        // "Open with…"): they belong to another process, so reading only the front app missed them.
        for (dpid, dname) in Self.systemDialogOwners(excluding: front.pid) {
            let dapp = AXUIElementCreateApplication(dpid)
            AXUIElementSetMessagingTimeout(dapp, 0.25)
            for win in AX.elements(dapp, kAXWindowsAttribute).prefix(2) {
                w.flush(0)
                let title = AX.string(win, kAXTitleAttribute) ?? ""
                w.lines.append("system dialog from \(dname)" + (title.isEmpty ? "" : " \"\(title.clipped(60))\"") + " (on top of everything):")
                w.systemDialog = true
                w.walk(win, depth: 0, indent: 1, clip: nil, inWidget: false, ctx: [])
                w.systemDialog = false
                w.flush(0)
            }
        }

        // Open context menus / popovers attached to the app.
        for child in AX.elements(appEl, kAXChildrenAttribute) {
            if AX.string(child, kAXRoleAttribute) == "AXMenu" { w.walk(child, depth: 0, indent: 0, clip: nil, inWidget: false, ctx: []) }
        }
        if let window {
            let wf = AX.frame(window)
            w.walk(window, depth: 0, indent: 0, clip: wf, inWidget: false, ctx: [])
        } else {
            header.append("(no window)")
        }
        w.flush(0)
        w.otherWindows(AX.elements(appEl, kAXWindowsAttribute), front: window)
        w.assignContexts()
        let common = AXScraper.commonActions(Array(snap.elements.values))
        if !common.isEmpty {
            for (id, var e) in snap.elements {
                e.actions = e.actions?.filter { !common.contains($0) }
                if e.actions?.isEmpty == true { e.actions = nil }
                snap.elements[id] = e
            }
            w.rerender()
            header.append("Every element also has actions: " + common.joined(separator: ","))
        }
        var lines = w.lines
        if let f = w.focusedId { header.append("Focused: [\(f)]") }
        if w.offscreen > 0 { lines.append("--- \(w.offscreen) more elements outside the visible area (scroll) ---") }
        if w.dropped > 0 { lines.append("--- \(w.dropped) more elements omitted (too many) ---") }
        if w.timedOut { lines.append("--- tree truncated (app was slow to respond) ---") }
        snap.lines = header + lines
        snap.ms = Date().timeIntervalSince(start) * 1000
        snap.timings["actions_ms"] = w.actionSeconds * 1000
        snap.timings["action_calls"] = Double(w.actionChecks)
        snap.timings["action_cached"] = Double(w.actionHits)
        snap.timings["nodes"] = Double(snap.nodeCount)
        snap.timings["total_ms"] = snap.ms
        last = snap
        return snap
    }

    /// Same address (ignoring the #part) or same title.
    static func samePage(_ url: String, _ title: String, _ page: (url: String, title: String)) -> Bool {
        let base = { (s: String) in String(s.prefix { $0 != "#" }) }
        return (!url.isEmpty && base(url) == base(page.url)) || (!title.isEmpty && title == page.title)
    }

    /// Background (non-dock) processes showing a dialog-sized window right now.
    static let notDialogs: Set<String> = ["Dock", "Window Server", "WindowServer", "SystemUIServer", "Control Center",
                                          "ControlCenter", "Notification Center", "NotificationCenter", "Spotlight",
                                          "TextInputMenuAgent", "Wallpaper", "WindowManager", "Window Manager",
                                          "loginwindow", "screencaptureui", "Voxdom", "voxdomd"]

    static func systemDialogOwners(excluding front: pid_t) -> [(pid_t, String)] {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return [] }
        let own = ProcessInfo.processInfo.processIdentifier
        var seen = Set<pid_t>(), out: [(pid_t, String)] = []
        for w in info {
            guard let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value, pid != front, pid != own,
                  !seen.contains(pid) else { continue }
            let name = w[kCGWindowOwnerName as String] as? String ?? ""
            let layer = (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
            guard !notDialogs.contains(name), layer >= 0, layer < 1000,
                  let b = w[kCGWindowBounds as String] as? [String: Any],
                  let bw = (b["Width"] as? NSNumber)?.doubleValue, let bh = (b["Height"] as? NSNumber)?.doubleValue,
                  bw >= 200, bh >= 80, bw < 1400, bh < 1000 else { continue }
            // Only background agents: regular apps' windows are reached by switching to them.
            guard let app = NSRunningApplication(processIdentifier: pid), app.activationPolicy != .regular else { continue }
            seen.insert(pid)
            out.append((pid, name))
        }
        return Array(out.prefix(2))
    }

    static func enableEnhancedUI(_ appEl: AXUIElement, bundle: String, pid: pid_t) {
        // Electron apps only build their tree when asked; Chromium needs AXEnhancedUserInterface.
        AX.set(appEl, "AXManualAccessibility", kCFBooleanTrue)
        let chromium = ["com.google.Chrome", "com.brave.Browser", "com.microsoft.edgemac", "company.thebrowser.Browser",
                        "com.vivaldi.Vivaldi", "org.chromium.Chromium", "com.operasoftware.Opera"]
        if chromium.contains(where: { bundle.hasPrefix($0) }) {
            AX.set(appEl, "AXEnhancedUserInterface", kCFBooleanTrue)
        }
    }

    static func menuTitles(_ appEl: AXUIElement) -> [String] {
        guard let bar = AX.element(appEl, kAXMenuBarAttribute) else { return [] }
        return AX.elements(bar, kAXChildrenAttribute).compactMap { AX.string($0, kAXTitleAttribute) }
            .filter { !$0.isEmpty && $0 != "Apple" }
    }

    // MARK: - Walker

    struct Node {
        let el: AXUIElement
        let role: String
        let subrole: String
        let name: String
        let value: AnyObject?
        let enabled: Bool
        let focused: Bool
        let selected: Bool
        let expanded: Bool?
        let frame: CGRect?
        let children: [AXUIElement]
        let placeholder: String?
        let roleDesc: String
        let help: String
        let identifier: String
    }

    struct Walker {
        let scraper: AXScraper
        let snap: AXSnapshot
        let deadline: Date
        var lines: [String] = []
        var textBuf: [String] = []
        var textLines = 0
        var focusedId: Int?
        var systemDialog = false   // walking a background process's dialog (permission prompts...)
        var offscreen = 0
        var dropped = 0
        var timedOut = false
        var pending: [(Int, AXUIElement?)] = []
        var actionChecks = 0
        var actionSeconds: TimeInterval = 0
        var actionHits = 0
        var inChoices = false   // inside a list to choose from (an open dropdown)
        var inItems = false     // inside a list whose items are plain groups (Messages' conversations)

        /// AXUIElementCopyActionNames costs one call to the app per element: cap how many.
        mutating func actionNames(_ el: AXUIElement) -> [String] {
            let key = Int(CFHash(el))
            if let hit = scraper.actionCache[key]?.first(where: { CFEqual($0.0, el) }) {
                actionHits += 1
                return hit.1
            }
            guard actionChecks < AXScraper.maxActionChecks else { return [] }
            actionChecks += 1
            let t = Date()
            let acts = AX.actions(el)
            actionSeconds += Date().timeIntervalSince(t)
            scraper.actionCache[key, default: []].append((el, acts))
            return acts
        }

        mutating func read(_ el: AXUIElement) -> Node {
            snap.nodeCount += 1
            let m = AX.multi(el, AXScraper.attrs)
            let role = m[kAXRoleAttribute] as? String ?? ""
            let title = (m[kAXTitleAttribute] as? String) ?? ""
            let desc = (m[kAXDescriptionAttribute] as? String) ?? ""
            let help = (m[kAXHelpAttribute] as? String) ?? ""
            let placeholder = m[kAXPlaceholderValueAttribute] as? String
            var name = !title.isEmpty ? title : (!desc.isEmpty ? desc : (placeholder ?? ""))
            if name.isEmpty && ["AXButton", "AXPopUpButton", "AXMenuButton"].contains(role) { name = help }
            var frame: CGRect?
            if let p = AX.point(m[kAXPositionAttribute]), let s = AX.size(m[kAXSizeAttribute]) {
                frame = CGRect(origin: p, size: s)
            }
            var children = (m[kAXChildrenAttribute] as? [AnyObject] ?? []).compactMap {
                CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil
            }
            if ["AXTable", "AXOutline", "AXList"].contains(role) {
                // Huge lists: only the rows the user can see.
                let visible = AX.elements(el, kAXVisibleRowsAttribute)
                if !visible.isEmpty {
                    let all = Set(AX.elements(el, kAXRowsAttribute))
                    let rest = children.filter { c in all.isEmpty ? AX.string(c, kAXRoleAttribute) != "AXRow" : !all.contains(c) }
                    offscreen += max(0, (all.isEmpty ? children.count - rest.count : all.count) - visible.count)
                    children = rest + visible
                }
            }
            return Node(el: el, role: role, subrole: m[kAXSubroleAttribute] as? String ?? "", name: name,
                        value: m[kAXValueAttribute], enabled: (m[kAXEnabledAttribute] as? NSNumber)?.boolValue ?? true,
                        focused: (m[kAXFocusedAttribute] as? NSNumber)?.boolValue ?? false,
                        selected: (m[kAXSelectedAttribute] as? NSNumber)?.boolValue ?? false,
                        expanded: (m["AXExpanded"] as? NSNumber)?.boolValue, frame: frame, children: children,
                        placeholder: placeholder, roleDesc: m[kAXRoleDescriptionAttribute] as? String ?? "",
                        help: help, identifier: m[kAXIdentifierAttribute] as? String ?? "")
        }

        mutating func flush(_ indent: Int) {
            guard !textBuf.isEmpty else { return }
            let t = textBuf.joined(separator: " ").clipped(100)
            textBuf.removeAll()
            guard !t.isEmpty, textLines < scraper.maxTextLines else { return }
            if let prev = lines.last?.trimmingCharacters(in: .whitespaces), prev == t || prev.hasSuffix("\"\(t)\"") { return }
            lines.append(String(repeating: "  ", count: indent) + t)
            textLines += 1
        }

        func visible(_ f: CGRect?, _ clip: CGRect?) -> Bool? {
            guard let f else { return nil }
            if f.width <= 0 || f.height <= 0 { return false }
            guard let clip else { return true }
            return f.intersects(clip)
        }

        mutating func walk(_ el: AXUIElement, depth: Int, indent: Int, clip: CGRect?, inWidget: Bool, ctx: [AXUIElement]) {
            if depth > scraper.maxDepth || snap.nodeCount >= scraper.maxNodes { return }
            if Date() > deadline { timedOut = true; return }
            let n = read(el)
            if AXScraper.skipRoles.contains(n.role) { return }
            let vis = visible(n.frame, clip)

            if n.role == "AXWebArea" {
                let url = AX.valueText(AX.attr(el, kAXURLAttribute)) ?? ""
                // The first is the page itself; those inside it are its frames.
                if snap.url.isEmpty, !systemDialog, vis != false, url.hasPrefix("http") { snap.url = url }
                if let page = scraper.skipPage, AXScraper.samePage(url, n.name, page) { return }
            }

            // A dropdown's options come as plain text in Chromium browsers, with only "press" to tell
            // them apart. (Not all text: anything inside a clickable area says it can be pressed.)
            if n.role == "AXStaticText", inChoices, vis == false { offscreen += 1; return }
            let isChoice = n.role == "AXStaticText" && inChoices && vis == true && AXScraper.isActionable(actionNames(el))
            if n.role == "AXStaticText", !isChoice {
                if !inWidget, vis != false, let s = AX.valueText(n.value) ?? (n.name.isEmpty ? nil : n.name), !s.isEmpty {
                    textBuf.append(s)
                }
                return
            }
            if n.role == "AXHeading" {
                flush(indent)
                let t = n.name.isEmpty ? firstText(n.children) : n.name
                if vis != false, !t.isEmpty { lines.append(String(repeating: "  ", count: indent) + "## " + t.clipped(100)) }
                for c in n.children { walk(c, depth: depth + 1, indent: indent, clip: clip, inWidget: true, ctx: ctx) }
                return
            }
            let maybe = isChoice || ((n.role == "AXGroup" || n.role == "AXImage") && !inWidget && vis == true)
            let rawActs = maybe ? actionNames(el) : []
            if maybe, AXScraper.isActionable(rawActs) {
                // Not a control by role, but it does something (a clickable group, an image with a
                // menu, an option in a list): number it like any control.
                flush(indent)
                guard snap.elements.count < scraper.maxElements else { dropped += 1; return }
                let id = snap.elements.count + 1
                var label = n.name.isEmpty ? (n.role == "AXStaticText" ? (AX.valueText(n.value) ?? "") : firstText(n.children)) : n.name
                if label.isEmpty { label = n.help }
                if label.isEmpty { label = otherLabel(n) }
                var states: [String] = []
                if n.focused { states.append("focused"); focusedId = id }
                if !n.enabled { states.append("disabled") }
                if n.selected { states.append("selected") }
                if let e = n.expanded { states.append(e ? "expanded" : "collapsed") }
                var info = AXElementInfo(id: id, role: isChoice ? "option" : inItems && !label.isEmpty ? "row" : AXScraper.shortRole(n.role), name: label.clipped(80), value: nil,
                                         states: states, context: nil,
                                         bounds: n.frame.map { [$0.minX, $0.minY, $0.width, $0.height] },
                                         sensitive: false, options: nil)
                AXScraper.addRawFacts(&info, n, actions: rawActs, label: label)
                snap.elements[id] = info
                snap.refs[id] = el
                pending.append((id, ctx.last))
                lines.append(String(repeating: "  ", count: indent) + Self.fmt(info))
                if isChoice { return }
                let outer = (inChoices, inItems)
                (inChoices, inItems) = (false, false)   // text inside a control is its label, not an option
                defer { (inChoices, inItems) = outer }
                for c in n.children { walk(c, depth: depth + 1, indent: indent + 1, clip: clip, inWidget: true, ctx: ctx + [el]) }
                flush(indent + 1)
                return
            }
            if n.role == "AXImage" {
                if vis == true, !inWidget, !n.name.isEmpty {
                    flush(indent)
                    lines.append(String(repeating: "  ", count: indent) + "image \"\(n.name.clipped(60))\"")
                }
                return
            }

            if var short = AXScraper.interactive[n.role] {
                if vis == false { offscreen += 1; return }
                // Cells and rows are only interesting when they are selectable containers of text.
                if n.role == "AXCell" && !n.children.isEmpty {
                    for c in n.children { walk(c, depth: depth + 1, indent: indent, clip: clip, inWidget: inWidget, ctx: ctx) }
                    return
                }
                if n.role == "AXRadioButton", n.subrole == "AXTabButton" { short = "tab" }
                if n.role == "AXCheckBox", n.subrole == "AXSwitch" { short = "switch" }
                if n.role == "AXTextField", n.subrole == "AXSearchField" { short = "searchfield" }
                let secure = n.subrole == "AXSecureTextField"
                if secure { short = "passwordfield" }
                var label = n.name
                if n.role == "AXRow" || label.isEmpty { label = label.isEmpty ? (n.role == "AXRow" ? Self.rowText(n.children) : firstText(n.children)) : label }
                if label.isEmpty { label = otherLabel(n) }
                if n.role == "AXRow" && label.isEmpty {
                    for c in n.children { walk(c, depth: depth + 1, indent: indent, clip: clip, inWidget: inWidget, ctx: ctx) }
                    return
                }
                flush(indent)
                guard snap.elements.count < scraper.maxElements else { dropped += 1; return }
                let id = snap.elements.count + 1
                var states: [String] = []
                if n.focused { states.append("focused"); focusedId = id }
                if !n.enabled { states.append("disabled") }
                if n.selected { states.append("selected") }
                if let e = n.expanded { states.append(e ? "expanded" : "collapsed") }
                var value: String? = nil
                if ["AXCheckBox", "AXRadioButton"].contains(n.role), let v = n.value as? NSNumber {
                    if v.intValue == 1 { states.append("checked") } else if v.intValue == 2 { states.append("mixed") }
                } else if !["AXButton", "AXLink", "AXMenuItem", "AXMenuBarItem", "AXRow"].contains(n.role) {
                    // Text fields get room: a half-written message must be readable, not "Hi, I wante…".
                    let room = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"].contains(n.role) ? 300 : 60
                    value = AX.valueText(n.value).map { secure ? ($0.isEmpty ? "" : "••••") : $0.clipped(room) }
                }
                // Long text areas (terminals, editors): what matters is what is on screen
                // near the cursor, not the start of the document.
                var visibleLines: [String] = []
                if n.role == "AXTextArea", !secure, let full = AX.valueText(n.value), full.count > 60 {
                    let shown = AX.visibleText(el) ?? String(full.suffix(2000))
                    visibleLines = shown.split(separator: "\n", omittingEmptySubsequences: true)
                        .map { String($0).trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                        .suffix(20).map { String($0.prefix(140)) }
                    let tail = String(full.suffix(200)).split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
                    value = "…" + tail
                }
                if secure { states.append("password") }
                if systemDialog { states.append("system-dialog") }
                var info = AXElementInfo(id: id, role: short, name: label.clipped(n.role == "AXRow" ? Self.rowRoom : 80), value: value, states: states,
                                         context: nil, bounds: n.frame.map { [$0.minX, $0.minY, $0.width, $0.height] },
                                         sensitive: secure, options: nil)
                if n.role == "AXPopUpButton" { info.options = nil }
                AXScraper.addRawFacts(&info, n, actions: actionNames(el), label: label)
                snap.elements[id] = info
                snap.refs[id] = el
                pending.append((id, ctx.last))
                lines.append(String(repeating: "  ", count: indent) + Self.fmt(info))
                if !visibleLines.isEmpty {
                    let pad = String(repeating: "  ", count: indent + 1)
                    lines.append(pad + "visible text (last \(visibleLines.count) lines):")
                    lines.append(contentsOf: visibleLines.map { pad + "| " + $0 })
                }
                // Look inside widgets only for nested widgets (e.g. buttons inside a row).
                let outer = (inChoices, inItems)
                (inChoices, inItems) = (false, false)
                defer { (inChoices, inItems) = outer }
                let inner = n.role == "AXRow" ? ctx + [el] : ctx   // a row's buttons say which row they're in
                for c in n.children { walk(c, depth: depth + 1, indent: indent + 1, clip: clip, inWidget: true, ctx: inner) }
                flush(indent + 1)
                return
            }

            if vis == false && n.role != "AXWindow" {
                offscreen += 1
                return
            }
            var childClip = clip
            if ["AXScrollArea", "AXWindow", "AXSheet", "AXSplitGroup"].contains(n.role), let f = n.frame, f.width > 0 {
                childClip = clip.map { $0.intersection(f) } ?? f
            }
            let outer = (inChoices, inItems)
            defer { (inChoices, inItems) = outer }
            if AXScraper.holdsItems(role: n.role, subrole: n.subrole) { inItems = true }
            if n.role == "AXList", AXScraper.isChoiceList(subrole: n.subrole) {
                inChoices = true   // its items' positions run on past its own scrolled box
                if let f = n.frame, f.width > 0 { childClip = clip.map { $0.intersection(f) } ?? f }
            }
            var sub = indent
            var isSection = false
            if let label = AXScraper.sections[n.role], !inWidget {
                let title = n.name
                if !label.isEmpty || (n.role == "AXGroup" && !title.isEmpty && n.children.count > 1) {
                    flush(indent)
                    let l = label.isEmpty ? "group" : label
                    lines.append(String(repeating: "  ", count: indent) + (title.isEmpty ? "\(l):" : "\(l) \"\(title.clipped(60))\":"))
                    sub = indent + 1
                    isSection = true
                }
            }
            let newCtx = AXScraper.contextRoles.contains(n.role) ? ctx + [el] : ctx
            for c in n.children { walk(c, depth: depth + 1, indent: sub, clip: childClip, inWidget: inWidget, ctx: newCtx) }
            flush(sub)
            if isSection, let last = lines.last, last.hasSuffix(":") { lines.removeLast() }
        }

        /// A control with no title, description or text of its own: the label it points to, its
        /// icon's description, or a role description that says more than the role ("close button").
        /// Otherwise it stays without a name. (It used to be named "button": the model took
        /// Messages' nameless emoji button for Send.)
        func otherLabel(_ n: Node) -> String {
            if let t = AX.element(n.el, kAXTitleUIElementAttribute) {
                let s = AX.valueText(AX.attr(t, kAXValueAttribute)) ?? AX.string(t, kAXTitleAttribute) ?? ""
                if !s.isEmpty { return s }
            }
            for c in n.children {
                let m = AX.multi(c, [kAXRoleAttribute, kAXDescriptionAttribute])
                if m[kAXRoleAttribute] as? String == kAXImageRole, let d = m[kAXDescriptionAttribute] as? String, !d.isEmpty { return d }
            }
            let plain = NSAccessibility.Role(rawValue: n.role).description(with: nil) ?? ""
            return n.roleDesc.lowercased() == plain.lowercased() ? "" : n.roleDesc
        }

        /// The app's windows behind the one being read, numbered: clicking one brings it forward.
        mutating func otherWindows(_ windows: [AXUIElement], front: AXUIElement?) {
            var listed = false
            for win in windows where front.map({ !CFEqual($0, win) }) ?? true {
                let m = AX.multi(win, [kAXRoleAttribute, kAXTitleAttribute, kAXMinimizedAttribute])
                let title = m[kAXTitleAttribute] as? String ?? ""
                guard m[kAXRoleAttribute] as? String == kAXWindowRole, !title.isEmpty else { continue }
                if !listed { lines.append("this app's other windows (not in front):"); listed = true }
                let id = snap.elements.count + 1
                let minimized = (m[kAXMinimizedAttribute] as? NSNumber)?.boolValue ?? false
                let info = AXElementInfo(id: id, role: "window", name: title.clipped(80), value: nil,
                                         states: minimized ? ["minimized"] : [], context: nil, bounds: nil,
                                         sensitive: false, options: nil)
                snap.elements[id] = info
                snap.refs[id] = win
                lines.append("  " + Self.fmt(info))
            }
        }

        /// Concatenated text under some nodes (for unlabeled rows and context labels).
        func firstText(_ els: [AXUIElement], budget: Int = 60) -> String { Self.text(els, budget: budget) }

        /// A row's name: room for more than who and when, so two mails from one sender differ.
        static let rowRoom = 100
        static func rowText(_ els: [AXUIElement]) -> String { text(els, budget: rowRoom) }

        static func text(_ els: [AXUIElement], budget: Int) -> String {
            var out: [String] = []
            var stack = Array(els.reversed())
            var seen = 0
            while let e = stack.popLast(), seen < 60, out.joined(separator: " ").count < budget {
                seen += 1
                let m = AX.multi(e, [kAXRoleAttribute, kAXValueAttribute, kAXTitleAttribute, kAXChildrenAttribute])
                let role = m[kAXRoleAttribute] as? String ?? ""
                if role == "AXStaticText" || role == "AXTextField" {
                    if let s = AX.valueText(m[kAXValueAttribute]) ?? (m[kAXTitleAttribute] as? String), !s.isEmpty { out.append(s) }
                    continue
                }
                if let t = m[kAXTitleAttribute] as? String, !t.isEmpty, role != "AXGroup" { out.append(t) }
                let kids = (m[kAXChildrenAttribute] as? [AnyObject] ?? []).compactMap {
                    CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil
                }
                stack.append(contentsOf: kids.reversed())
            }
            return out.joined(separator: "  ").clipped(budget)
        }

        mutating func assignContexts() {
            var groups: [String: [(Int, AXUIElement?)]] = [:]
            for (id, ctx) in pending {
                guard let e = snap.elements[id] else { continue }
                groups["\(e.role)|\(e.name)", default: []].append((id, ctx))
            }
            for (_, items) in groups where items.count > 1 {
                for (id, ctx) in items {
                    guard let ctx, var e = snap.elements[id] else { continue }
                    var label = AX.string(ctx, kAXTitleAttribute) ?? ""
                    if label.isEmpty || label == e.name { label = firstText(AX.elements(ctx, kAXChildrenAttribute), budget: 40) }
                    if !label.isEmpty && label != e.name {
                        e.context = label.clipped(40)
                        snap.elements[id] = e
                    }
                }
            }
            // Re-render element lines with contexts.
            for (i, line) in lines.enumerated() {
                let trimmed = line.drop(while: { $0 == " " })
                guard trimmed.hasPrefix("["), let close = trimmed.firstIndex(of: "]"),
                      let id = Int(trimmed[trimmed.index(after: trimmed.startIndex)..<close]),
                      let e = snap.elements[id], e.context != nil else { continue }
                lines[i] = String(line.prefix(line.count - trimmed.count)) + Self.fmt(e)
            }
        }

        /// Re-draw every element line from snap.elements (after they were edited).
        mutating func rerender() {
            for (i, line) in lines.enumerated() {
                let trimmed = line.drop(while: { $0 == " " })
                guard trimmed.hasPrefix("["), let close = trimmed.firstIndex(of: "]"),
                      let id = Int(trimmed[trimmed.index(after: trimmed.startIndex)..<close]),
                      let e = snap.elements[id] else { continue }
                lines[i] = String(line.prefix(line.count - trimmed.count)) + Self.fmt(e)
            }
        }

        static func fmt(_ e: AXElementInfo) -> String {
            var s = "[\(e.id)] \(e.role) " + (e.name.isEmpty ? "(no label)" : "\"\(e.name)\"")
            if let v = e.value, !v.isEmpty || e.role.hasSuffix("field") || e.role == "textarea" { s += " value=\"\(v)\"" }
            if !e.states.isEmpty { s += " (" + e.states.joined(separator: ", ") + ")" }
            if let sr = e.subrole { s += " subrole=\(sr)" }
            if let a = e.actions, !a.isEmpty { s += " actions=" + a.joined(separator: ",") }
            if let h = e.help { s += " help=\"\(h)\"" }
            if let i = e.identifier { s += " id=\(i)" }
            if let c = e.context { s += " (in: \(c))" }
            return s
        }
    }
}

public enum VoxdomError: Error, CustomStringConvertible {
    case noFrontApp, notTrusted, noSnapshot, noElement(Int), failed(String)
    public var description: String {
        switch self {
        case .noFrontApp: return "no frontmost app"
        case .notTrusted: return "Accessibility permission not granted"
        case .noSnapshot: return "no snapshot yet"
        case .noElement(let i): return "no element [\(i)] on screen"
        case .failed(let s): return s
        }
    }
}
