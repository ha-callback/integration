import Foundation
#if os(macOS)
import AppKit
#else
import UIKit
#endif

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
        get { UserDefaults.standard.string(forKey: "device_name") ?? defaultDeviceName }
        set { UserDefaults.standard.set(newValue, forKey: "device_name") }
    }

    static func register(voipToken: String?) async throws {
        let s = try await TokenStore.shared.validSession()
        var body: [String: Any] = [
            "device_id": deviceID,
            "name": deviceName,
            "platform": PushManager.platform,
            "model": modelIdentifier,
            "app_version": Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0",
            "sandbox": APSEnvironment.isSandbox,
        ]
        if let voipToken {
            if let relay = try await RelayClient.registration(
                pushToken: voipToken, sandbox: APSEnvironment.isSandbox, platform: PushManager.relayPlatform
            ) {
                // App Store build: Home Assistant rings us through the relay.
                body["push_url"] = relay.pushURL
                body["relay_token"] = relay.relayToken
            } else {
                // Self-built: Home Assistant pushes directly with its own key
                // (on macOS this is the regular device token, not a VoIP one).
                body["voip_token"] = voipToken
                body["sandbox"] = APSEnvironment.isSandbox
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

    private static var defaultDeviceName: String {
        #if os(macOS)
        return Host.current().localizedName ?? "Mac"
        #else
        return UIDevice.current.name
        #endif
    }

    /// e.g. "iPhone16,1", "iPad14,3", "RealityDevice14,1", "Mac15,6".
    private static var modelIdentifier: String {
        #if os(macOS)
        var size = 0
        sysctlbyname("hw.model", nil, &size, nil, 0)
        var model = [CChar](repeating: 0, count: max(size, 1))
        sysctlbyname("hw.model", &model, &size, nil, 0)
        return String(cString: model)
        #else
        var info = utsname()
        uname(&info)
        return withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        #endif
    }
}

/// Which APNs environment this build's push tokens belong to. Xcode builds
/// use the sandbox; TestFlight and App Store builds use production.
enum APSEnvironment {
    static let isSandbox: Bool = {
        #if os(macOS)
        let url: URL? = Bundle.main.bundleURL.appending(path: "Contents/embedded.provisionprofile")
        let key = "com.apple.developer.aps-environment"
        #else
        let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision")
        let key = "aps-environment"
        #endif
        guard let url,
              let data = try? Data(contentsOf: url),
              let text = String(data: data, encoding: .isoLatin1),
              let start = text.range(of: "<plist"),
              let end = text.range(of: "</plist>"),
              let plist = try? PropertyListSerialization.propertyList(
                  from: Data(text[start.lowerBound..<end.upperBound].utf8), format: nil
              ) as? [String: Any],
              let entitlements = plist["Entitlements"] as? [String: Any]
        else { return false }  // no profile: App Store build
        return entitlements[key] as? String == "development"
    }()
}
