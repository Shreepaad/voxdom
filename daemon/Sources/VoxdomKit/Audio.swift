import AVFoundation

/// Microphone capture: 16 kHz mono PCM16 chunks while recording.
public final class AudioIn {
    private let engine = AVAudioEngine()
    private var converter: AVAudioConverter?
    private let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Float) -> Void)?
    public private(set) var running = false

    public init() {}

    public static func requestPermission(_ done: @escaping (Bool) -> Void) {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: done(true)
        case .notDetermined: AVCaptureDevice.requestAccess(for: .audio, completionHandler: done)
        default: done(false)
        }
    }

    /// Called once, when the first audio of a recording arrives (ms after start()).
    public var onLive: ((Double) -> Void)?
    private var tapFormat: AVAudioFormat?
    private var startedAt = Date()
    private var live = false
    private var configChanged = false
    private var observer: NSObjectProtocol?

    /// Get everything ready without turning the mic on, so start() only has to start the
    /// hardware. (Installing the tap and preparing the engine took part of the delay that
    /// cut off the first syllable.) The mic indicator stays off until start().
    public func prepare() {
        guard !running else { return }
        if observer == nil {
            observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange,
                                                              object: engine, queue: nil) { [weak self] _ in
                self?.configChanged = true  // e.g. AirPods connected: rebuild the tap
            }
        }
        let input = engine.inputNode
        let inFormat = input.outputFormat(forBus: 0)
        if tapFormat == nil || configChanged || tapFormat != inFormat {
            if tapFormat != nil { input.removeTap(onBus: 0) }
            guard inFormat.sampleRate > 0 else { tapFormat = nil; return }
            converter = AVAudioConverter(from: inFormat, to: outFormat)
            input.installTap(onBus: 0, bufferSize: 512, format: inFormat) { [weak self] buf, _ in
                self?.convert(buf)
            }
            tapFormat = inFormat
            configChanged = false
        }
        engine.prepare()
    }

    public func start() throws {
        guard !running else { return }
        prepare()
        guard tapFormat != nil else { throw NSError(domain: "voxdom", code: 1,
                                                    userInfo: [NSLocalizedDescriptionKey: "no microphone input"]) }
        live = false
        startedAt = Date()
        try engine.start()
        running = true
    }

    public func stop() {
        guard running else { return }
        engine.stop()
        running = false
        DispatchQueue.main.async { [weak self] in self?.prepare() }  // ready for next time
    }

    private func convert(_ buf: AVAudioPCMBuffer) {
        guard let converter else { return }
        let ratio = outFormat.sampleRate / buf.format.sampleRate
        let cap = AVAudioFrameCount(Double(buf.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return buf
        }
        guard err == nil, out.frameLength > 0, let ch = out.int16ChannelData else { return }
        let n = Int(out.frameLength)
        let data = Data(bytes: ch[0], count: n * 2)
        var peak: Int16 = 0
        for i in stride(from: 0, to: n, by: 8) { peak = max(peak, abs(ch[0][i] == Int16.min ? Int16.max : ch[0][i])) }
        if !live {
            live = true
            onLive?(Date().timeIntervalSince(startedAt) * 1000)
        }
        onLevel?(Float(peak) / Float(Int16.max))
        onChunk?(data)
    }
}

/// Speaker output: plays float32 mono buffers in order, interruptible.
public final class AudioOut {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private var format: AVAudioFormat
    private let queue = DispatchQueue(label: "voxdom.audio.out")
    public private(set) var pending = 0
    public var onIdle: (() -> Void)?

    public init(sampleRate: Double = 24000) {
        format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: format)
    }

    public func play(_ samples: Data, sampleRate: Double = 24000) {
        queue.async { [self] in
            if sampleRate != format.sampleRate {
                engine.stop()
                format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
                engine.disconnectNodeOutput(player)
                engine.connect(player, to: engine.mainMixerNode, format: format)
            }
            if !engine.isRunning { try? engine.start() }
            let n = samples.count / 4
            guard n > 0, let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n)) else { return }
            buf.frameLength = AVAudioFrameCount(n)
            samples.withUnsafeBytes { raw in
                buf.floatChannelData![0].update(from: raw.bindMemory(to: Float.self).baseAddress!, count: n)
            }
            pending += 1
            player.scheduleBuffer(buf) { [weak self] in
                self?.queue.async {
                    guard let self else { return }
                    self.pending -= 1
                    if self.pending == 0 { self.onIdle?() }
                }
            }
            if !player.isPlaying { player.play() }
        }
    }

    public func stop() {
        queue.async { [self] in
            player.stop()
            pending = 0
        }
    }

    public var isPlaying: Bool { pending > 0 }
}
