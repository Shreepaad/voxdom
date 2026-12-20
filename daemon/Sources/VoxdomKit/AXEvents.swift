import AppKit
import ApplicationServices

/// What an action did, as macOS reports it: accessibility notifications recorded from just
/// before the action until the app settles ("window closed "Omar Reyes"", "focus moved to
/// [16] searchfield", "popover opened"). Reported as-is, the same way for every app.
public final class AXEvents {
    public static let shared = AXEvents()

    static let notifications = [kAXWindowCreatedNotification, kAXFocusedWindowChangedNotification,
                                kAXMainWindowChangedNotification, kAXFocusedUIElementChangedNotification,
                                kAXValueChangedNotification, kAXTitleChangedNotification, kAXMenuOpenedNotification,
                                kAXMenuClosedNotification, kAXCreatedNotification, kAXSheetCreatedNotification,
                                kAXSelectedChildrenChangedNotification, kAXSelectedRowsChangedNotification]
    static let maxEvents = 12

    private let lock = NSLock()
    private var observer: AXObserver?
    private var events: [String] = []
    private var focus: String?
    private var watched: [(AXUIElement, String)] = []   // windows/popovers whose closing we report
    private var refs: [Int: AXUIElement] = [:]          // the last snapshot's numbered elements

    /// Start recording for `pid`. Call right before an action, from any thread.
    public func begin(pid: pid_t, refs: [Int: AXUIElement]) {
        _ = end()
        let setup = { [self] in
            let cb: AXObserverCallback = { _, element, note, refcon in
                guard let refcon else { return }
                Unmanaged<AXEvents>.fromOpaque(refcon).takeUnretainedValue().record(element, note as String)
            }
            var obs: AXObserver?
            guard AXObserverCreate(pid, cb, &obs) == .success, let obs else { return }
            let me = Unmanaged.passUnretained(self).toOpaque()
            let appEl = AXUIElementCreateApplication(pid)
            for n in Self.notifications { AXObserverAddNotification(obs, appEl, n as CFString, me) }
            var watch: [(AXUIElement, String)] = []
            for win in AX.elements(appEl, kAXWindowsAttribute) {
                AXObserverAddNotification(obs, win, kAXUIElementDestroyedNotification as CFString, me)
                watch.append((win, "window \"\((AX.string(win, kAXTitleAttribute) ?? "").clipped(50))\""))
            }
            CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(obs), .defaultMode)
            lock.lock()
            observer = obs; events = []; focus = nil; watched = watch; self.refs = refs
            lock.unlock()
        }
        if Thread.isMainThread { setup() } else { DispatchQueue.main.sync(execute: setup) }
    }

    /// Stop recording and return what happened (empty if nothing was recorded).
    public func end() -> [String] {
        var out: [String] = []
        let teardown = { [self] in
            lock.lock()
            if let obs = observer {
                CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(obs), .defaultMode)
            }
            observer = nil
            out = events + (focus.map { [$0] } ?? [])
            events = []; focus = nil; watched = []; refs = [:]
            lock.unlock()
        }
        if Thread.isMainThread { teardown() } else { DispatchQueue.main.sync(execute: teardown) }
        return out
    }

    /// Called on the main run loop for each notification.
    func record(_ el: AXUIElement, _ note: String) {
        lock.lock(); let known = watched; let ids = refs; lock.unlock()
        var line: String?
        switch note {
        case kAXUIElementDestroyedNotification:
            if let w = known.first(where: { CFEqual($0.0, el) }) { line = "\(w.1) closed" }
        case kAXWindowCreatedNotification:
            line = "window \"\((AX.string(el, kAXTitleAttribute) ?? "").clipped(50))\" opened"
            watch(el, "window \"\((AX.string(el, kAXTitleAttribute) ?? "").clipped(50))\"")
        case kAXFocusedWindowChangedNotification, kAXMainWindowChangedNotification:
            line = "front window is now \"\((AX.string(el, kAXTitleAttribute) ?? "").clipped(50))\""
        case kAXFocusedUIElementChangedNotification:
            lock.lock(); focus = "focus moved to " + describe(el, ids); lock.unlock()
            return
        case kAXValueChangedNotification:
            line = "value changed: " + describe(el, ids)
        case kAXTitleChangedNotification:
            line = "title changed to \"\((AX.string(el, kAXTitleAttribute) ?? "").clipped(50))\""
        case kAXMenuOpenedNotification: line = "menu opened"
        case kAXMenuClosedNotification: line = "menu closed"
        case kAXSheetCreatedNotification: line = "sheet opened"
        case kAXSelectedChildrenChangedNotification, kAXSelectedRowsChangedNotification:
            line = "selection changed in " + describe(el, ids)
        case kAXCreatedNotification:
            let role = AX.string(el, kAXRoleAttribute) ?? ""
            let sub = AX.string(el, kAXSubroleAttribute) ?? ""
            if ["AXPopover", "AXSheet", "AXDrawer", "AXMenu"].contains(role) || sub.contains("Dialog") {
                let what = AXScraper.shortRole(role)
                line = "\(what) opened"
                watch(el, what)
            }
        default: break
        }
        guard let line else { return }
        lock.lock()
        if !events.contains(line), events.count < Self.maxEvents { events.append(line) }
        lock.unlock()
    }

    private func watch(_ el: AXUIElement, _ name: String) {
        lock.lock(); let obs = observer; lock.unlock()
        guard let obs else { return }
        AXObserverAddNotification(obs, el, kAXUIElementDestroyedNotification as CFString,
                                  Unmanaged.passUnretained(self).toOpaque())
        lock.lock(); watched.append((el, name)); lock.unlock()
    }

    /// "[16] searchfield "Describe an Emoji"" for numbered elements, else role and name.
    private func describe(_ el: AXUIElement, _ ids: [Int: AXUIElement]) -> String {
        let m = AX.multi(el, [kAXRoleAttribute, kAXTitleAttribute, kAXDescriptionAttribute])
        let role = AXScraper.shortRole(m[kAXRoleAttribute] as? String ?? "")
        let name = ((m[kAXTitleAttribute] as? String).flatMap { $0.isEmpty ? nil : $0 }
                    ?? (m[kAXDescriptionAttribute] as? String) ?? "").clipped(40)
        let id = ids.first(where: { CFEqual($0.value, el) })?.key
        return (id.map { "[\($0)] " } ?? "") + role + (name.isEmpty ? "" : " \"\(name)\"")
    }
}
