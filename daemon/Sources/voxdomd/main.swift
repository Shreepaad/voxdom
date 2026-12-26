import AppKit
import AVFoundation
import os
import ServiceManagement
import VoxdomKit

/// voxdomd: the menu-bar daemon. Owns macOS permissions, push-to-talk, mic and
/// speaker, the accessibility layer, the HUD, and supervises the Python engine.
final class Daemon: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let link = EngineLink()
    let hud = HUD()
    let inspector = InspectorWindow()
    let hotkey = Hotkey()
    let mic = AudioIn()
    var micStartMs: Double = 0
    let recording = Recording()
    var liveTask: Task<Void, Never>?
    var dictating = false   // the key is held with Shift: write what's said instead of doing it
    var dictation = Dictation()   // main thread only
    var lastState: [String: Any] = [:]
    /// Live transcription while the key is held: needs 0.6 s of audio, refreshed every 0.3 s.
    static let liveInterval: UInt64 = 300_000_000
    let speaker = AudioOut()
    /// Phrases being synthesized, in order; bumping `sayGeneration` drops the ones not yet played.
    var sayTail: Task<Void, Never>?
    /// Phrases sent by the engine and not yet handed to the speaker (main thread only).
    var sayPending = 0
    let sayGeneration = OSAllocatedUnfairLock(initialState: 0)
    let scraper = AXScraper()
    lazy var actions = AXActions(scraper: scraper)
    let axQueue = DispatchQueue(label: "voxdom.ax")
    var follow = FrontFollow()   // axQueue only
    var statusItem: NSStatusItem!
    var engineProc: Process?
    var quitting = false
    var recentApps: [FrontApp] = []
    var busy = false
    var engineReady = false   // the model is loaded (the engine accepts the connection ~10 s earlier)
    let config = Config.load()
    let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    var engineStarted = Date.distantPast
    var engineFailures = 0

    // MARK: - Launch

    /// Keeps trying to install the push-to-talk tap until Accessibility is granted,
    /// so no relaunch is needed after granting it. Writes status for debugging.
    func startHotkey() {
        let ok = hotkey.start()
        refreshPermissions()
        if ok {
            if hud.model.phase == .error { hud.set(.idle) }
            updateStatus(engineReady ? "Ready: hold Right Option to talk" : "Loading…")
            return
        }
        hud.set(.error, line: "Allow Voxdom in Settings › Privacy & Security › System & App Protection Override")
        updateStatus("Waiting for Accessibility permission")
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.startHotkey() }
    }

    func writeStatus(_ s: [String: Any]) {
        var d = s
        d["pid"] = ProcessInfo.processInfo.processIdentifier
        d["time"] = ISO8601DateFormatter().string(from: Date())
        let url = Config.home.appendingPathComponent("state/daemon.json")
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let data = try? JSONSerialization.data(withJSONObject: d) { try? data.write(to: url) }
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        setupStatusItem()
        // `kill -TERM` (used by scripts/install.sh) quits cleanly and stops the engine too.
        signal(SIGTERM, SIG_IGN)
        termSource.setEventHandler { [weak self] in self?.quit() }
        termSource.resume()
        let trusted = AX.isTrusted(prompt: true)
        if !trusted { hud.set(.error, line: "Grant Accessibility in System Settings, then relaunch Voxdom") }
        AudioIn.requestPermission { ok in
            if !ok { self.hud.set(.error, line: "Microphone access denied") }
            else { DispatchQueue.main.async { self.mic.prepare() } }
        }
        startHotkey()
        hotkey.onDown = { [weak self] dictate in self?.pttDown(dictate: dictate) }
        hotkey.onUp = { [weak self] held in self?.pttUp(held) }
        hotkey.onConfirmKey = { [weak self] ok in self?.link.send(["type": "confirm", "ok": ok]) }
        hotkey.onEscape = { [weak self] in
            guard let self, self.busy || self.speaker.isPlaying else { return }
            Stop.ask()
            self.stopSaying()
            self.link.send(["type": "cancel"])
        }
        hud.setPart("Language model", .loading)
        hud.setPart("Speech recognition", .loading)
        hud.setPart("Voice", .loading)
        hud.onConfirm = { [weak self] ok in self?.link.send(["type": "confirm", "ok": ok]) }
        mic.onChunk = { [weak self] d in self?.recording.append(pcm16: d) }
        Task.detached { [weak self] in
            do {
                let s = try await Transcriber.shared.load()
                NSLog("voxdom: speech model ready in %.1fs (Neural Engine)", s)
                self?.hud.setPart("Speech recognition", .ready)
            } catch {
                NSLog("voxdom: speech model failed to load: %@", "\(error)")
                self?.hud.setPart("Speech recognition", .failed)
            }
            do { try await Transcriber.shared.loadNames() } catch { NSLog("voxdom: names model failed to load: %@", "\(error)") }
            do {
                let s = try await Voice.shared.load()
                NSLog("voxdom: voice ready in %.1fs (Neural Engine)", s)
                self?.hud.setPart("Voice", .ready)
            } catch {
                NSLog("voxdom: voice failed to load: %@", "\(error)")   // replies still show on the HUD
                self?.hud.setPart("Voice", .failed)
            }
        }
        mic.onLevel = { [weak self] l in self?.hud.setLevel(l) }
        mic.onLive = { [weak self] ms in
            self?.micStartMs = ms
            self?.hud.setMicLive(true)
        }
        speaker.onIdle = { [weak self] in
            DispatchQueue.main.async {
                guard let self, self.sayPending == 0 else { return }   // more phrases on the way
                self.hud.setSpeaking(false)   // finished reading out: the card can fade
            }
        }

        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(appActivated(_:)),
                                                          name: NSWorkspace.didActivateApplicationNotification, object: nil)
        link.onFrame = { [weak self] m in
            guard let self else { return }
            if m["type"] as? String == "request" {
                let asks = Stop.asks
                self.axQueue.async { Stop.begin(asks); self.serve(m) }
            } else { DispatchQueue.main.async { self.handle(m) } }
        }
        inspector.onVisibilityChange = { [weak self] on in self?.link.send(["type": "inspector", "on": on]) }
        link.onConnect = { [weak self] in
            guard let self else { return }
            // A restarted engine starts with the inspector off: tell it again.
            DispatchQueue.main.async { if self.inspector.isOpen { self.link.send(["type": "inspector", "on": true]) } }
            self.updateStatus("Loading the language model…")
        }
        link.onDisconnect = { [weak self] in
            guard let self else { return }
            self.updateStatus("Engine disconnected")
            self.hud.setPart("Language model", .loading)
            DispatchQueue.main.async {
                self.engineReady = false
                self.hotkey.capturingConfirm = false   // nobody is asking any more: give Return and Esc back
                let unwritten = self.dictation.takeUnwritten()
                _ = self.dictation.end()
                if !unwritten.isEmpty, !self.quitting { self.keepDictation(unwritten) }
                else if self.busy, !self.quitting { self.hud.set(.error, line: "The engine stopped. Restarting it…") }
                self.busy = false
            }
            // If the engine we were talking to wasn't ours (or died), start our own.
            if self.config.autostartEngine { self.superviseEngine() }
        }
        link.start()
        if config.autostartEngine { superviseEngine() }
        if !trusted { hud.set(.idle, line: "Needs Accessibility permission") }
    }

    @objc func appActivated(_ note: Notification) {
        guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
              app.processIdentifier != ProcessInfo.processInfo.processIdentifier,
              let f = FrontApp.of(pid: app.processIdentifier) else { return }
        recentApps.removeAll { $0.pid == f.pid }
        recentApps.insert(f, at: 0)
        if recentApps.count > 10 { recentApps.removeLast() }
    }

    static let terminals: Set<String> = ["com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty",
                                         "dev.warp.Warp-Stable", "net.kovidgoyal.kitty", "io.alacritty"]

    /// The app the user means: the frontmost one, skipping terminals when asked from the CLI.
    func contextApp(skipTerminals: Bool) -> FrontApp? {
        let front = FrontApp.current()
        if !skipTerminals || !(front.map { Self.terminals.contains($0.bundle) } ?? true) { return front }
        return recentApps.first { !Self.terminals.contains($0.bundle) }
    }

    func context(_ app: FrontApp?) -> [String: Any] {
        guard let app else { return [:] }
        return ["app": app.name, "bundle": app.bundle, "pid": Int(app.pid)]
    }

    // MARK: - Push to talk

    func pttDown(dictate: Bool) {
        // Still starting: show what's loading instead of an error.
        guard engineReady, Transcriber.shared.isReady else { hud.keepVisible(); return }
        // A question is waiting for Return or Esc: it stays in view, and nothing is recorded.
        if dictate, hotkey.capturingConfirm { hud.keepVisible(); return }
        dictating = dictate
        if !dictate {
            let waited = dictation.on
            endDictation()
            if waited, hotkey.capturingConfirm { return }   // a question that waited: read it before answering
        }
        hud.begin(dictating: dictate)
        recording.reset()
        Task.detached { await Transcriber.shared.favour([]) }   // those of the last screen
        // Mic first: every millisecond before it runs is speech that gets cut off.
        do { try mic.start() } catch { hud.set(.error, line: "Mic error: \(error.localizedDescription)"); return }
        stopSaying()
        if dictate {   // a running command goes on
            let state = lastState["state"] as? String ?? "idle"
            dictation.begin(resume: busy && !["listening", "confirm"].contains(state) ? lastState : nil)
            hud.set(.listening)
            startLiveTranscription()
            return
        }
        Stop.ask()   // a tap stops what's running, a new command replaces it
        axQueue.async { self.follow.reset() }
        link.send(["type": "ptt_down", "context": context(contextApp(skipTerminals: false))])
        hud.set(.listening)
        startLiveTranscription()
    }

    /// Re-transcribe everything said so far while the key is held, and show it on the HUD.
    /// On the Neural Engine, so it never waits for (or slows) the model on the GPU.
    func startLiveTranscription() {
        liveTask?.cancel()
        let rec = recording
        liveTask = Task.detached { [weak self] in
            var last = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: Daemon.liveInterval)
                let s = rec.snapshot()
                if s.count < 9600 || s.count - last < 4000 { continue }   // 0.6 s, then 0.25 s more
                last = s.count
                let text = await Transcriber.shared.transcribe(s)
                if Task.isCancelled { return }
                rec.setPartial(count: s.count, text: text)
                if !text.isEmpty { DispatchQueue.main.async { self?.hud.setHeard(text, live: true) } }
            }
        }
    }

    func pttUp(_ held: TimeInterval) {
        guard mic.running else { return }   // the key went down while still loading: nothing was recorded
        mic.stop()
        hud.setLevel(0)
        if held < hotkey.minHold {
            // A tap, not a hold: treat as "stop".
            liveTask?.cancel()
            if !dictating { link.send(["type": "cancel"]) }
            hud.set(.idle, line: "")
            if !dictation.waiting() { endDictation() }
            return
        }
        let live = liveTask
        liveTask = nil
        live?.cancel()
        let rec = recording, micMs = micStartMs.rounded(), dictate = dictating
        hud.set(.transcribing)
        Task.detached { [weak self] in
            let t0 = Date()
            await live?.value   // a live pass in flight may already cover everything
            let samples = rec.snapshot()
            var text = "", reused = false
            if let p = rec.latestPartial(), SpeechGate.onlySilenceAfter(samples, start: p.count) {
                text = p.text
                reused = true
            } else {
                text = await Transcriber.shared.transcribe(samples)
            }
            let ms = (Date().timeIntervalSince(t0) * 1000).rounded()
            if dictate {
                DispatchQueue.main.async { self?.write(text) }
                return
            }
            guard self?.engineReady == true else {
                self?.hud.set(.error, line: "The engine is restarting. Say that again in a moment.")
                return
            }
            self?.link.send(["type": "ptt_up", "mic_start_ms": micMs, "text": text, "stt_ms": ms,
                             "reused_live": reused, "audio_s": (Double(samples.count) / 160).rounded() / 100])
        }
    }

    // MARK: - Dictation

    /// The engine tidies what was said and asks for it to be written; without one it's written as heard.
    func write(_ text: String) {
        hud.setHeard(text, live: false)
        guard engineReady else {
            let terminal = Self.terminals.contains(FrontApp.current()?.bundle ?? "")
            axQueue.async {
                let r = text.isEmpty ? ActionResult(false, "Didn't hear anything") : AXActions.insert(text, terminal: terminal)
                DispatchQueue.main.async { self.wrote(r.ok, r.detail) }
            }
            return
        }
        let id = dictation.send(text)
        link.send(["type": "dictation", "text": text])
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [self] in
            if dictation.waiting(id) { keepDictation(dictation.takeUnwritten()); endDictation() }
        }
    }

    func wrote(_ ok: Bool, _ detail: String) {
        // Talking again, or a command was started since: that has the card; only a failure gets a line.
        guard dictating, !mic.running, !dictation.waiting() else { if !ok { hud.setLine(detail) }; return }
        hud.set(ok ? .done : .error, line: ok ? "" : detail)
        endDictation()
    }

    /// The engine never wrote it: don't lose what was said.
    func keepDictation(_ text: String) {
        if !text.isEmpty { AXActions.copy(text) }
        hud.set(.error, line: "The engine didn't answer." + (text.isEmpty ? "" : " Copied: click where it goes and press ⌘V"))
    }

    /// Back to the command that was running meanwhile, if any.
    func endDictation() {
        for m in dictation.end() {
            handle(m)
            if m["type"] as? String == "confirm_request" { link.send(["type": "confirm_shown", "shown": true]) }
        }
    }

    // MARK: - Speaking

    /// Synthesize on the Neural Engine and play, in the order the engine sent the phrases.
    /// The next phrase is synthesized while this one plays. Main thread only.
    func say(_ text: String) {
        let gen = sayGeneration.withLock { $0 }
        let prev = sayTail
        sayPending += 1
        hud.setSpeaking(true)
        sayTail = Task.detached { [weak self] in
            await prev?.value
            guard let self else { return }
            let samples = self.sayGeneration.withLock({ $0 }) == gen ? await Voice.shared.synth(text) : []
            let data = samples.withUnsafeBufferPointer { Data(buffer: $0) }
            DispatchQueue.main.async {
                self.sayPending = max(0, self.sayPending - 1)
                guard !data.isEmpty, self.sayGeneration.withLock({ $0 }) == gen else {
                    if self.sayPending == 0 && !self.speaker.isPlaying { self.hud.setSpeaking(false) }
                    return
                }
                if self.hud.model.line.isEmpty { self.hud.setLine(text) }
                self.hud.keepVisible()
                self.speaker.play(data)
            }
        }
    }

    /// Stop talking now: what's playing, and every phrase not yet played.
    func stopSaying() {
        sayGeneration.withLock { $0 += 1 }
        speaker.stop()
        hud.setSpeaking(false)
    }

    // MARK: - Engine messages

    /// Main thread only.
    func handle(_ m: [String: Any]) {
        let type = m["type"] as? String ?? ""
        if type == "names" {   // on screen when the key went down
            guard !dictating else { return }
            let names = m["names"] as? [String] ?? [], rec = recording
            Task.detached {
                await Transcriber.shared.favour(names)
                rec.forgetPartial()   // heard without them
            }
            return
        }
        if dictation.holds(m) {
            // Its time limit waits until you can see it (see endDictation).
            if type == "confirm_request" { link.send(["type": "confirm_shown", "shown": false]) }
            return
        }
        if type.hasPrefix("inspect_") || type == "agent_done" || type == "transcript" {
            // The inspector shows these live (in memory only); its model lives on the main thread.
            DispatchQueue.main.async {
                if type.hasPrefix("inspect_") || self.inspector.isOpen { self.inspector.model.handle(m) }
            }
            if type.hasPrefix("inspect_") { return }
        }
        switch type {
        case "hello_ok":
            engineReady = true
            hud.setPart("Language model", .ready)
            updateStatus("Ready: hold Right Option to talk")
        case "state":
            let s = m["state"] as? String ?? "idle"
            busy = !["idle"].contains(s)
            lastState = m
            if s == "idle" && speaker.isPlaying { return }  // keep showing the result while it's read out
            hud.set(HUDModel.Phase(rawValue: s) ?? .thinking)
        case "transcript":
            let text = m["text"] as? String ?? ""
            hud.setHeard(text, live: false)
            if text.isEmpty { hud.set(.idle, line: "Didn't hear anything") }
        case "action_planned":
            if let a = m["action"] as? [String: Any], let d = describe(a, target: m["target"] as? String) { hud.addStep(d) }
        case "action_result":
            hud.finishStep(ok: (m["ok"] as? Bool) ?? true)
        case "highlight":
            if let r = m["rect"] as? [Double] { hud.flash(r, label: hud.model.steps.last?.text) }
        case "confirm_request":
            hotkey.capturingConfirm = true
            hud.set(.confirm, line: (m["reason"] as? String ?? "").prefix(1).uppercased() + (m["reason"] as? String ?? "").dropFirst() + "?")
            if let r = m["rect"] as? [Double] { hud.flash(r, color: .systemRed, duration: 4, label: "Needs your OK") }
        case "confirm_result":
            hotkey.capturingConfirm = false
        case "dictated":
            dictation.written()
            if dictating, !mic.running { hud.setHeard(m["text"] as? String ?? "", live: false) }
            wrote(m["ok"] as? Bool ?? false, m["detail"] as? String ?? "")
        case "audio_stop": stopSaying()
        case "say": if !mic.running { say(m["text"] as? String ?? "") }   // never talk into the open mic
        case "agent_done":
            let status = m["status"] as? String ?? ""
            let speech = m["speech"] as? String ?? ""
            switch status {
            case "done", "answer": hud.set(.done, line: speech)
            case "ask_user": hud.set(.done, line: speech)
            case "cancelled": hud.set(.idle, line: speech.isEmpty ? "Stopped" : speech)
            default: hud.set(.error, line: speech.isEmpty ? "Couldn't finish that" : speech)
            }
        case "error": hud.set(.error, line: m["message"] as? String ?? "error")
        default: break
        }
    }

    /// A short, human description of a planned action, e.g. Clicking “Send”.
    func describe(_ a: [String: Any], target: String?) -> String? {
        let tool = a["tool"] as? String ?? ""
        let text = (a["text"] as? String).map { $0.count > 40 ? String($0.prefix(40)) + "…" : $0 }
        var name = target
        if name == nil, let id = a["element_id"] as? Int, let el = scraper.last?.elements[id] { name = el.name }
        let q = { (s: String?) in s.map { "“\($0)”" } ?? "" }
        switch tool {
        case "click": return "Clicking \(q(name ?? text))"
        case "double_click": return "Opening \(q(name))"
        case "type", "type_submit": return "Typing \(q(text))" + (name.map { " into “\($0)”" } ?? "")
        case "select": return "Choosing \(q(text))" + (name.map { " in “\($0)”" } ?? "")
        case "key": return "Pressing \(prettyKeys(text ?? ""))"
        case "scroll": return "Scrolling \(text ?? "down")"
        case "find": return "Finding \(q(text))"
        case "navigate": return "Opening \(text.flatMap { URL(string: $0)?.host } ?? text ?? "page")"
        case "search":
            let parts = (a["text"] as? String ?? "").components(separatedBy: "\"")
            let site = parts.first?.trimmingCharacters(in: .whitespaces) ?? ""
            let words = parts.count > 1 ? parts[1] : (text ?? "")
            return "Searching " + (site.isEmpty ? "" : site.capitalized + " for ") + "“\(words)”"
        case "create": return "Creating a new \(text ?? "document")"
        case "read": return text.map { $0.isEmpty ? "Reading the page" : "Reading from “\($0)”" } ?? "Reading the page"
        case "right_click": return "Right-clicking \(q(name))"
        case "hover": return "Pointing at \(q(name))"
        case "copy": return (text ?? "").isEmpty ? "Copying the selection" : "Copying to the clipboard"
        case "drag": return "Dragging \(name.map { "“\($0)”" } ?? "")"
        case "back": return "Going back"
        case "new_tab": return "Opening a new tab"
        case "each": return (a["do"] == nil || a["do"] is NSNull ? "Checking each: " : "For each: ") + (text ?? "")
        case "open_tabs": return "Opening links in new tabs"
        case "read_tabs": return "Reading other tabs"
        case "switch_tab": return "Switching to \(q(name ?? text))"
        case "close_tabs": return "Closing tabs"
        case "menu_search": return "Menu › \(text ?? "")"
        case "open_app": return "Opening \(text ?? "app")"
        case "quit_app": return "Quitting \(text.flatMap { $0.isEmpty ? nil : $0 } ?? "the app")"
        case "look", "click_point": return "Looking at the screen"
        case "replace_selection": return "Rewriting the selection"
        default: return nil  // done / answer / ask_user: their speech is shown instead
        }
    }

    func prettyKeys(_ combo: String) -> String {
        let map = ["meta": "⌘", "cmd": "⌘", "command": "⌘", "alt": "⌥", "option": "⌥", "ctrl": "⌃", "control": "⌃",
                   "shift": "⇧", "enter": "↩", "return": "↩", "escape": "esc", "tab": "⇥", "backspace": "⌫",
                   "up": "↑", "down": "↓", "left": "←", "right": "→"]
        return combo.split(separator: "+").map { k in map[k.lowercased()] ?? k.uppercased() }.joined()
    }

    /// Accessibility requests from the engine (run off the main thread).
    func serve(_ m: [String: Any]) {
        let id = m["id"] ?? 0
        let req = m["request"] as? String ?? ""
        let pid = (m["pid"] as? NSNumber).map { pid_t($0.int32Value) }
        var reply: [String: Any] = ["type": "reply", "id": id]
        guard AX.isTrusted() || ["frontmost", "task_app"].contains(req) else {
            reply["error"] = "Accessibility permission not granted to Voxdom"
            link.send(reply)
            return
        }
        switch req {
        case "frontmost":
            follow.reset()
            reply["context"] = context(contextApp(skipTerminals: true))
        case "task_app":   // the only place that decides which app a command is in (see FrontFollow)
            let front = FrontApp.current()?.pid
            let task = pid.map { follow.target(pinned: $0) } ?? front ?? contextApp(skipTerminals: true)?.pid
            if let task { reply["pid"] = Int(task) }
            reply["front"] = Int(front ?? 0)
        case "ax_snapshot":
            do {
                let target = pid ?? contextApp(skipTerminals: true)?.pid
                let page = (m["skip_url"] as? String).map { (url: $0, title: m["skip_title"] as? String ?? "") }
                reply.merge(try scraper.snapshot(pid: target, skipPage: page).json()) { $1 }
                reply["apps"] = FrontApp.running()
            } catch { reply["error"] = "\(error)" }
        case "ax_action":
            follow.actionBegins()
            // Record what the app reports while the action runs and settles (see ax_settle).
            if let p = pid ?? scraper.last?.pid { AXEvents.shared.begin(pid: p, refs: scraper.last?.refs ?? [:]) }
            let r = actions.execute(m["action"] as? [String: Any] ?? [:], pid: pid)
            reply.merge(r.json) { $1 }
            reply["front"] = Int(FrontApp.current()?.pid ?? 0)
        case "action_begins":   // an action done through the browser extension
            follow.actionBegins()
        case "action_over":
            follow.actionOver()
        case "ax_settle":
            if let p = pid ?? scraper.last?.pid {
                Settle.wait(pid: p, quiet: Double(m["quiet_ms"] as? Int ?? 200) / 1000,
                            timeout: Double(m["timeout_ms"] as? Int ?? 1500) / 1000)
            }
            reply["events"] = AXEvents.shared.end()
            reply["ok"] = true
        case "ax_shortcuts":
            reply["shortcuts"] = (pid ?? scraper.last?.pid).map { scraper.allShortcuts(pid: $0) } ?? []
        case "ax_selection":
            reply["text"] = AXActions.selection()
        case "ax_replace_selection":
            if pid != nil { actions.activateTarget(pid) }   // the selection is in the task's app
            reply.merge(AXActions.replaceSelection(m["text"] as? String ?? "").json) { $1 }
        case "insert_text":
            let front = FrontApp.current()?.bundle ?? ""
            reply.merge(AXActions.insert(m["text"] as? String ?? "", terminal: Self.terminals.contains(front)).json) { $1 }
        case "activate_app":
            let name = m["name"] as? String ?? ""
            let r = actions.execute(["tool": "open_app", "text": name], pid: nil)
            reply["ok"] = r.ok
            reply["pid"] = Int(r.launched ?? NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0)
        case "capture_window":
            guard let p = pid ?? scraper.last?.pid else { reply["error"] = "no app"; break }
            let width = m["max_width"] as? Int ?? 1280
            let shot = Capture.wait(5) {
                do {
                    let (png, frame) = try await Capture.window(pid: p, maxWidth: width)
                    return ["png_base64": png.base64EncodedString(), "frame": [frame.minX, frame.minY, frame.width, frame.height]]
                } catch {
                    if !Capture.hasPermission { Capture.requestPermission() }
                    return ["error": Capture.hasPermission ? "\(error)" : "Screen Recording permission not granted"]
                }
            }
            reply.merge(shot ?? ["error": "the window picture took too long"]) { $1 }
        default:
            reply["error"] = "unknown request \(req)"
        }
        link.send(reply)
    }

    // MARK: - Engine supervisor

    func superviseEngine() {
        DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { [weak self] in
            guard let self, !self.quitting, !self.link.connected, self.engineProc?.isRunning != true else { return }
            self.launchEngine()
        }
    }

    func launchEngine() {
        guard let cmd = config.engineCommand, let exe = cmd.first else {
            updateStatus("Engine not configured (~/.voxdom/config.json)")
            return
        }
        // The engine lives wherever the repo is (often ~/Documents). Reading it from the
        // app itself makes macOS show its normal "access your Documents folder?" prompt;
        // the engine process inherits that grant. Off the main thread: the prompt blocks.
        let venvCfg = URL(fileURLWithPath: exe).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("pyvenv.cfg")
        if Thread.isMainThread {
            DispatchQueue.global().async { self.launchEngine() }
            return
        }
        do {
            _ = try Data(contentsOf: venvCfg)
        } catch let e as NSError where e.domain == NSCocoaErrorDomain && e.code == NSFileReadNoPermissionError {
            updateStatus("Engine blocked: allow Voxdom to access the folder (Privacy & Security › Files & Folders)")
            DispatchQueue.main.async {
                self.hud.set(.error, line: "Allow Voxdom to access \(venvCfg.pathComponents.dropFirst(3).first ?? "the project") folder in Privacy & Security › Files & Folders")
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + 5) { self.launchEngine() }
            return
        } catch {}
        let p = Process()
        var env = ProcessInfo.processInfo.environment
        env["VOXDOM_PARENT_PID"] = String(ProcessInfo.processInfo.processIdentifier)
        p.environment = env
        p.executableURL = URL(fileURLWithPath: exe)
        p.arguments = Array(cmd.dropFirst())
        let logURL = Config.home.appendingPathComponent("logs/engine.log")
        try? FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        if let h = try? FileHandle(forWritingTo: logURL) { h.seekToEndOfFile(); p.standardOutput = h; p.standardError = h }
        p.terminationHandler = { [weak self] _ in
            guard let self, !self.quitting else { return }
            let quick = Date().timeIntervalSince(self.engineStarted) < 10
            self.engineFailures = quick ? self.engineFailures + 1 : 0
            let delay = min(60.0, 3.0 * pow(2.0, Double(self.engineFailures)))
            self.updateStatus(quick ? "Engine keeps crashing (see ~/.voxdom/logs/engine.log); retrying in \(Int(delay)) s"
                                    : "Engine exited; restarting in \(Int(delay)) s")
            DispatchQueue.global().asyncAfter(deadline: .now() + delay) { self.launchEngine() }
        }
        do {
            try p.run()
            engineStarted = Date()
            engineProc = p
            updateStatus("Engine starting (loading models)…")
        } catch {
            updateStatus("Could not start engine: \(error.localizedDescription)")
        }
    }

    // MARK: - Menu bar

    func setupStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.image = NSImage(systemSymbolName: "waveform.circle", accessibilityDescription: "Voxdom")
        let menu = NSMenu()
        menu.addItem(withTitle: "Starting…", action: nil, keyEquivalent: "").tag = 1
        menu.addItem(.separator())
        menu.addItem(withTitle: "Hold Right Option to talk · Esc to stop", action: nil, keyEquivalent: "")
        menu.addItem(withTitle: "Hold Shift + Right Option to dictate", action: nil, keyEquivalent: "")
        menu.addItem(withTitle: "Type a Command…", action: #selector(typeCommand), keyEquivalent: "t").target = self
        let insp = NSMenuItem(title: "Show Inspector", action: #selector(toggleInspector), keyEquivalent: "i")
        insp.target = self
        insp.tag = 4
        menu.addItem(insp)
        menu.addItem(.separator())
        menu.addItem(withTitle: "Restart Engine", action: #selector(restartEngine), keyEquivalent: "r").target = self
        let login = NSMenuItem(title: "Launch at Login", action: #selector(toggleLogin), keyEquivalent: "")
        login.target = self
        login.tag = 3
        menu.addItem(login)
        menu.addItem(withTitle: "Open Logs", action: #selector(openLogs), keyEquivalent: "l").target = self
        let permItem = NSMenuItem(title: "Permissions", action: nil, keyEquivalent: "")
        permItem.submenu = NSMenu()
        permItem.tag = 2
        menu.addItem(permItem)
        menu.delegate = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Voxdom", action: #selector(quit), keyEquivalent: "q").target = self
        statusItem.menu = menu
    }

    func updateStatus(_ s: String) {
        DispatchQueue.main.async { self.statusItem.menu?.item(withTag: 1)?.title = s }
    }

    /// Type instead of talking (quiet places, names speech keeps getting wrong).
    @objc func typeCommand() {
        guard engineReady else { hud.set(.error, line: "The engine isn't ready yet"); return }
        let ctx = context(contextApp(skipTerminals: false))   // the app you were in, before this window
        axQueue.async { self.follow.reset() }
        let previous = NSWorkspace.shared.frontmostApplication
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "What should Voxdom do?"
        alert.informativeText = "It acts on the app you were just using."
        alert.addButton(withTitle: "Go")
        alert.addButton(withTitle: "Cancel")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 340, height: 24))
        field.placeholderString = "e.g. search YouTube for lo-fi beats"
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        let response = alert.runModal()
        let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        previous?.activate()
        guard response == .alertFirstButtonReturn, !text.isEmpty else { return }
        hud.begin()
        // Give the app a moment to come back to the front before reading its screen.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [self] in
            link.send(["type": "text_command", "text": text, "context": ctx])
        }
    }

    /// Debug window: what the model sees and decides each step (live only, never saved).
    @objc func toggleInspector() { inspector.toggle() }

    @objc func toggleLogin() {
        let svc = SMAppService.mainApp
        do {
            if svc.status == .enabled { try svc.unregister() } else { try svc.register() }
        } catch {
            hud.set(.error, line: "Launch at login: \(error.localizedDescription)")
        }
    }

    @objc func restartEngine() {
        engineProc?.terminate()
        if engineProc == nil { launchEngine() }
    }

    @objc func openLogs() { NSWorkspace.shared.open(Config.home.appendingPathComponent("logs")) }

    @objc func openPermissions() {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security")!)
    }

    // MARK: - Permissions report

    /// What macOS currently allows this app. Written to ~/.voxdom/state/daemon.json
    /// and shown under the menu's Permissions submenu.
    func permissionReport() -> [(key: String, label: String, value: String, why: String)] {
        let mic: String
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: mic = "granted"
        case .denied, .restricted: mic = "denied"
        default: mic = "not asked yet"
        }
        return [
            ("accessibility", "Accessibility / App Control", AX.isTrusted(prompt: false) ? "granted" : "not granted",
             "read and operate apps; Right Option key"),
            ("microphone", "Microphone", mic, "hear your voice"),
            ("screen_recording", "Screen Recording", CGPreflightScreenCaptureAccess() ? "granted" : "not granted",
             "vision fallback in native apps (optional)"),
            ("input_monitoring", "Input Monitoring", CGPreflightListenEventAccess() ? "granted" : "not granted",
             "not needed (the key tap uses Accessibility)"),
        ]
    }

    func refreshPermissions() {
        let report = permissionReport()
        var perms: [String: String] = [:]
        for r in report { perms[r.key] = r.value }
        writeStatus(["permissions": perms, "hotkey": hotkey.isRunning])
        guard let sub = statusItem?.menu?.item(withTag: 2)?.submenu else { return }
        sub.removeAllItems()
        for r in report {
            let mark = r.value == "granted" ? "✓" : (r.key == "input_monitoring" ? "–" : "✗")
            let item = NSMenuItem(title: "\(mark)  \(r.label): \(r.value)", action: nil, keyEquivalent: "")
            item.toolTip = r.why
            sub.addItem(item)
        }
        sub.addItem(.separator())
        sub.addItem(withTitle: "Open Privacy & Security…", action: #selector(openPermissions), keyEquivalent: "").target = self
    }

    func menuWillOpen(_ menu: NSMenu) {
        refreshPermissions()
        menu.item(withTag: 3)?.state = SMAppService.mainApp.status == .enabled ? .on : .off
        menu.item(withTag: 4)?.state = inspector.isOpen ? .on : .off
    }

    func applicationWillTerminate(_ note: Notification) {
        quitting = true
        engineProc?.terminate()
    }

    @objc func quit() {
        quitting = true
        engineProc?.terminate()
        NSApp.terminate(nil)
    }
}

struct Config {
    static let home = URL(fileURLWithPath: NSString(string: "~/.voxdom").expandingTildeInPath)
    var engineCommand: [String]?
    var autostartEngine = true

    static func load() -> Config {
        var c = Config()
        let url = home.appendingPathComponent("config.json")
        if let d = try? Data(contentsOf: url), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            c.engineCommand = o["engine_command"] as? [String]
            c.autostartEngine = o["autostart_engine"] as? Bool ?? true
        }
        return c
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let daemon = Daemon()
app.delegate = daemon
app.run()
