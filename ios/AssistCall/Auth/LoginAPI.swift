import Foundation

/// One field of a Home Assistant login form (username, password, MFA code...).
struct LoginField: Identifiable, Hashable {
    let name: String
    let required: Bool
    let options: [(value: String, label: String)]  // non-empty for pickers
    var id: String { name }
    var isSecret: Bool { name.contains("password") }
    var label: String {
        switch name {
        case "username": return "Username"
        case "password": return "Password"
        case "code": return "Two-factor code"
        case "multi_factor_auth_module": return "Two-factor method"
        default: return name.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    static func == (a: LoginField, b: LoginField) -> Bool { a.name == b.name }
    func hash(into hasher: inout Hasher) { hasher.combine(name) }
}

enum LoginStep {
    case form(flowID: String, fields: [LoginField], error: String?)
    case done(HASession)
}

/// Native sign-in with Home Assistant's own login flow API
/// (`/auth/login_flow` + `/auth/token`), so the user types their normal
/// Home Assistant username and password. Supports MFA steps.
///
/// The client id is the server's own origin and the redirect URI sits on the
/// same origin, which Home Assistant accepts without fetching anything.
enum LoginAPI {
    static func clientID(for baseURL: URL) -> String {
        var comps = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)!
        comps.path = "/"
        comps.query = nil
        comps.fragment = nil
        return comps.url!.absoluteString
    }

    static func normalize(_ text: String) -> URL? {
        var t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !t.contains("://") { t = "http://" + t }
        while t.hasSuffix("/") { t.removeLast() }
        guard let url = URL(string: t), url.host != nil else { return nil }
        return url
    }

    static func start(baseURL: URL) async throws -> LoginStep {
        let client = clientID(for: baseURL)
        // Prefer the username/password provider, else whatever comes first.
        let providers = try await HTTP.send(
            baseURL.appending(path: "auth/providers"), method: "GET"
        )
        let list = (providers as? [String: Any])?["providers"] as? [[String: Any]]
            ?? providers as? [[String: Any]] ?? []
        let provider = list.first { $0["type"] as? String == "homeassistant" } ?? list.first
        let handler: [Any] = [provider?["type"] as? String ?? "homeassistant",
                              provider?["id"] ?? NSNull()]

        let result = try await HTTP.send(
            baseURL.appending(path: "auth/login_flow"),
            json: [
                "client_id": client,
                "handler": handler,
                "redirect_uri": client + "?auth_callback=1",
            ]
        )
        return try await handle(result, baseURL: baseURL)
    }

    static func submit(baseURL: URL, flowID: String, values: [String: String]) async throws -> LoginStep {
        var body: [String: Any] = values
        body["client_id"] = clientID(for: baseURL)
        let result = try await HTTP.send(
            baseURL.appending(path: "auth/login_flow/\(flowID)"), json: body
        )
        return try await handle(result, baseURL: baseURL)
    }

    private static func handle(_ result: Any?, baseURL: URL) async throws -> LoginStep {
        guard let dict = result as? [String: Any], let type = dict["type"] as? String else {
            throw HTTPError(status: 0, message: "Unexpected login response")
        }
        switch type {
        case "form":
            let schema = dict["data_schema"] as? [[String: Any]] ?? []
            let fields = schema.compactMap { item -> LoginField? in
                guard let name = item["name"] as? String else { return nil }
                var options: [(value: String, label: String)] = []
                if let raw = item["options"] as? [[Any]] {
                    options = raw.compactMap { pair -> (value: String, label: String)? in
                        guard pair.count == 2 else { return nil }
                        return (value: "\(pair[0])", label: "\(pair[1])")
                    }
                } else if let raw = item["options"] as? [String: String] {
                    options = raw.map { (value: $0.key, label: $0.value) }
                }
                return LoginField(name: name, required: item["required"] as? Bool ?? true, options: options)
            }
            let errors = dict["errors"] as? [String: String] ?? [:]
            let error = errors.values.first.map(describe)
            return .form(flowID: dict["flow_id"] as? String ?? "", fields: fields, error: error)
        case "create_entry":
            guard let code = dict["result"] as? String else {
                throw HTTPError(status: 0, message: "Login returned no code")
            }
            return .done(try await exchange(code: code, baseURL: baseURL))
        default:
            let reason = dict["reason"] as? String ?? type
            throw HTTPError(status: 0, message: "Login stopped: \(reason)")
        }
    }

    private static func describe(_ error: String) -> String {
        switch error {
        case "invalid_auth": return "Wrong username or password."
        case "invalid_code": return "Wrong code."
        default: return error.replacingOccurrences(of: "_", with: " ")
        }
    }

    private static func exchange(code: String, baseURL: URL) async throws -> HASession {
        let client = clientID(for: baseURL)
        let result = try await HTTP.send(
            baseURL.appending(path: "auth/token"),
            form: ["grant_type": "authorization_code", "code": code, "client_id": client]
        )
        return try session(from: result, baseURL: baseURL, clientID: client, refreshToken: nil)
    }

    static func refresh(_ s: HASession) async throws -> HASession {
        let result = try await HTTP.send(
            s.baseURL.appending(path: "auth/token"),
            form: ["grant_type": "refresh_token", "refresh_token": s.refreshToken, "client_id": s.clientID]
        )
        return try session(from: result, baseURL: s.baseURL, clientID: s.clientID, refreshToken: s.refreshToken)
    }

    /// Redeem a one-time code from the "Pairing QR code" image in Home Assistant.
    static func pair(baseURL: URL, code: String) async throws -> HASession {
        let client = clientID(for: baseURL)
        let result = try await HTTP.send(
            baseURL.appending(path: "api/assist_call/pair"),
            json: ["code": code, "client_id": client]
        )
        return try session(from: result, baseURL: baseURL, clientID: client, refreshToken: nil)
    }

    static func revoke(_ s: HASession) async {
        _ = try? await HTTP.send(s.baseURL.appending(path: "auth/revoke"), form: ["token": s.refreshToken])
    }

    private static func session(from result: Any?, baseURL: URL, clientID: String, refreshToken: String?) throws -> HASession {
        guard let dict = result as? [String: Any],
              let access = dict["access_token"] as? String,
              let refresh = (dict["refresh_token"] as? String) ?? refreshToken
        else { throw HTTPError(status: 0, message: "Unexpected token response") }
        let expiresIn = (dict["expires_in"] as? NSNumber)?.doubleValue ?? 1800
        return HASession(
            baseURL: baseURL, clientID: clientID, accessToken: access,
            refreshToken: refresh, expiresAt: Date().addingTimeInterval(expiresIn)
        )
    }
}
