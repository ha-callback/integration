import Foundation

/// The push relay that holds the APNs key for the App Store build.
/// Set `AssistCallRelayURL` in Info.plist (project.yml). Leave it empty in a
/// self-built app to have Home Assistant push directly with your own key.
enum RelayClient {
    static var url: URL? {
        guard let text = Bundle.main.object(forInfoDictionaryKey: "AssistCallRelayURL") as? String,
              !text.isEmpty else { return nil }
        return URL(string: text)
    }

    struct Registration: Codable {
        let relayToken: String
        let pushURL: String
    }

    /// Relay token for this device's push token. Cached: the relay is stateless,
    /// so the same inputs keep working until the relay's secret is rotated.
    /// `platform`: "ios" (VoIP token; iPhone, iPad, Vision Pro) or "macos"
    /// (regular device token).
    static func registration(pushToken: String, sandbox: Bool, platform: String) async throws -> Registration? {
        guard let url else { return nil }
        let cacheKey = "relay:\(url.absoluteString)|\(platform)|\(pushToken)|\(sandbox)"
        if let data = UserDefaults.standard.data(forKey: cacheKey),
           let cached = try? JSONDecoder().decode(Registration.self, from: data) {
            return cached
        }
        let result = try await HTTP.send(
            url.appending(path: "v1/register"),
            json: platform == "macos"
                ? ["platform": "macos", "device_token": pushToken, "sandbox": sandbox]
                : ["voip_token": pushToken, "sandbox": sandbox]
        ) as? [String: Any]
        guard let token = result?["relay_token"] as? String,
              let pushURL = result?["push_url"] as? String
        else { throw HTTPError(status: 0, message: "Unexpected relay response") }
        let reg = Registration(relayToken: token, pushURL: pushURL)
        UserDefaults.standard.set(try? JSONEncoder().encode(reg), forKey: cacheKey)
        return reg
    }

    /// Drop cached tokens, e.g. after the relay's secret was rotated.
    static func clearCache() {
        for key in UserDefaults.standard.dictionaryRepresentation().keys where key.hasPrefix("relay:") {
            UserDefaults.standard.removeObject(forKey: key)
        }
    }
}
