// CallKit-based calls: iPhone, iPad and Vision Pro. The Mac uses MacCallManager.swift.
#if !os(macOS)
import AVFoundation
import CallKit
import Combine

private extension CallEndReason {
    var callKit: CXCallEndedReason {
        switch self {
        case .remoteEnded: return .remoteEnded
        case .failed: return .failed
        case .unanswered: return .unanswered
        case .answeredElsewhere: return .answeredElsewhere
        }
    }
}

/// Bridges VoIP pushes, CallKit and call sessions.
final class CallManager: NSObject, ObservableObject, CXProviderDelegate {
    static let shared = CallManager()

    struct Line: Identifiable {
        let id = UUID()
        let role: String
        let text: String
    }

    @Published private(set) var activeCaller: String?
    @Published private(set) var transcript: [Line] = []

    private let provider: CXProvider
    private let controller = CXCallController()
    private var sessions: [UUID: CallSession] = [:]
    private var ringTimers: [UUID: Timer] = [:]

    private override init() {
        let config = CXProviderConfiguration()
        config.supportsVideo = false
        config.maximumCallGroups = 1
        config.maximumCallsPerCallGroup = 1
        config.supportedHandleTypes = [.generic]
        config.includesCallsInRecents = false
        provider = CXProvider(configuration: config)
        super.init()
        provider.setDelegate(self, queue: nil)  // main queue
    }

    // MARK: Incoming calls (from PushKit)

    /// Must be called for every VoIP push, before the push completion handler,
    /// or iOS stops delivering VoIP pushes to the app.
    func reportIncomingCall(payload: [AnyHashable: Any], completion: @escaping () -> Void) {
        let callID = payload["call_id"] as? String ?? ""
        let caller = payload["caller"] as? String ?? "Home Assistant"
        let ringTimeout = (payload["ring_timeout"] as? NSNumber)?.doubleValue ?? 30

        let uuid = UUID()
        let update = CXCallUpdate()
        update.remoteHandle = CXHandle(type: .generic, value: caller)
        update.localizedCallerName = caller
        update.hasVideo = false
        update.supportsHolding = false
        update.supportsGrouping = false
        update.supportsUngrouping = false
        update.supportsDTMF = false

        let busy = !sessions.isEmpty
        provider.reportNewIncomingCall(with: uuid, update: update) { [weak self] error in
            defer { completion() }
            guard let self else { return }
            if error != nil || busy || callID.isEmpty {
                // Reported (as iOS requires) but we can't take it.
                if error == nil {
                    self.provider.reportCall(with: uuid, endedAt: Date(), reason: .failed)
                }
                if !callID.isEmpty {
                    Task { await HAClient.decline(callID: callID, reason: busy ? "busy" : "declined") }
                }
                return
            }
            let session = CallSession(uuid: uuid, callID: callID, caller: caller)
            session.onRemoteEnd = { [weak self] reason in
                self?.provider.reportCall(with: uuid, endedAt: Date(), reason: reason.callKit)
                self?.cleanUp(uuid)
            }
            session.onTranscript = { [weak self] role, text in
                self?.transcript.append(Line(role: role, text: text))
            }
            self.sessions[uuid] = session
            self.ringTimers[uuid] = Timer.scheduledTimer(withTimeInterval: ringTimeout, repeats: false) { [weak self] _ in
                self?.missed(uuid)
            }
            // Connect while ringing so Home Assistant can stop the ringing
            // if another phone answers first.
            session.connect()
        }
    }

    private func missed(_ uuid: UUID) {
        guard let session = sessions[uuid], !session.answered else { return }
        provider.reportCall(with: uuid, endedAt: Date(), reason: .unanswered)
        session.decline(reason: "missed")
        Task { await HAClient.decline(callID: session.callID, reason: "missed") }
        cleanUp(uuid)
    }

    private func cleanUp(_ uuid: UUID) {
        ringTimers.removeValue(forKey: uuid)?.invalidate()
        sessions.removeValue(forKey: uuid)
        if sessions.isEmpty { activeCaller = nil }
    }

    /// Hang up from the app's UI.
    func endActiveCall() {
        for uuid in sessions.keys {
            controller.request(CXTransaction(action: CXEndCallAction(call: uuid))) { _ in }
        }
    }

    // MARK: CXProviderDelegate

    func providerDidReset(_ provider: CXProvider) {
        for session in sessions.values { session.hangUp() }
        for uuid in Array(sessions.keys) { cleanUp(uuid) }
    }

    func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        guard let session = sessions[action.callUUID] else { return action.fail() }
        ringTimers.removeValue(forKey: action.callUUID)?.invalidate()
        transcript = []
        activeCaller = session.caller
        session.answer()
        action.fulfill()
    }

    func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        if let session = sessions[action.callUUID] {
            if session.answered {
                session.hangUp()
            } else {
                // Over the socket if connected, and over HTTP in case it isn't.
                session.decline()
                Task { await HAClient.decline(callID: session.callID, reason: "declined") }
            }
        }
        cleanUp(action.callUUID)
        action.fulfill()
    }

    func provider(_ provider: CXProvider, perform action: CXSetMutedCallAction) {
        sessions[action.callUUID]?.muted = action.isMuted
        action.fulfill()
    }

    func provider(_ provider: CXProvider, perform action: CXSetHeldCallAction) {
        action.fail()
    }

    func provider(_ provider: CXProvider, didActivate audioSession: AVAudioSession) {
        sessions.values.first { $0.answered }?.audioDidActivate()
    }

    func provider(_ provider: CXProvider, didDeactivate audioSession: AVAudioSession) {
        for session in sessions.values { session.audioDidDeactivate() }
    }
}
#endif
