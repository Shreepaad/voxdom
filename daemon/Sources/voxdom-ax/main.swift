import AppKit
import VoxdomKit

// voxdom-ax: test the native accessibility layer without the engine.
//
//   voxdom-ax check                     permission status
//   voxdom-ax dump [--app NAME] [--json]
//   voxdom-ax do [--app NAME] TOOL [ID] [TEXT...]   e.g. do click 4 | do type 3 hello | do menu_search "New Note"
//   voxdom-ax menus [--app NAME]        list all menu items
//   voxdom-ax selection
//   voxdom-ax hud-preview [OUT.png] | inspector-preview [OUT.png]   render sample UI to a PNG

func usage() -> Never {
    print("usage: voxdom-ax check | dump [--app NAME] [--json] | do [--app NAME] TOOL [ID] [TEXT] | menus [--app NAME] | selection | hud-preview [OUT.png] | inspector-preview [OUT.png]")
    exit(2)
}

var args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else { usage() }
args.removeFirst()

var appName: String?
if let i = args.firstIndex(of: "--app"), i + 1 < args.count {
    appName = args[i + 1]
    args.removeSubrange(i...(i + 1))
}
let asJSON = args.contains("--json")
args.removeAll { $0 == "--json" }

func targetPid() -> pid_t? {
    guard let appName else {
        // The terminal running this tool is frontmost; use the app that was in front before it.
        let own = NSWorkspace.shared.frontmostApplication?.processIdentifier
        let candidates = NSWorkspace.shared.runningApplications.filter {
            $0.activationPolicy == .regular && $0.processIdentifier != own
        }
        return candidates.first?.processIdentifier
    }
    let app = NSWorkspace.shared.runningApplications.first {
        ($0.localizedName ?? "").lowercased() == appName.lowercased()
    }
    if app == nil {
        _ = AXActions(scraper: AXScraper()).execute(["tool": "open_app", "text": appName], pid: nil)
        return NSWorkspace.shared.frontmostApplication?.processIdentifier
    }
    app?.activate()
    usleep(400_000)
    return app?.processIdentifier
}

switch cmd {
case "check":
    print("accessibility:", AX.isTrusted(prompt: true) ? "granted" : "NOT granted (System Settings > Privacy & Security > System & App Protection Override)")
    print("screen recording:", Capture.hasPermission ? "granted" : "not granted (only needed for the vision fallback)")
case "dump":
    guard AX.isTrusted() else { print("Accessibility permission not granted; run `voxdom-ax check`"); exit(1) }
    let scraper = AXScraper()
    do {
        let s = try scraper.snapshot(pid: targetPid())
        if asJSON {
            let d = try JSONSerialization.data(withJSONObject: s.json(), options: [.prettyPrinted])
            print(String(data: d, encoding: .utf8)!)
        } else {
            print(s.text)
            FileHandle.standardError.write("\n--- \(s.elements.count) elements · \(s.nodeCount) nodes · ~\(s.text.count / 4) tokens · \(Int(s.ms)) ms\n".data(using: .utf8)!)
        }
    } catch { print("error: \(error)"); exit(1) }
case "do":
    guard AX.isTrusted() else { print("Accessibility permission not granted"); exit(1) }
    guard let tool = args.first else { usage() }
    let scraper = AXScraper()
    let pid = targetPid()
    do { _ = try scraper.snapshot(pid: pid) } catch { print("error: \(error)"); exit(1) }
    var action: [String: Any] = ["tool": tool]
    var rest = Array(args.dropFirst())
    if let f = rest.first, let id = Int(f) { action["element_id"] = id; rest.removeFirst() }
    action["text"] = rest.joined(separator: " ")
    if tool == "key" { action["keys"] = rest.joined(separator: " ") }
    let r = AXActions(scraper: scraper).execute(action, pid: pid)
    print(r.ok ? "ok: \(r.detail)" : "failed: \(r.detail)")
    if let pid { Settle.wait(pid: pid) }
case "menus":
    guard let pid = targetPid() else { exit(1) }
    for e in AXActions(scraper: AXScraper()).menuEntries(pid: pid) {
        print((e.enabled ? "" : "(disabled) ") + e.path.joined(separator: " > "))
    }
case "selection":
    print(AXActions.selection())
case "hud-preview":
    let out = args.first ?? "hud-preview.png"   // the command itself was already removed from args
    MainActor.assumeIsolated {
        do { try HUDPreview.render(to: out); print("wrote \(out)") } catch { print("failed: \(error)"); exit(1) }
    }
case "inspector-preview":
    let out = args.first ?? "inspector-preview.png"
    MainActor.assumeIsolated {
        do { try InspectorPreview.render(to: out); print("wrote \(out)") } catch { print("failed: \(error)"); exit(1) }
    }
default:
    usage()
}
