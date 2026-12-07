import Foundation

/// Why Home Assistant (or the network) ended a call. Platform-neutral so the
/// session works on macOS, which has no CallKit.
enum CallEndReason {
    case remoteEnded, failed, unanswered, answeredElsewhere
}

/// One call: the WebSocket to Home Assistant plus the audio engine.
/// See custom_components/assist_call/call.py for the protocol.
/// All methods except the capture callback run on the main queue.
///
/// The socket is opened as soon as the phone rings, so Home Assistant can
/// stop the ringing when the call is answered on another phone. If that
/// early connection fails or drops, answering connects again.
final class CallSession: NSObject, URLSessionWebSocketDelegate {
    let uuid: UUID
    let callID: String
    let caller: String

    /// Home Assistant ended the call (or it failed). Report it to CallKit.
    var onRemoteEnd: ((CallEndReason) -> Void)?
    var onTranscript: ((_ role: String, _ text: String) -> Void)?
    /// Answered and connected: Home Assistant is about to speak.
    var onConnected: (() -> Void)?

    private(set) var answered = false
    var muted = false

    private let audio = CallAudio()
    private var urlSession: URLSession?
    private var socket: URLSessionWebSocketTask?
    private var socketOpen = false
    private var connecting = false
    private var audioActive = false
    private var readySent = false
    private var finished = false

    // Item currently being received for playback.
    private var incoming: (id: Int, rate: Double, channels: Int, data: Data)?

    private let listeningLock = NSLock()
    private var _listening = false
    private var listening: Bool {
        get { listeningLock.withLock { _listening } }
        set { listeningLock.withLock { _listening = newValue } }
    }

    init(uuid: UUID, callID: String, caller: String) {
        self.uuid = uuid
        self.callID = callID
        self.caller = caller
        super.init()
        audio.onCapture = { [weak self] data in
            guard let self, self.listening, !self.muted else { return }
            self.socket?.send(.data(data)) { _ in }
        }
    }

    // MARK: Lifecycle

    /// Open the socket (while ringing, or on answer if not connected yet).
    func connect() {
        guard !finished, socket == nil, !connecting else { return }
        connecting = true
        Task { @MainActor in
            defer { connecting = false }
            do {
                let request = try await HAClient.callSocketRequest(callID: callID)
                guard !finished else { return }
                let session = URLSession(configuration: .default, delegate: self, delegateQueue: .main)
                urlSession = session
                let task = session.webSocketTask(with: request)
                task.maximumMessageSize = 4 * 1024 * 1024
                socket = task
                task.resume()
                receive()
            } catch {
                print("Could not connect call: \(error)")
                if answered { end(.failed) }
            }
        }
    }

    /// The user tapped Answer.
    func answer() {
        answered = true
        CallAudio.configureSession()
        if socket == nil { connect() } else { sendReadyIfPossible() }
    }

    /// The user declined, or the phone stopped ringing unanswered ("missed").
    func decline(reason: String = "declined") {
        guard !finished else { return }
        send(["type": "decline", "reason": reason])
        teardown()
    }

    /// CallKit activated the audio session.
    func audioDidActivate() {
        do {
            try audio.start()
            audioActive = true
            sendReadyIfPossible()
        } catch {
            print("Audio failed to start: \(error)")
            end(.failed)
        }
    }

    func audioDidDeactivate() {
        audio.stop()
        audioActive = false
    }

    /// The user hung up on the phone.
    func hangUp() {
        guard !finished else { return }
        send(["type": "hangup"])
        teardown()
    }

    private func end(_ reason: CallEndReason) {
        guard !finished else { return }
        teardown()
        onRemoteEnd?(reason)
    }

    private func teardown() {
        finished = true
        listening = false
        audio.stop()
        closeSocket()
    }

    private func closeSocket() {
        socket?.cancel(with: .normalClosure, reason: nil)
        urlSession?.finishTasksAndInvalidate()
        socket = nil
        urlSession = nil
        socketOpen = false
    }

    /// The socket closed or failed.
    private func socketLost() {
        guard !finished else { return }
        if answered {
            end(readySent ? .remoteEnded : .failed)
        } else {
            // Only the early connection was lost; answering reconnects.
            closeSocket()
        }
    }

    private func sendReadyIfPossible() {
        guard answered, socketOpen, audioActive, !readySent else { return }
        readySent = true
        send(["type": "ready"])
        onConnected?()
    }

    // MARK: WebSocket

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didOpenWithProtocol protocol: String?) {
        guard webSocketTask === socket else { return }
        socketOpen = true
        if !answered { send(["type": "ringing"]) }
        sendReadyIfPossible()
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        guard webSocketTask === socket else { return }
        socketLost()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard task === socket, let error else { return }
        print("Call socket error: \(error)")
        socketLost()
    }

    private func receive() {
        let task = socket
        task?.receive { [weak self] result in
            DispatchQueue.main.async {
                guard let self, !self.finished, task === self.socket else { return }
                switch result {
                case .success(.string(let text)):
                    self.handle(text)
                    self.receive()
                case .success(.data(let data)):
                    self.incoming?.data.append(data)
                    self.receive()
                case .success:
                    self.receive()
                case .failure:
                    self.socketLost()
                }
            }
        }
    }

    private func send(_ message: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: message),
              let text = String(data: data, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    private func played(_ id: Int) {
        send(["type": "played", "id": id])
    }

    private func handle(_ text: String) {
        guard let msg = (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: Any],
              let type = msg["type"] as? String else { return }
        let id = msg["id"] as? Int ?? 0

        switch type {
        case "audio_start":
            incoming = (id, (msg["rate"] as? NSNumber)?.doubleValue ?? 16000,
                        msg["channels"] as? Int ?? 1, Data())
        case "audio_end":
            guard let item = incoming, item.id == id else { return played(id) }
            incoming = nil
            audio.play(pcm: item.data, rate: item.rate, channels: item.channels) { [weak self] in
                self?.played(id)
            }
        case "tone":
            let tone = Tone(rawValue: msg["name"] as? String ?? "") ?? .preannounce
            audio.play(tone: tone) { [weak self] in self?.played(id) }
        case "play_url":
            playURL(msg["url"] as? String ?? "", id: id)
        case "listen":
            audio.play(tone: .listen) {}
            listening = true
        case "stop_listening":
            listening = false
        case "transcript":
            onTranscript?(msg["role"] as? String ?? "", msg["text"] as? String ?? "")
        case "hangup":
            listening = false
            end(answered ? .remoteEnded : .unanswered)
        case "cancel":
            // Answered on another phone, or Home Assistant gave up.
            end(msg["reason"] as? String == "answered_elsewhere" ? .answeredElsewhere : .unanswered)
        default:
            break
        }
    }

    private func playURL(_ path: String, id: Int) {
        Task { @MainActor in
            do {
                let (url, token) = try await HAClient.resolve(path)
                var req = URLRequest(url: url)
                req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
                let (tmp, _) = try await URLSession.shared.download(for: req)
                let file = tmp.deletingPathExtension().appendingPathExtension(url.pathExtension)
                try? FileManager.default.moveItem(at: tmp, to: file)
                audio.play(file: file) { [weak self] in
                    try? FileManager.default.removeItem(at: file)
                    self?.played(id)
                }
            } catch {
                print("Could not play \(path): \(error)")
                played(id)
            }
        }
    }
}
