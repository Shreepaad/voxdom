import AppKit
import ApplicationServices

/// One actionable element in a native snapshot. Mirrors the Python `Element`.
public struct AXElementInfo: Codable {
    public let id: Int
    public var role: String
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
    var said: [Int: String] = [:]   // what each called itself, or a row's text: is it still the same one?
    public var nodeCount = 0
    public var ms: Double = 0
    /// Where a read's time went (ms), for the trace log: shortcuts, action lookups, the rest.
    public var timings: [String: Double] = [:]

    init(pid: pid_t, app: String, window: String) {
        self.pid = pid; self.app = app; self.window = window
    }

    func number(of el: AXUIElement) -> Int? { refs.first { CFEqual($0.value, el) }?.key }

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
    public internal(set) var last: AXSnapshot?
    var shortcutCache: [pid_t: (Date, [String])] = [:]
    var allShortcutCache: [pid_t: (Date, [String])] = [:]
    /// Each element's AX action list, remembered between reads of the same app: asking the app
    /// costs one call per element (1-2 s on big screens) and the list doesn't change. Values,
    /// focus and states are still read fresh every time. Reset on app switch and every 30 s.
    var actionCache: [Int: [(AXUIElement, [String])]] = [:]
    var actionCachePid: pid_t = 0
    var actionCacheStart = Date()
    /// Which cells of a table only show text, remembered like the actions.
    var cellCache: [Int: [(AXUIElement, Bool)]] = [:]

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
    /// They open over the window, and also reach outside it, whatever control they belong to.
    static let overlays: Set<String> = ["AXSheet", "AXPopover", "AXMenu"]
    static let sections: [String: String] = [
        "AXSheet": "sheet", "AXToolbar": "toolbar", "AXTabGroup": "tabs", "AXPopover": "popover",
        "AXMenu": "menu", "AXTable": "table", "AXOutline": "outline", "AXList": "list",
        "AXBrowser": "browser", "AXWebArea": "webpage", "AXSplitGroup": "", "AXGroup": "",
    ]
    static let contextRoles: Set<String> = ["AXRow", "AXCell", "AXGroup", "AXSheet", "AXTabGroup", "AXList"]
    static let skipRoles: Set<String> = ["AXScrollBar", "AXSplitter", "AXGrowArea", "AXRuler", "AXValueIndicator",
                                         "AXMatte", "AXColumn"]
    /// Say nothing by themselves, but apps put content in them.
    static let boxRoles: Set<String> = ["AXLayoutItem", "AXUnknown"]

    public init() { AX.limitWaiting }

    // MARK: - Snapshot

    /// What draws an app's content. Chromium only builds its accessibility tree when asked, and
    /// Electron is asked in its own way.
    enum Engine { case chromium, electron, other }
    /// The apps read so far: their engine, when they were first read and last asked for their tree.
    var asked: [pid_t: (engine: Engine, first: Date, last: Date?)] = [:]

    /// The page the browser extension is reading: its web area is left out here, so what remains is
    /// the browser's own window (tabs, address bar, menus, pop-ups).
    var skipPage: (url: String, title: String)?

    public func snapshot(pid requested: pid_t? = nil, skipPage: (url: String, title: String)? = nil) throws -> AXSnapshot {
        self.skipPage = skipPage
        var snap = try scrape(pid: requested), tries = 0
        // An app asked for its tree for the first time builds it a moment later, and until then
        // shows little more than its window buttons: wait and read again.
        while let a = asked[snap.pid], !Stop.asked,
              Self.readAgain(a.engine, elements: snap.elements.count, nodes: snap.nodeCount, pageElsewhere: skipPage != nil,
                             tries: tries, seconds: Date().timeIntervalSince(a.first)) {
            usleep(a.engine == .other ? 600_000 : 300_000)
            snap = try scrape(pid: snap.pid)
            tries += 1
        }
        return snap
    }

    /// Is the tree still being built? `seconds` counts from the first read, so an app that really
    /// shows this little is waited for once, not at every read. (Python waits 4 s for a read.)
    static func readAgain(_ engine: Engine, elements: Int, nodes: Int, pageElsewhere: Bool, tries: Int, seconds: TimeInterval) -> Bool {
        let bare = engine == .other || pageElsewhere ? elements < 5 : nodes < 40
        switch engine {
        case .chromium: return bare && seconds < 2.6   // it starts building after two seconds
        case .electron: return bare && seconds < 1.2
        case .other: return bare && seconds < 2 && tries == 0
        }
    }

    func scrape(pid requested: pid_t?) throws -> AXSnapshot {
        guard let front = requested.flatMap({ FrontApp.of(pid: $0) }) ?? FrontApp.current() else {
            throw VoxdomError.noFrontApp
        }
        let snap = read(front, dialogs: Self.systemDialogOwners(excluding: front.pid))
        last = snap
        return snap
    }

    /// `dialogs`: the background processes with a dialog on screen.
    func read(_ front: FrontApp, dialogs: [(pid_t, String)]) -> AXSnapshot {
        let start = Date()
        let appEl = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(appEl, 0.25)
        askForTree(appEl, pid: front.pid)

        let window = AX.element(appEl, kAXFocusedWindowAttribute) ?? AX.element(appEl, kAXMainWindowAttribute)
            ?? AX.elements(appEl, kAXWindowsAttribute).first
        let winTitle = window.flatMap { AX.string($0, kAXTitleAttribute) } ?? ""
        let snap = AXSnapshot(pid: front.pid, app: front.name, window: winTitle)
        if actionCachePid != front.pid || Date().timeIntervalSince(actionCacheStart) > 30 {
            actionCache = [:]; cellCache = [:]; actionCachePid = front.pid; actionCacheStart = Date()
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
        for (dpid, dname) in dialogs {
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
            w.window = wf
            w.walk(window, depth: 0, indent: 0, clip: wf, inWidget: false, ctx: [])
        } else {
            header.append("(no window)")
        }
        w.flush(0)
        w.findFocus(appEl)
        w.otherWindows(AX.elements(appEl, kAXWindowsAttribute), front: window)
        w.nameRows()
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
        snap.timings["cells_ms"] = w.cellSeconds * 1000
        snap.timings["action_calls"] = Double(w.actionChecks)
        snap.timings["action_cached"] = Double(w.actionHits)
        snap.timings["nodes"] = Double(snap.nodeCount)
        snap.timings["total_ms"] = snap.ms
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

    func askForTree(_ appEl: AXUIElement, pid: pid_t) {
        AX.set(appEl, "AXManualAccessibility", kCFBooleanTrue)   // Electron's
        var a = asked[pid] ?? (Self.engine(of: NSRunningApplication(processIdentifier: pid)?.bundleURL), Date(), nil)
        if a.engine == .chromium, Self.asksAgain(last: a.last, now: Date()),
           AX.set(appEl, "AXEnhancedUserInterface", kCFBooleanTrue) != .cannotComplete { a.last = Date() }
        asked[pid] = a
    }

    /// Chromium starts two seconds after it was last asked, so asking at every read would put it
    /// off again and again. Now and then is enough, in case something else turned it off.
    static func asksAgain(last: Date?, now: Date) -> Bool { last.map { now.timeIntervalSince($0) > 10 } ?? true }

    static func engine(of app: URL?) -> Engine {
        guard let app else { return .other }
        let dir = app.path + "/Contents/Frameworks/", list = { (d: String) in (try? FileManager.default.contentsOfDirectory(atPath: d)) ?? [] }
        return engine(frameworks: list(dir).filter { $0.hasSuffix(".framework") }.map { ($0, list(dir + $0 + "/Resources")) },
                      infoKeys: (Bundle(url: app)?.infoDictionary ?? [:]).map(\.key))
    }

    /// Told by the data files Chromium can't run without, whatever the framework is called, or by
    /// the marks a Chromium browser leaves in a web page it installed as an app. (Qt's web engine
    /// names its files differently and doesn't know the attribute.)
    static func engine(frameworks: [(name: String, resources: [String])], infoKeys: [String]) -> Engine {
        if infoKeys.contains(where: { $0.hasPrefix("CrAppMode") }) { return .chromium }
        let built = frameworks.filter { $0.resources.contains("icudtl.dat") && $0.resources.contains("resources.pak") }
        if built.isEmpty { return .other }
        return built.contains { $0.name.hasPrefix("Electron") } ? .electron : .chromium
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
        let title: String
        let name: String
        let value: AnyObject?
        let enabled: Bool
        let focused: Bool
        let selected: Bool
        let expanded: Bool?
        let frame: CGRect?
        var children: [AXUIElement]
        let placeholder: String?
        let roleDesc: String
        let help: String
        let identifier: String
    }

    struct Walker {
        let scraper: AXScraper
        let snap: AXSnapshot
        var deadline: Date
        var lines: [String] = []
        var textBuf: [String] = []
        var textLines = 0
        var focusedId: Int?
        var systemDialog = false   // walking a background process's dialog (permission prompts...)
        var offscreen = 0
        var dropped = 0
        var extra = 0   // room for the field with the cursor on a screen that is already full
        var timedOut = false
        var pending: [(Int, AXUIElement?)] = []
        var actionChecks = 0
        var actionSeconds: TimeInterval = 0
        var actionHits = 0
        var inChoices = false   // inside a list to choose from (an open dropdown)
        var inItems = false     // inside a list whose items are plain groups (Messages' conversations)
        var row: String?        // inside a numbered row: its own title, "" if it is named by its cells' text
        var cellSeconds: TimeInterval = 0
        var columns: [String: Bool] = [:]   // the last answer in each column: is it only text?
        var window: CGRect?
        var siblings: [AXUIElement] = []    // what stands next to the element being read
        /// Elements asked before it was their turn (a row is named by what is in it): not asked again.
        var peeked: [CFHashCode: [Node]] = [:]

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

        /// A row's cell or text field that only shows text (nothing to type into or press) needs no
        /// number: thirteen rows of a process list used up all 150. Asking costs a call or two per
        /// cell: past a time limit, a cell is taken to be like the last one asked in its column.
        mutating func isOnlyText(_ n: Node) -> Bool {
            if n.focused { return false }
            if let known = knownCell(n.el) { return known }
            let column = "\(n.role) \(Int(n.frame?.minX ?? -1))"
            guard cellSeconds < AXScraper.maxCellSeconds else { return columns[column] ?? true }
            let t = Date()
            let plain = AXScraper.isOnlyText(editable: AX.isSettable(n.el, kAXValueAttribute), actions: { AX.actions(n.el) })
            cellSeconds += Date().timeIntervalSince(t)
            scraper.cellCache[Int(CFHash(n.el)), default: []].append((n.el, plain))
            columns[column] = plain
            return plain
        }

        func knownCell(_ el: AXUIElement) -> Bool? {
            scraper.cellCache[Int(CFHash(el))]?.first { CFEqual($0.0, el) }?.1
        }

        static func ask(_ el: AXUIElement) -> Node {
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
            let children = (m[kAXChildrenAttribute] as? [AnyObject] ?? []).compactMap {
                CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil
            }
            return Node(el: el, role: role, subrole: m[kAXSubroleAttribute] as? String ?? "", title: title, name: name,
                        value: m[kAXValueAttribute], enabled: (m[kAXEnabledAttribute] as? NSNumber)?.boolValue ?? true,
                        focused: (m[kAXFocusedAttribute] as? NSNumber)?.boolValue ?? false,
                        selected: (m[kAXSelectedAttribute] as? NSNumber)?.boolValue ?? false,
                        expanded: (m["AXExpanded"] as? NSNumber)?.boolValue, frame: frame, children: children,
                        placeholder: placeholder, roleDesc: m[kAXRoleDescriptionAttribute] as? String ?? "",
                        help: help, identifier: m[kAXIdentifierAttribute] as? String ?? "")
        }

        mutating func peek(_ el: AXUIElement) -> Node {
            let key = CFHash(el)
            if let n = peeked[key]?.first(where: { CFEqual($0.el, el) }) { return n }
            let n = Self.ask(el)
            peeked[key, default: []].append(n)
            return n
        }

        mutating func read(_ el: AXUIElement, clip: CGRect?) -> (node: Node, hidden: Int) {
            snap.nodeCount += 1
            var n = peek(el), hidden = 0
            if ["AXTable", "AXOutline", "AXList"].contains(n.role) {
                // Huge lists: only the rows the user can see.
                let visible = AX.elements(el, kAXVisibleRowsAttribute)
                if !visible.isEmpty {
                    let all = Set(AX.elements(el, kAXRowsAttribute))
                    // Besides its rows only a header and such: not worth asking thousands what they are.
                    let rest = all.isEmpty ? n.children.prefix(20).filter { peek($0).role != "AXRow" } : n.children.filter { !all.contains($0) }
                    hidden = max(0, (all.isEmpty ? n.children.count - rest.count : all.count) - visible.count)
                    n.children = rest + visible
                    offscreen += hidden
                    return (n, hidden)
                }
            }
            if n.children.count > 60, let clip, let near = AXScraper.inSight(n.children.count, clip, { AX.frame(n.children[$0]) }) {
                offscreen += n.children.count - near.count
                n.children = near.map { n.children[$0] }
            }
            return (n, hidden)
        }

        mutating func flush(_ indent: Int) {
            guard !textBuf.isEmpty else { return }
            let t = textBuf.joined(separator: " ").clipped(100)
            textBuf.removeAll()
            guard !t.isEmpty, textLines < scraper.maxTextLines else { return }
            if let prev = lines.last?.trimmingCharacters(in: .whitespaces), prev == t || prev.hasSuffix("\"\(t)\"") { return }
            lines.append(String(repeating: "  ", count: indent) + PageText.asText(t))
            textLines += 1
        }

        func visible(_ f: CGRect?, _ clip: CGRect?) -> Bool? {
            guard let f else { return nil }
            if f.width <= 0 || f.height <= 0 { return false }
            guard let clip else { return true }
            return f.intersects(clip)
        }

        mutating func walk(_ el: AXUIElement, depth: Int, indent: Int, clip: CGRect?, inWidget: Bool, ctx: [AXUIElement]) {
            var (clip, inWidget) = (clip, inWidget)
            if depth > scraper.maxDepth || snap.nodeCount >= scraper.maxNodes { return }
            if Date() > deadline { timedOut = true; return }
            if row == "", knownCell(el) == true { return }   // the row's line has its text
            let (n, hidden) = read(el, clip: clip)
            if AXScraper.skipRoles.contains(n.role) || (AXScraper.boxRoles.contains(n.role) && n.children.isEmpty) { return }
            let around = (inChoices, inItems, row, extra)
            defer { (inChoices, inItems, row, extra) = around }
            if AXScraper.overlays.contains(n.role) {
                flush(indent)
                (clip, inWidget) = (nil, false)
                (inChoices, inItems, row, extra) = (false, false, nil, max(extra, 60))   // also when the window is full
            }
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
            let maybe = isChoice || ((n.role == "AXGroup" || n.role == "AXImage") && !inWidget && vis == true
                                     && !AXScraper.isPane(n.frame, children: n.children.count, in: window))
            let rawActs = maybe ? actionNames(el) : []
            if maybe, AXScraper.isActionable(rawActs) || rawActs.contains("AXOpen") {
                // Not a control by role, but it does something (a clickable group, an image with a
                // menu, an option in a list): number it like any control.
                flush(indent)
                guard snap.elements.count < scraper.maxElements + extra else { dropped += 1; return }
                let id = snap.elements.count + 1
                var label = n.name.isEmpty ? (n.role == "AXStaticText" ? (AX.valueText(n.value) ?? "") : firstText(n.children, budget: Self.rowRoom)) : n.name
                if label.isEmpty { label = n.help }
                if label.isEmpty { label = otherLabel(n) }
                var states: [String] = []
                if n.focused { states.append("focused"); focusedId = id }
                if !n.enabled { states.append("disabled") }
                if n.selected { states.append("selected") }
                if let e = n.expanded { states.append(e ? "expanded" : "collapsed") }
                var info = AXElementInfo(id: id, role: isChoice ? "option" : inItems && !label.isEmpty ? "row" : AXScraper.shortRole(n.role), name: label.clipped(Self.rowRoom), value: nil,
                                         states: states, context: nil,
                                         bounds: n.frame.map { [$0.minX, $0.minY, $0.width, $0.height] },
                                         sensitive: false, options: nil)
                AXScraper.addRawFacts(&info, n, actions: rawActs, label: label)
                snap.said[id] = n.name.isEmpty ? (n.role == "AXGroup" ? label : "") : n.name
                snap.elements[id] = info
                snap.refs[id] = el
                pending.append((id, ctx.last))
                lines.append(String(repeating: "  ", count: indent) + Self.fmt(info))
                if isChoice { return }
                (inChoices, inItems) = (false, false)   // text inside a control is its label, not an option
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
                if let row, ["AXCell", "AXTextField"].contains(n.role), isOnlyText(n) {
                    let t = AX.valueText(n.value).flatMap { $0.isEmpty ? nil : $0 } ?? n.name
                    if AXScraper.missing(t, from: row) { textBuf.append(t) }
                    return
                }
                if n.role == "AXRadioButton", n.subrole == "AXTabButton" { short = "tab" }
                if n.role == "AXCheckBox", n.subrole == "AXSwitch" { short = "switch" }
                if n.role == "AXTextField", n.subrole == "AXSearchField" { short = "searchfield" }
                let secure = n.subrole == "AXSecureTextField"
                if secure { short = "passwordfield" }
                var label = n.name
                if label.isEmpty { label = firstText(n.children, budget: n.role == "AXRow" ? Self.rowRoom : 60) }
                if label.isEmpty { label = otherLabel(n) }
                if label.isEmpty, n.role == "AXMenuItem" { return }   // the line between two groups of items
                if n.role == "AXRow" && label.isEmpty {
                    for c in n.children { walk(c, depth: depth + 1, indent: indent, clip: clip, inWidget: inWidget, ctx: ctx) }
                    return
                }
                if n.name.isEmpty, textBuf.last == label { textBuf.removeLast() }   // said on its line
                flush(indent)
                guard snap.elements.count < scraper.maxElements + extra else { dropped += 1; return }
                let id = snap.elements.count + 1
                var states: [String] = []
                if n.focused { states.append("focused"); focusedId = id }
                if !n.enabled { states.append("disabled") }
                if n.selected { states.append("selected") }
                let isTriangle = n.role == "AXDisclosureTriangle"
                if let e = n.expanded ?? (isTriangle ? (n.value as? NSNumber)?.boolValue : nil) { states.append(e ? "expanded" : "collapsed") }
                if n.role == "AXMenuItem", AX.string(el, kAXMenuItemMarkCharAttribute)?.isEmpty == false { states.append("checked") }
                var value: String? = nil
                if ["AXCheckBox", "AXRadioButton"].contains(n.role), let v = n.value as? NSNumber {
                    if v.intValue == 1 { states.append("checked") } else if v.intValue == 2 { states.append("mixed") }
                } else if AXScraper.rangeRoles.contains(n.role) {
                    value = AXScraper.rangeText(el, n.value)
                } else if !["AXButton", "AXLink", "AXMenuItem", "AXMenuBarItem", "AXRow", "AXDisclosureTriangle"].contains(n.role) {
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
                snap.said[id] = n.name.isEmpty ? (n.role == "AXRow" ? label : "") : n.name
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
                (inChoices, inItems) = (false, false)
                let inner = n.role == "AXRow" ? ctx + [el] : ctx   // a row's buttons say which row they're in
                if n.role == "AXRow" { row = n.name }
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
            var children = n.children
            let before = snap.elements.count
            if n.role == kAXWindowRole {   // a sheet comes first: the rest waits behind it
                let front = children.filter { AXScraper.overlays.contains(peek($0).role) }
                if !front.isEmpty { children = front + children.filter { !front.contains($0) } }
            }
            for c in children {
                siblings = n.children
                walk(c, depth: depth + 1, indent: sub, clip: childClip, inWidget: inWidget, ctx: newCtx)
            }
            flush(sub)
            if hidden > 0 {
                let pad = String(repeating: "  ", count: sub)
                let lastRow = (before..<snap.elements.count).last { snap.elements[$0 + 1]?.role == "row" }
                if let chosen = AX.elements(el, kAXSelectedRowsAttribute).first, !n.children.contains(chosen) {
                    lines.append(pad + "--- selected, out of sight: \"\(firstText([chosen], budget: Self.rowRoom))\" ---")
                }
                lines.append(pad + "--- \(hidden) more rows in this list (scroll\(lastRow.map { " [\($0 + 1)]" } ?? ""), or find) ---")
            }
            if isSection, let last = lines.last, last.hasSuffix(":") { lines.removeLast() }
        }

        /// A control with no title, description or text of its own: the label it points to, its icon's
        /// description, its tooltip, the label beside it, or a role description that says more than the
        /// role ("close button"). Otherwise it stays without a name. (It used to be named "button": the
        /// model took Messages' nameless emoji button for Send.)
        mutating func otherLabel(_ n: Node) -> String {
            if let t = AX.element(n.el, kAXTitleUIElementAttribute) {
                let s = AX.valueText(AX.attr(t, kAXValueAttribute)) ?? AX.string(t, kAXTitleAttribute) ?? ""
                if !s.isEmpty { return s }
            }
            for c in n.children.prefix(5) {
                let icon = peek(c)
                guard icon.role == kAXImageRole else { continue }
                if let name = icon.name.isEmpty ? AXScraper.cleanIdentifier(icon.identifier) : icon.name { return name }
            }
            if n.role == "AXRow" { return "" }
            if !n.help.isEmpty, n.help.count <= 40 { return n.help }
            if let f = n.frame, AXScraper.labelled.contains(n.role) {
                let texts = siblings.prefix(40).map { peek($0) }.filter { $0.role == "AXStaticText" }
                let places = texts.compactMap { t in t.frame.map { (AX.valueText(t.value) ?? t.name, $0) } }.filter { !$0.0.isEmpty }
                if let label = AXScraper.labelBeside(f, n.role, places) { return label }
            }
            if !n.help.isEmpty { return n.help }
            if ["AXCheckBox", "AXRadioButton", "AXDisclosureTriangle"].contains(n.role) { return "" }
            let plain = NSAccessibility.Role(rawValue: n.role).description(with: nil) ?? ""
            return n.roleDesc.lowercased() == plain.lowercased() ? "" : n.roleDesc
        }

        /// The text field with the cursor, when the walk didn't see it as focused: a search field whose
        /// inner editor has the cursor, or a field the walk never reached (listed here, then).
        mutating func findFocus(_ app: AXUIElement) {
            guard focusedId == nil, let f = AX.element(app, kAXFocusedUIElementAttribute) else { return }
            let isField = AXScraper.fieldRoles.contains(AX.string(f, kAXRoleAttribute) ?? "")
            var found = AXScraper.focusedId(f, isField: isField, in: snap) { AX.element($0, kAXParentAttribute) }
            if found == nil, isField, scraper.skipPage == nil {   // else it may be in the page read elsewhere
                let id = snap.elements.count + 1
                lines.append("not shown above, but the cursor is in it:")
                (deadline, extra) = (Date().addingTimeInterval(0.2), 1)
                walk(f, depth: 0, indent: 1, clip: nil, inWidget: false, ctx: [])
                if snap.refs[id] != nil { found = id } else { lines.removeLast() }
            }
            guard let id = found else { return }
            focusedId = id
            if snap.elements[id]?.states.contains("focused") == false {
                snap.elements[id]?.states.append("focused")
                rerender()
            }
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
        mutating func firstText(_ els: [AXUIElement], budget: Int = 60) -> String { Self.text(els, budget: budget) { peek($0) } }

        /// A row's name: room for more than who and when, so two mails from one sender differ.
        static let rowRoom = 100
        static func rowText(_ els: [AXUIElement]) -> String { text(els, budget: rowRoom, ask) }

        static func text(_ els: [AXUIElement], budget: Int, _ ask: (AXUIElement) -> Node) -> String {
            var out: [String] = [], picture = ""
            var stack = Array(els.reversed())
            var seen = 0
            while let e = stack.popLast(), seen < 60, out.joined(separator: " ").count < budget {
                seen += 1
                let n = ask(e)
                let add = { (s: String) in if !s.isEmpty, out.last != s { out.append(s) } }   // a heading and the text in it
                if n.subrole == "AXSecureTextField" { continue }
                if ["AXStaticText", "AXTextField", "AXTextArea"].contains(n.role) {
                    add(AX.valueText(n.value) ?? n.name)
                    continue
                }
                if !n.title.isEmpty, n.role != "AXGroup" {
                    add(n.title)
                    if ["AXHeading", "AXLink", "AXButton"].contains(n.role) { continue }
                } else if n.children.isEmpty {
                    if n.role == "AXCell", let s = AX.valueText(n.value), !s.isEmpty { add(s) }
                    else if n.role == "AXImage" { if picture.isEmpty { picture = n.name } }
                    else if n.role == "AXCell" || AXScraper.interactive[n.role] == nil { add(n.name) }
                }
                stack.append(contentsOf: n.children.reversed())
            }
            return (out.isEmpty ? picture : out.joined(separator: "  ")).clipped(budget)
        }

        /// Clickable groups below each other are the rows of a list, whatever they are made of.
        mutating func nameRows() {
            let groups = snap.elements.values.filter { $0.role == "group" && !$0.name.isEmpty }
            for ids in AXScraper.stacks(groups.compactMap { e in e.bounds.map { (e.id, $0) } }) {
                for id in ids { snap.elements[id]?.role = "row" }
            }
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
            rerender()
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
