import AVFoundation
import Foundation

@MainActor
final class AppState: ObservableObject {
    @Published private(set) var session: HASession?
    @Published private(set) var registration: String = "Not registered"
    @Published var deviceName: String = HAClient.deviceName {
        didSet { HAClient.deviceName = deviceName }
    }
    @Published private(set) var microphoneAllowed =
        AVAudioApplication.shared.recordPermission == .granted

    init() {
        Task { session = await TokenStore.shared.current; await register() }
        PushManager.shared.onTokenChange = { [weak self] _ in
            Task { await self?.register() }
        }
    }

    func signedIn(_ new: HASession) async {
        await TokenStore.shared.set(new)
        session = new
        await requestMicrophone()
        await register()
    }

    /// Handle assistcall://pair?url=...&code=... (QR code or deep link).
    func pair(using link: String) async throws {
        guard let comps = URLComponents(string: link), comps.scheme == "assistcall", comps.host == "pair",
              let urlText = comps.queryItems?.first(where: { $0.name == "url" })?.value,
              let code = comps.queryItems?.first(where: { $0.name == "code" })?.value,
              let url = LoginAPI.normalize(urlText)
        else { throw HTTPError(status: 0, message: "That is not an Assist Call pairing code") }
        await signedIn(try await LoginAPI.pair(baseURL: url, code: code))
    }

    func register() async {
        guard await TokenStore.shared.current != nil else {
            session = nil
            return
        }
        let token = PushManager.shared.token
        do {
            try await HAClient.register(voipToken: token)
            registration = token == nil ? "Registered, waiting for push token" : "Ready to receive calls"
        } catch AuthError.signedOut {
            session = nil
        } catch let error as HTTPError where error.status == 404 {
            registration = "Install the Assist Call integration in Home Assistant"
        } catch {
            registration = "Registration failed: \(error.localizedDescription)"
        }
    }

    func requestMicrophone() async {
        microphoneAllowed = await AVAudioApplication.requestRecordPermission()
    }

    func signOut() async {
        await HAClient.unregister()
        let current = await TokenStore.shared.current
        if let current { await LoginAPI.revoke(current) }
        await TokenStore.shared.set(nil)
        RelayClient.clearCache()
        session = nil
        registration = "Not registered"
    }
}
