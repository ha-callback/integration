import Foundation
import PushKit

/// Receives the VoIP pushes Home Assistant sends to ring the phone.
/// Created at launch: iOS relaunches the app in the background for each push.
final class VoIPPushManager: NSObject, PKPushRegistryDelegate {
    static let shared = VoIPPushManager()

    private let registry = PKPushRegistry(queue: .main)
    private(set) var token: String? {
        didSet { onTokenChange?(token) }
    }
    var onTokenChange: ((String?) -> Void)?

    func start() {
        registry.delegate = self
        registry.desiredPushTypes = [.voIP]
    }

    func pushRegistry(_ registry: PKPushRegistry, didUpdate credentials: PKPushCredentials, for type: PKPushType) {
        token = credentials.token.map { String(format: "%02x", $0) }.joined()
    }

    func pushRegistry(_ registry: PKPushRegistry, didInvalidatePushTokenFor type: PKPushType) {
        token = nil
    }

    func pushRegistry(_ registry: PKPushRegistry, didReceiveIncomingPushWith payload: PKPushPayload,
                      for type: PKPushType, completion: @escaping () -> Void) {
        CallManager.shared.reportIncomingCall(payload: payload.dictionaryPayload, completion: completion)
    }
}
