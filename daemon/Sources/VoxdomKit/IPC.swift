import Foundation

/// Framed Unix-socket client for the engine (see docs/PROTOCOL.md).
public final class EngineLink {
    static let JSON: UInt8 = 0x01   // the only frame type
    public let path: String
    public var onFrame: (([String: Any]) -> Void)?
    public var onConnect: (() -> Void)?
    public var onDisconnect: (() -> Void)?
    public private(set) var connected = false

    private var fd: Int32 = -1
    private let writeQueue = DispatchQueue(label: "voxdom.ipc.write")
    private var stopped = false

    public init(path: String = NSString(string: "~/.voxdom/voxdom.sock").expandingTildeInPath) {
        self.path = path
    }

    /// Connects and keeps reconnecting in the background.
    public func start() {
        Thread.detachNewThread { [weak self] in self?.runLoop() }
    }

    public func stop() {
        stopped = true
        if fd >= 0 { close(fd) }
    }

    private func runLoop() {
        while !stopped {
            if connectOnce() {
                connected = true
                send(["type": "hello", "role": "daemon", "version": 1])
                onConnect?()
                readLoop()
                connected = false
                onDisconnect?()
            }
            sleep(1)
        }
    }

    private func connectOnce() -> Bool {
        let s = socket(AF_UNIX, SOCK_STREAM, 0)
        guard s >= 0 else { return false }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { close(s); return false }
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            raw.copyBytes(from: bytes)
            raw[bytes.count] = 0
        }
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(s, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) == 0
            }
        }
        if !ok { close(s); return false }
        var one: Int32 = 1
        setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        fd = s
        return true
    }

    private func readExactly(_ n: Int) -> Data? {
        var buf = Data(count: n)
        var got = 0
        while got < n {
            let r = buf.withUnsafeMutableBytes { raw in
                read(fd, raw.baseAddress!.advanced(by: got), n - got)
            }
            if r <= 0 { return nil }
            got += r
        }
        return buf
    }

    private func readLoop() {
        while !stopped {
            guard let head = readExactly(5) else { break }
            let type = head[0]
            let len = Int(UInt32(head[1]) << 24 | UInt32(head[2]) << 16 | UInt32(head[3]) << 8 | UInt32(head[4]))
            guard len <= 64 << 20 else { break }   // as in framing.py
            guard let payload = len > 0 ? readExactly(len) : Data() else { break }
            if type == Self.JSON, let obj = try? JSONSerialization.jsonObject(with: payload) as? [String: Any] { onFrame?(obj) }
        }
        close(fd)
        fd = -1
    }

    public func send(_ obj: [String: Any]) {
        guard let payload = try? JSONSerialization.data(withJSONObject: obj) else { return }
        writeQueue.async { [self] in
            guard fd >= 0 else { return }
            var frame = Data([Self.JSON])
            var len = UInt32(payload.count).bigEndian
            frame.append(Data(bytes: &len, count: 4))
            frame.append(payload)
            frame.withUnsafeBytes { raw in
                var off = 0
                while off < raw.count {
                    let w = write(fd, raw.baseAddress!.advanced(by: off), raw.count - off)
                    if w <= 0 { return }
                    off += w
                }
            }
        }
    }
}
