import Carbon.HIToolbox
import CoreGraphics
import Foundation

/// Global push-to-talk on a modifier key (default: Right Option; with Shift held: dictation), plus
/// Return/Escape capture while a confirmation is pending.
public final class Hotkey {
    public var keyCode: Int64 = Int64(kVK_RightOption)
    public var minHold: TimeInterval = 0.25
    public var onDown: ((_ dictate: Bool) -> Void)?
    public var onUp: ((TimeInterval) -> Void)?
    public var onConfirmKey: ((Bool) -> Void)?
    public var onEscape: (() -> Void)?
    /// When true, Return/Escape are swallowed and reported via onConfirmKey.
    public var capturingConfirm = false { didSet { if capturingConfirm { askedAt = now() } } }
    /// A Return this soon after a question came up was meant for something else: it isn't a yes.
    static let readFirst: TimeInterval = 0.5
    var now: () -> Date = Date.init
    private var askedAt = Date.distantPast

    private var tap: CFMachPort?
    private var down: Date?

    public init() {}

    public var isRunning: Bool { tap != nil }

    public func start() -> Bool {
        let mask = (1 << CGEventType.flagsChanged.rawValue) | (1 << CGEventType.keyDown.rawValue)
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        guard let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap,
                                          eventsOfInterest: CGEventMask(mask), callback: { _, type, event, refcon in
            let me = Unmanaged<Hotkey>.fromOpaque(refcon!).takeUnretainedValue()
            return me.handle(type, event)
        }, userInfo: refcon) else { return false }
        self.tap = tap
        let src = CFMachPortCreateRunLoopSource(nil, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
        return true
    }

    func handle(_ type: CGEventType, _ event: CGEvent) -> Unmanaged<CGEvent>? {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let tap { CGEvent.tapEnable(tap: tap, enable: true) }
            return Unmanaged.passUnretained(event)
        }
        let code = event.getIntegerValueField(.keyboardEventKeycode)
        if type == .flagsChanged && code == keyCode {
            // Once it's down, the next change of this key is its release, whatever else is held
            // (with the other Option key also down, the Option flag stays set).
            if down == nil, event.flags.contains(.maskAlternate) {
                down = Date()
                let dictate = event.flags.contains(.maskShift)
                DispatchQueue.main.async { self.onDown?(dictate) }
            } else if let d = down {
                down = nil
                let held = Date().timeIntervalSince(d)
                DispatchQueue.main.async { self.onUp?(held) }
            }
            return Unmanaged.passUnretained(event)
        }
        if type == .keyDown {
            if capturingConfirm && (code == Int64(kVK_Return) || code == Int64(kVK_Escape)) {
                let yes = code == Int64(kVK_Return)
                // Nor is a key that is being held down. Esc (no) counts at once.
                let meant = event.getIntegerValueField(.keyboardEventAutorepeat) == 0
                    && (!yes || now().timeIntervalSince(askedAt) >= Self.readFirst)
                if meant { DispatchQueue.main.async { self.onConfirmKey?(yes) } }
                return nil  // swallow: never let Return reach the app while confirming
            }
            // Not the Escape Voxdom presses itself: that would stop its own command.
            if code == Int64(kVK_Escape) && down == nil && event.getIntegerValueField(.eventSourceUnixProcessID) != Int64(getpid()) {
                DispatchQueue.main.async { self.onEscape?() }
            }
        }
        return Unmanaged.passUnretained(event)
    }
}
