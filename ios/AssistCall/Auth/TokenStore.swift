import Foundation

/// What we keep after signing in. Both sign-in methods (password and QR)
/// end with a normal Home Assistant refresh token for `clientID`.
struct HASession: Codable, Equatable {
    var baseURL: URL
    var clientID: String
    var accessToken: String
    var refreshToken: String
    var expiresAt: Date
}

enum AuthError: LocalizedError {
    case signedOut
    var errorDescription: String? { "Not signed in to Home Assistant" }
}

/// Owns the session and refreshes the access token, one refresh at a time.
actor TokenStore {
    static let shared = TokenStore()
    private static let key = "session"

    private var session: HASession?
    private var refreshTask: Task<HASession, Error>?

    init() {
        if let data = Keychain.load(Self.key) {
            session = try? JSONDecoder().decode(HASession.self, from: data)
        }
    }

    var current: HASession? { session }

    func set(_ new: HASession?) {
        session = new
        refreshTask = nil
        if let new, let data = try? JSONEncoder().encode(new) {
            Keychain.save(data, for: Self.key)
        } else {
            Keychain.delete(Self.key)
        }
    }

    /// A session whose access token is valid for at least another minute.
    func validSession() async throws -> HASession {
        guard let session else { throw AuthError.signedOut }
        if session.expiresAt.timeIntervalSinceNow > 60 { return session }
        if let refreshTask { return try await refreshTask.value }

        let task = Task { try await LoginAPI.refresh(session) }
        refreshTask = task
        defer { refreshTask = nil }
        do {
            let refreshed = try await task.value
            set(refreshed)
            return refreshed
        } catch let error as HTTPError where error.status == 400 || error.status == 403 {
            // The refresh token was revoked (e.g. the phone was deleted in HA).
            set(nil)
            throw AuthError.signedOut
        }
    }
}
