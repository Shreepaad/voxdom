import AppKit
import Carbon.HIToolbox
import CoreGraphics
import os

/// The user stopped what's running. An action is stopped by what was asked after its request
/// arrived, so an old stop never reaches a new action.
public enum Stop {
    private static let count = OSAllocatedUnfairLock(initialState: 0)
    private static var before = 0   // when the current request arrived (used where actions run)

    public static func ask() { count.withLock { $0 += 1 } }
    public static var asks: Int { count.withLock { $0 } }
    public static func begin(_ asksThen: Int) { before = asksThen }
    static var asked: Bool { asks != before }
}

/// Synthetic mouse and keyboard input through CoreGraphics events.
public enum Input {
    static let source = CGEventSource(stateID: .hidSystemState)

    /// Called with true before mouse events are sent and false after, however the action ends.
    public static var onMouse: ((Bool) -> Void)?

    public static func click(at p: CGPoint, count: Int = 1, right: Bool = false) {
        onMouse?(true); defer { onMouse?(false) }
        let (down, up, btn): (CGEventType, CGEventType, CGMouseButton) =
            right ? (.rightMouseDown, .rightMouseUp, .right) : (.leftMouseDown, .leftMouseUp, .left)
        CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: btn)?.post(tap: .cghidEventTap)
        for i in 1...max(1, count) {
            let d = CGEvent(mouseEventSource: source, mouseType: down, mouseCursorPosition: p, mouseButton: btn)
            d?.setIntegerValueField(.mouseEventClickState, value: Int64(i))
            d?.post(tap: .cghidEventTap)
            let u = CGEvent(mouseEventSource: source, mouseType: up, mouseCursorPosition: p, mouseButton: btn)
            u?.setIntegerValueField(.mouseEventClickState, value: Int64(i))
            u?.post(tap: .cghidEventTap)
        }
    }

    public static func move(to p: CGPoint) {
        onMouse?(true); defer { onMouse?(false) }
        CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    }

    /// Press at one point, move in small steps, release at another (pieces, sliders, files).
    public static func drag(from a: CGPoint, to b: CGPoint, steps: Int = 12) {
        onMouse?(true); defer { onMouse?(false) }
        CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: a, mouseButton: .left)?.post(tap: .cghidEventTap)
        CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: a, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(60_000)
        for i in 1...steps {
            let t = CGFloat(i) / CGFloat(steps)
            let p = CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t)
            CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(12_000)
        }
        usleep(60_000)
        CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: b, mouseButton: .left)?.post(tap: .cghidEventTap)
    }

    public static func scroll(at p: CGPoint, dy: Int32, dx: Int32 = 0) {
        onMouse?(true); defer { onMouse?(false) }
        let e = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0)
        e?.location = p
        e?.post(tap: .cghidEventTap)
    }

    /// Type arbitrary Unicode text as keyboard events (works in nearly every app).
    /// Returns how much of it was typed (all, unless stopped).
    @discardableResult
    public static func type(_ text: String) -> Int {
        let utf16 = Array(text.utf16)
        var i = 0
        while i < utf16.count, !Stop.asked {
            let chunk = chunk(utf16, from: i)
            if chunk == [10] || chunk == [13] {
                key(UInt16(kVK_Return), flags: [])
            } else {
                let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true)
                down?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
                down?.post(tap: .cghidEventTap)
                let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false)
                up?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
                up?.post(tap: .cghidEventTap)
            }
            i += chunk.count
            usleep(2000)
        }
        return i
    }

    /// Up to 16 units per key event, never cutting an emoji (two units) in half.
    static func chunk(_ utf16: [UInt16], from i: Int) -> [UInt16] {
        var end = min(i + 16, utf16.count)
        if end < utf16.count, UTF16.isLeadSurrogate(utf16[end - 1]) { end -= 1 }
        return Array(utf16[i..<end])
    }

    /// The flags a keyboard sends with these keys by themselves. macOS's own shortcuts are registered
    /// with them (Ctrl+Up for Mission Control has the Fn flag).
    static func ownFlags(_ code: UInt16) -> CGEventFlags {
        switch Int(code) {
        case kVK_UpArrow, kVK_DownArrow, kVK_LeftArrow, kVK_RightArrow: return [.maskSecondaryFn, .maskNumericPad]
        case kVK_Home, kVK_End, kVK_PageUp, kVK_PageDown, kVK_ForwardDelete, missionControl,
             kVK_F1, kVK_F2, kVK_F3, kVK_F4, kVK_F5, kVK_F6, kVK_F7, kVK_F8, kVK_F9, kVK_F10, kVK_F11, kVK_F12: return .maskSecondaryFn
        default: return []
        }
    }

    /// What the Mission Control key (F3's picture) sends; it has no name in Apple's headers.
    static let missionControl = 160

    /// Without "use F1, F2, etc. as standard function keys", F3 is the Mission Control key unless Fn is held.
    static func press(_ name: String, _ flags: CGEventFlags, standardFKeys: Bool) -> (code: UInt16, flags: CGEventFlags)? {
        guard var code = keyCode(name) else { return nil }
        if Int(code) == kVK_F3, !standardFKeys, !flags.contains(.maskSecondaryFn) { code = UInt16(missionControl) }
        return (code, flags.union(ownFlags(code)))
    }

    public static func key(_ code: UInt16, flags: CGEventFlags) {
        let down = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: true)
        down?.flags = flags
        down?.post(tap: .cghidEventTap)
        let up = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: false)
        up?.flags = flags
        up?.post(tap: .cghidEventTap)
    }

    /// "Meta+Shift+Z", "Cmd+[", "Enter", "Option+/"
    public static func combo(_ s: String) throws {
        var parts = s.split(separator: "+").map { String($0).trimmingCharacters(in: .whitespaces) }
        if s.hasSuffix("++") { parts = Array(parts.dropLast(2)) + ["+"] }
        guard let keyName = parts.last else { throw VoxdomError.failed("empty key") }
        var flags: CGEventFlags = []
        for m in parts.dropLast() {
            switch m.lowercased() {
            case "cmd", "command", "meta": flags.insert(.maskCommand)
            case "alt", "option", "opt": flags.insert(.maskAlternate)
            case "ctrl", "control": flags.insert(.maskControl)
            case "shift": flags.insert(.maskShift)
            case "fn": flags.insert(.maskSecondaryFn)
            default: throw VoxdomError.failed("unknown modifier \(m)")
            }
        }
        if let media = mediaKey(keyName) {
            mediaPress(media)
            return
        }
        let standard = UserDefaults.standard.bool(forKey: "com.apple.keyboard.fnState")
        guard let k = press(keyName, flags, standardFKeys: standard) else { throw VoxdomError.failed("unknown key \(keyName)") }
        key(k.code, flags: k.flags)
    }

    /// The keyboard's special keys (NX_KEYTYPE_*): volume, mute, play, tracks, brightness.
    /// "VolumeUp", "MediaVolumeUp", "volume_up" all work.
    static func mediaKey(_ name: String) -> Int32? {
        var n = name.lowercased().replacingOccurrences(of: "_", with: "").replacingOccurrences(of: "-", with: "")
        if n.hasPrefix("media") { n.removeFirst(5) }
        if n.hasPrefix("audio") { n.removeFirst(5) }
        let keys: [String: Int32] = [
            "volumeup": 0, "soundup": 0, "volumedown": 1, "sounddown": 1,
            "mute": 7, "volumemute": 7, "unmute": 7,
            "brightnessup": 2, "brightnessdown": 3,
            "play": 16, "pause": 16, "playpause": 16,
            "next": 17, "nexttrack": 17, "tracknext": 17, "fastforward": 19,
            "previous": 18, "prev": 18, "previoustrack": 18, "trackprevious": 18, "prevtrack": 18, "rewind": 20,
        ]
        return keys[n]
    }

    static func mediaPress(_ type: Int32) {
        for down in [true, false] {
            let flags = NSEvent.ModifierFlags(rawValue: down ? 0xa00 : 0xb00)
            let data1 = Int((type << 16) | ((down ? 0xa : 0xb) << 8))
            NSEvent.otherEvent(with: .systemDefined, location: .zero, modifierFlags: flags, timestamp: 0,
                               windowNumber: 0, context: nil, subtype: 8, data1: data1, data2: -1)?
                .cgEvent?.post(tap: .cghidEventTap)
        }
    }

    static func keyCode(_ name: String) -> UInt16? {
        let n = name.lowercased()
        let special: [String: Int] = [
            "enter": kVK_Return, "return": kVK_Return, "tab": kVK_Tab, "space": kVK_Space, "escape": kVK_Escape,
            "esc": kVK_Escape, "backspace": kVK_Delete, "delete": kVK_ForwardDelete, "up": kVK_UpArrow,
            "arrowup": kVK_UpArrow, "down": kVK_DownArrow, "arrowdown": kVK_DownArrow, "left": kVK_LeftArrow,
            "arrowleft": kVK_LeftArrow, "right": kVK_RightArrow, "arrowright": kVK_RightArrow, "home": kVK_Home,
            "end": kVK_End, "pageup": kVK_PageUp, "pagedown": kVK_PageDown,
            "f1": kVK_F1, "f2": kVK_F2, "f3": kVK_F3, "f4": kVK_F4, "f5": kVK_F5, "f6": kVK_F6, "f7": kVK_F7,
            "f8": kVK_F8, "f9": kVK_F9, "f10": kVK_F10, "f11": kVK_F11, "f12": kVK_F12,
            "/": kVK_ANSI_Slash, ".": kVK_ANSI_Period, ",": kVK_ANSI_Comma, ";": kVK_ANSI_Semicolon,
            "'": kVK_ANSI_Quote, "[": kVK_ANSI_LeftBracket, "]": kVK_ANSI_RightBracket, "-": kVK_ANSI_Minus,
            "=": kVK_ANSI_Equal, "`": kVK_ANSI_Grave, "\\": kVK_ANSI_Backslash,
        ]
        if let c = special[n] { return UInt16(c) }
        if n.filter(\.isLetter) == "missioncontrol" { return UInt16(missionControl) }
        let letters: [Character: Int] = [
            "a": kVK_ANSI_A, "b": kVK_ANSI_B, "c": kVK_ANSI_C, "d": kVK_ANSI_D, "e": kVK_ANSI_E, "f": kVK_ANSI_F,
            "g": kVK_ANSI_G, "h": kVK_ANSI_H, "i": kVK_ANSI_I, "j": kVK_ANSI_J, "k": kVK_ANSI_K, "l": kVK_ANSI_L,
            "m": kVK_ANSI_M, "n": kVK_ANSI_N, "o": kVK_ANSI_O, "p": kVK_ANSI_P, "q": kVK_ANSI_Q, "r": kVK_ANSI_R,
            "s": kVK_ANSI_S, "t": kVK_ANSI_T, "u": kVK_ANSI_U, "v": kVK_ANSI_V, "w": kVK_ANSI_W, "x": kVK_ANSI_X,
            "y": kVK_ANSI_Y, "z": kVK_ANSI_Z, "0": kVK_ANSI_0, "1": kVK_ANSI_1, "2": kVK_ANSI_2, "3": kVK_ANSI_3,
            "4": kVK_ANSI_4, "5": kVK_ANSI_5, "6": kVK_ANSI_6, "7": kVK_ANSI_7, "8": kVK_ANSI_8, "9": kVK_ANSI_9,
        ]
        if n.count == 1, let ch = n.first, let c = letters[ch] { return UInt16(c) }
        return nil
    }

    /// Paste text through the clipboard, restoring the previous contents afterwards.
    public static func paste(_ text: String) {
        let count = lend(.general, text)
        key(UInt16(kVK_ANSI_V), flags: .maskCommand)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { giveBack(.general, count) }
    }

    private static let lendLock = NSLock()
    /// The clipboard's own contents while it carries pasted text, and the change count that text gave it.
    private static var lent: (items: [NSPasteboardItem], count: Int)?

    /// Puts text on the clipboard, keeping what was there. A second paste before the first is
    /// given back keeps the original contents, not the first paste's text.
    static func lend(_ pb: NSPasteboard, _ text: String) -> Int {
        lendLock.withLock {
            var saved = lent?.items ?? []
            if lent?.count != pb.changeCount {
                saved = pb.pasteboardItems?.map { item in
                    let copy = NSPasteboardItem()
                    for t in item.types { if let d = item.data(forType: t) { copy.setData(d, forType: t) } }
                    return copy
                } ?? []
            }
            pb.clearContents()
            pb.setString(text, forType: .string)
            lent = (saved, pb.changeCount)
            return pb.changeCount
        }
    }

    /// Unless a later paste is using it, or something else was copied since.
    static func giveBack(_ pb: NSPasteboard, _ count: Int) {
        lendLock.withLock {
            guard let l = lent, l.count == count else { return }
            lent = nil
            guard pb.changeCount == count else { return }
            pb.clearContents()
            if !l.items.isEmpty { pb.writeObjects(l.items) }
        }
    }
}
