import Foundation

/// A dictation from key press to written text. A command may be running at the same time: its
/// messages wait here meanwhile, so it neither takes the card over nor asks a question unseen.
public struct Dictation {
    public private(set) var on = false
    private var held: [[String: Any]] = []
    private var sent: [(id: Int, text: String)] = []   // with the engine, not yet written
    private var count = 0

    public init() {}

    /// `resume`: the running command's last state, shown again afterwards.
    public mutating func begin(resume: [String: Any]?) {
        if !on, let resume { held.append(resume) }
        on = true
    }

    /// True: keep this message for later.
    public mutating func holds(_ m: [String: Any]) -> Bool {
        let type = m["type"] as? String ?? ""
        guard on, !["dictated", "hello_ok", "error"].contains(type), !type.hasPrefix("inspect_") else { return false }
        // Asked and withdrawn before you saw it: everything since the question was about it.
        if type == "confirm_result", let asked = held.firstIndex(where: { $0["type"] as? String == "confirm_request" }) {
            held.removeSubrange(asked...)
            held.removeAll { $0["state"] as? String == "confirm" }
            return true
        }
        held.append(m)
        return true
    }

    public mutating func send(_ text: String) -> Int {
        count += 1
        sent.append((count, text))
        return count
    }

    public mutating func written() { if !sent.isEmpty { sent.removeFirst() } }

    /// Is the engine still to write this one (or any)?
    public func waiting(_ id: Int? = nil) -> Bool { sent.contains { id == nil || $0.id == id } }

    /// What the engine never wrote.
    public mutating func takeUnwritten() -> String {
        defer { sent = [] }
        return sent.map(\.text).filter { !$0.isEmpty }.joined(separator: " ")
    }

    /// Over: the messages that waited, oldest first.
    public mutating func end() -> [[String: Any]] {
        defer { held = [] }
        on = false
        return held
    }
}
