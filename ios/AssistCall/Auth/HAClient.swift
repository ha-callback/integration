import Foundation
import UIKit

/// Calls to the Assist Call integration's HTTP API.
enum HAClient {
    /// Stable id for this install, used as the Home Assistant device id.
    static var deviceID: String {
        if let data = Keychain.load("device_id"), let id = String(data: data, encoding: .utf8) {
            return id
        }
        let id = UUID().uuidString.lowercased()
        Keychain.save(Data(id.utf8), for: "device_id")
        return id
    }

    static var deviceName: String {
        get { UserDefaults.standard.string(forKey: "device_name") ?? UIDevice.current.name }
        set { UserDefaults.standard.set(newValue, forKey: "device_name") }
    }

    static func register(voipToken: String?) async throws {
        let s = try await TokenStore.shared.validSession()
        var body: [String: Any] = [
            "device_id": deviceID,
            "name": deviceName,
            "platform": "ios",
            "model": modelIdentifier,
            "app_version": Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0",
            "sandbox": APSEnvironment.isSandbox,
        ]
        if let voipToken {
            if let relay = try await RelayClient.registration(
                voipToken: voipToken, sandbox: APSEnvironment.isSandbox
            ) {
                // App Store build: Home Assistant rings us through the relay.
                body["push_url"] = relay.pushURL
                body["relay_token"] = relay.relayToken
            } else {
                // Self-built: Home Assistant pushes directly with its own key.
                body["voip_token"] = voipToken
            }
        }
        _ = try await HTTP.send(
            s.baseURL.appending(path: "api/assist_call/devices"), json: body, bearer: s.accessToken
        )
    }

    static func unregister() async {
        guard let s = try? await TokenStore.shared.validSession() else { return }
        _ = try? await HTTP.send(
            s.baseURL.appending(path: "api/assist_call/devices/\(deviceID)"),
            method: "DELETE", bearer: s.accessToken
        )
    }

    static func decline(callID: String, reason: String) async {
        guard let s = try? await TokenStore.shared.validSession() else { return }
        var comps = URLComponents(
            url: s.baseURL.appending(path: "api/assist_call/calls/\(callID)/decline"),
            resolvingAgainstBaseURL: false
        )!
        comps.queryItems = [URLQueryItem(name: "reason", value: reason)]
        _ = try? await HTTP.send(comps.url!, bearer: s.accessToken)
    }

    static func callSocketRequest(callID: String) async throws -> URLRequest {
        let s = try await TokenStore.shared.validSession()
        var comps = URLComponents(
            url: s.baseURL.appending(path: "api/assist_call/calls/\(callID)/ws"),
            resolvingAgainstBaseURL: false
        )!
        comps.scheme = comps.scheme == "https" ? "wss" : "ws"
        var req = URLRequest(url: comps.url!, timeoutInterval: 20)
        req.setValue("Bearer \(s.accessToken)", forHTTPHeaderField: "Authorization")
        return req
    }

    /// Absolute URL for a path Home Assistant sent us (e.g. a media URL).
    static func resolve(_ path: String) async throws -> (URL, String) {
        let s = try await TokenStore.shared.validSession()
        if let url = URL(string: path), url.scheme != nil { return (url, s.accessToken) }
        return (URL(string: path, relativeTo: s.baseURL)!.absoluteURL, s.accessToken)
    }

    private static var modelIdentifier: String {
        var info = utsname()
        uname(&info)
        return withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
    }
}

/// Which APNs environment this build's push tokens belong to. Xcode builds
/// use the sandbox; TestFlight and App Store builds use production.
enum APSEnvironment {
    static let isSandbox: Bool = {
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let data = try? Data(contentsOf: url),
              let text = String(data: data, encoding: .isoLatin1),
              let start = text.range(of: "<plist"),
              let end = text.range(of: "</plist>"),
              let plist = try? PropertyListSerialization.propertyList(
                  from: Data(text[start.lowerBound..<end.upperBound].utf8), format: nil
              ) as? [String: Any],
              let entitlements = plist["Entitlements"] as? [String: Any]
        else { return false }  // no profile: App Store build
        return entitlements["aps-environment"] as? String == "development"
    }()
}
