import AppKit
import CoreGraphics
import ScreenCaptureKit

/// Single-frame capture of the frontmost app's main window (vision fallback).
public enum Capture {
    public static var hasPermission: Bool { CGPreflightScreenCaptureAccess() }

    public static func requestPermission() { CGRequestScreenCaptureAccess() }

    /// Returns PNG data and the window frame in global (top-left origin) points.
    public static func window(pid: pid_t, maxWidth: Int = 1280) async throws -> (Data, CGRect) {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let windows = content.windows.filter {
            $0.owningApplication?.processID == pid && $0.isOnScreen && $0.windowLayer == 0 && $0.frame.width > 80
        }
        guard let win = windows.max(by: { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }) else {
            throw VoxdomError.failed("no visible window to capture")
        }
        let filter = SCContentFilter(desktopIndependentWindow: win)
        let cfg = SCStreamConfiguration()
        let scale = min(1.0, Double(maxWidth) / Double(win.frame.width))
        cfg.width = Int(win.frame.width * scale)
        cfg.height = Int(win.frame.height * scale)
        cfg.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
        let rep = NSBitmapImageRep(cgImage: image)
        guard let png = rep.representation(using: .png, properties: [:]) else {
            throw VoxdomError.failed("could not encode PNG")
        }
        return (png, win.frame)
    }
}
