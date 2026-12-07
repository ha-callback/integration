import AVFoundation

/// Microphone capture and speaker playback for one call.
///
/// Capture runs through Apple's voice processing (echo cancellation, noise
/// suppression) and is converted to what Home Assistant's speech-to-text
/// expects: 16 kHz, 16-bit, mono PCM. Playback accepts PCM at any rate.
final class CallAudio {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let playFormat = AVAudioFormat(
        commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
    private let sendFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
    private var captureConverter: AVAudioConverter?
    private(set) var running = false

    /// Called on the audio thread with 16 kHz mono Int16 PCM.
    var onCapture: ((Data) -> Void)?

    /// Call before CallKit activates the audio session (in the answer action).
    /// macOS has no audio session; the engine's voice processing is enough.
    static func configureSession() {
        #if !os(macOS)
        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.allowBluetooth])
            try session.setPreferredIOBufferDuration(0.02)
        } catch {
            print("Audio session configuration failed: \(error)")
        }
        #endif
    }

    /// Call from CXProviderDelegate.didActivate (on macOS: right after answering).
    func start() throws {
        guard !running else { return }
        let input = engine.inputNode
        try input.setVoiceProcessingEnabled(true)

        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: playFormat)

        let inFormat = input.outputFormat(forBus: 0)
        let converter = AVAudioConverter(from: inFormat, to: sendFormat)
        converter?.downmix = true  // voice processing may report several channels
        captureConverter = converter
        input.installTap(onBus: 0, bufferSize: 1024, format: inFormat) { [weak self] buffer, _ in
            self?.captured(buffer)
        }

        engine.prepare()
        try engine.start()
        player.play()
        running = true
    }

    func stop() {
        guard running else { return }
        running = false
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
    }

    // MARK: Capture

    private func captured(_ buffer: AVAudioPCMBuffer) {
        guard let converter = captureConverter, let onCapture,
              let out = Self.convert(buffer, with: converter, endOfStream: false),
              out.frameLength > 0, let samples = out.int16ChannelData
        else { return }
        onCapture(Data(bytes: samples[0], count: Int(out.frameLength) * 2))
    }

    // MARK: Playback

    /// Play little-endian 16-bit PCM. `completion` runs on the main queue.
    func play(pcm: Data, rate: Double, channels: Int, completion: @escaping () -> Void) {
        let frames = pcm.count / (2 * max(channels, 1))
        guard running, frames > 0,
              let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: rate,
                                         channels: AVAudioChannelCount(channels), interleaved: true),
              let source = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames))
        else { return DispatchQueue.main.async(execute: completion) }
        source.frameLength = AVAudioFrameCount(frames)
        pcm.withUnsafeBytes { raw in
            memcpy(source.int16ChannelData![0], raw.baseAddress!, frames * 2 * channels)
        }
        schedule(source, completion: completion)
    }

    /// Play an audio file (mp3, wav, m4a...).
    func play(file url: URL, completion: @escaping () -> Void) {
        guard running, let file = try? AVAudioFile(forReading: url),
              let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat,
                                            frameCapacity: AVAudioFrameCount(file.length)),
              (try? file.read(into: buffer)) != nil
        else { return DispatchQueue.main.async(execute: completion) }
        schedule(buffer, completion: completion)
    }

    func play(tone: Tone, completion: @escaping () -> Void) {
        guard running else { return DispatchQueue.main.async(execute: completion) }
        let samples = tone.samples(rate: playFormat.sampleRate)
        let buffer = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: AVAudioFrameCount(samples.count))!
        buffer.frameLength = AVAudioFrameCount(samples.count)
        samples.withUnsafeBufferPointer { ptr in
            buffer.floatChannelData![0].update(from: ptr.baseAddress!, count: samples.count)
        }
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { _ in
            DispatchQueue.main.async(execute: completion)
        }
    }

    private func schedule(_ source: AVAudioPCMBuffer, completion: @escaping () -> Void) {
        guard let converter = AVAudioConverter(from: source.format, to: playFormat) else {
            return DispatchQueue.main.async(execute: completion)
        }
        converter.downmix = true
        guard let buffer = Self.convert(source, with: converter, endOfStream: true) else {
            return DispatchQueue.main.async(execute: completion)
        }
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { _ in
            DispatchQueue.main.async(execute: completion)
        }
    }

    private static func convert(_ buffer: AVAudioPCMBuffer, with converter: AVAudioConverter,
                                endOfStream: Bool) -> AVAudioPCMBuffer? {
        let ratio = converter.outputFormat.sampleRate / converter.inputFormat.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 1024
        guard let out = AVAudioPCMBuffer(pcmFormat: converter.outputFormat, frameCapacity: capacity) else {
            return nil
        }
        var supplied = false
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, inputStatus in
            if supplied {
                inputStatus.pointee = endOfStream ? .endOfStream : .noDataNow
                return nil
            }
            supplied = true
            inputStatus.pointee = .haveData
            return buffer
        }
        return status == .error ? nil : out
    }
}

/// Short sounds generated on the phone.
enum Tone: String {
    case preannounce  // two rising notes before Home Assistant speaks
    case listen       // short beep: "your turn"

    func samples(rate: Double) -> [Float] {
        let notes: [(freq: Double, seconds: Double)] = switch self {
        case .preannounce: [(660, 0.15), (0, 0.05), (880, 0.2), (0, 0.15)]
        case .listen: [(990, 0.08), (0, 0.05)]
        }
        var out: [Float] = []
        for note in notes {
            let count = Int(note.seconds * rate)
            for i in 0..<count {
                // Fade in/out over 5 ms to avoid clicks.
                let edge = min(Double(i), Double(count - i)) / (0.005 * rate)
                let gain = min(1, edge) * 0.3
                out.append(Float(sin(2 * .pi * note.freq * Double(i) / rate) * gain))
            }
        }
        return out
    }
}
