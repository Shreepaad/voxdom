import AppKit
import ApplicationServices

/// Waits until an app's UI stops changing, using AXObserver notifications.
public final class Settle {
    static let notifications = [kAXValueChangedNotification, kAXFocusedUIElementChangedNotification,
                                kAXWindowCreatedNotification, kAXUIElementDestroyedNotification,
                                kAXSelectedChildrenChangedNotification, kAXTitleChangedNotification,
                                kAXMenuOpenedNotification, kAXMenuClosedNotification, kAXCreatedNotification,
                                kAXLayoutChangedNotification, kAXSelectedRowsChangedNotification,
                                kAXFocusedWindowChangedNotification, kAXMainWindowChangedNotification]

    /// Blocks the calling (non-main) thread until `quiet` seconds pass without
    /// a notification, or `timeout` elapses. Observers run on the main run loop.
    public static func wait(pid: pid_t, quiet: TimeInterval = 0.2, timeout: TimeInterval = 1.5) {
        let lock = NSLock()
        var last = Date()
        var observer: AXObserver?
        let box = Unmanaged.passRetained(Ticker { lock.lock(); last = Date(); lock.unlock() })

        let setup = {
            let cb: AXObserverCallback = { _, _, _, refcon in
                guard let refcon else { return }
                Unmanaged<Ticker>.fromOpaque(refcon).takeUnretainedValue().tick()
            }
            guard AXObserverCreate(pid, cb, &observer) == .success, let observer else { return }
            let appEl = AXUIElementCreateApplication(pid)
            for n in notifications {
                AXObserverAddNotification(observer, appEl, n as CFString, box.toOpaque())
            }
            CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode)
        }
        if Thread.isMainThread { setup() } else { DispatchQueue.main.sync(execute: setup) }

        let start = Date()
        usleep(80_000)  // let the first wave of changes begin
        while Date().timeIntervalSince(start) < timeout {
            lock.lock(); let idle = Date().timeIntervalSince(last); lock.unlock()
            if idle >= quiet { break }
            if Thread.isMainThread { RunLoop.current.run(until: Date().addingTimeInterval(0.03)) } else { usleep(30_000) }
        }
        let teardown = {
            if let observer {
                CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode)
            }
            box.release()
        }
        if Thread.isMainThread { teardown() } else { DispatchQueue.main.sync(execute: teardown) }
    }

    final class Ticker {
        let fn: () -> Void
        init(_ fn: @escaping () -> Void) { self.fn = fn }
        func tick() { fn() }
    }
}
