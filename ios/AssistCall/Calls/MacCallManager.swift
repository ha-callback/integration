// Native macOS calls. macOS has no CallKit or VoIP pushes, so Home Assistant
// (via the relay) sends a time-sensitive notification with Answer / Decline
// buttons, and the app shows its own call window.
#if os(macOS)
import AppKit
import Combine
import UserNotifications

final class CallManager: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    static let shared = CallManager()

    struct Line: Identifiable {
        let id = UUID()
        let role: String
        let text: String
    }

    enum Phase { case ringing, connecting, active }

    @Published private(set) var activeCaller: String?
    @Published private(set) var phase: Phase?
    @Published private(set) var transcript: [Line] = []
    @Published var muted = false {
        didSet { session?.muted = muted }
    }

    /// Opens the call window; set by a SwiftUI view that has `openWindow`.
    var openCallWindow: (() -> Void)?

    private static let category = "ASSIST_CALL"
    private static let answerAction = "ANSWER"
    private static let declineAction = "DECLINE"

    private var session: CallSession?
    private var notificationID: String?
    private var ringTimer: Timer?
    private var ringtone: NSSound?

    func registerCategories() {
        let answer = UNNotificationAction(identifier: Self.answerAction, title: "Answer", options: [.foreground])
        let decline = UNNotificationAction(identifier: Self.declineAction, title: "Decline", options: [.destructive])
        let category = UNNotificationCategory(
            identifier: Self.category, actions: [answer, decline],
            intentIdentifiers: [], options: [.customDismissAction]
        )
        let center = UNUserNotificationCenter.current()
        center.setNotificationCategories([category])
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    // MARK: Notifications

    /// Arrives while the app is running: ring in the app too.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        guard notification.request.content.categoryIdentifier == Self.category else {
            return completionHandler([.banner, .list])
        }
        DispatchQueue.main.async { self.incoming(notification) }
        completionHandler([.banner, .list])
    }

    /// The user clicked the notification or one of its buttons.
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        DispatchQueue.main.async {
            if response.notification.request.content.categoryIdentifier == Self.category {
                self.incoming(response.notification)
                switch response.actionIdentifier {
                case Self.answerAction: self.answer()
                case Self.declineAction, UNNotificationDismissActionIdentifier: self.decline()
                default: self.openCallWindow?()
                }
            }
            completionHandler()
        }
    }

    // MARK: Calls

    private func incoming(_ notification: UNNotification) {
        let info = notification.request.content.userInfo
        guard let callID = info["call_id"] as? String, session?.callID != callID else { return }
        let caller = info["caller"] as? String ?? "Home Assistant"
        let ringTimeout = (info["ring_timeout"] as? NSNumber)?.doubleValue ?? 30
        // Notifications can be delivered late (e.g. the Mac was asleep).
        let remaining = ringTimeout - Date().timeIntervalSince(notification.date)
        guard remaining > 0 else { return }
        if session != nil {
            Task { await HAClient.decline(callID: callID, reason: "busy") }
            return
        }

        let session = CallSession(uuid: UUID(), callID: callID, caller: caller)
        session.onRemoteEnd = { [weak self] _ in self?.finish() }
        session.onTranscript = { [weak self] role, text in
            self?.transcript.append(Line(role: role, text: text))
        }
        session.onConnected = { [weak self] in self?.phase = .active }
        self.session = session
        notificationID = notification.request.identifier
        activeCaller = caller
        transcript = []
        muted = false
        phase = .ringing
        // Connect while ringing so Home Assistant can stop the ringing if
        // another device answers first.
        session.connect()
        startRingtone()
        ringTimer = Timer.scheduledTimer(withTimeInterval: remaining, repeats: false) { [weak self] _ in
            self?.missed()
        }
        openCallWindow?()
    }

    func answer() {
        guard let session, phase == .ringing else { return }
        stopRinging()
        phase = .connecting
        session.answer()
        session.audioDidActivate()  // no audio session to wait for on macOS
        openCallWindow?()
        NSApp.activate()
    }

    func decline() {
        guard let session, phase == .ringing else { return }
        session.decline()
        Task { await HAClient.decline(callID: session.callID, reason: "declined") }
        finish()
    }

    private func missed() {
        guard let session, phase == .ringing else { return }
        session.decline(reason: "missed")
        Task { await HAClient.decline(callID: session.callID, reason: "missed") }
        finish()
    }

    /// Hang up (or decline, while ringing).
    func endActiveCall() {
        if phase == .ringing { return decline() }
        session?.hangUp()
        finish()
    }

    private func finish() {
        stopRinging()
        if let notificationID {
            UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [notificationID])
        }
        notificationID = nil
        session = nil
        phase = nil
        activeCaller = nil
    }

    private func startRingtone() {
        ringtone = NSSound(named: NSSound.Name("Ping"))
        ringtone?.loops = true
        ringtone?.play()
    }

    private func stopRinging() {
        ringTimer?.invalidate()
        ringTimer = nil
        ringtone?.stop()
        ringtone = nil
    }
}
#endif
