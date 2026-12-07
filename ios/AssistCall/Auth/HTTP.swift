import Foundation

struct HTTPError: LocalizedError {
    let status: Int
    let message: String
    var errorDescription: String? { "\(message) (HTTP \(status))" }
}

/// Tiny JSON / form helpers around URLSession.
enum HTTP {
    static func send(
        _ url: URL,
        method: String = "POST",
        json: Any? = nil,
        form: [String: String]? = nil,
        bearer: String? = nil
    ) async throws -> Any? {
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = method
        if let bearer { req.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization") }
        if let json {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: json)
        } else if let form {
            req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
            var comps = URLComponents()
            comps.queryItems = form.map { URLQueryItem(name: $0.key, value: $0.value) }
            // URLComponents leaves "+" alone, which form decoding reads as a space.
            let body = comps.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B") ?? ""
            req.httpBody = Data(body.utf8)
        }

        let (data, response) = try await URLSession.shared.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let body = data.isEmpty ? nil : try? JSONSerialization.jsonObject(with: data)
        guard (200..<300).contains(status) else {
            let dict = body as? [String: Any]
            let message = dict?["message"] as? String
                ?? dict?["error_description"] as? String
                ?? dict?["error"] as? String
                ?? HTTPURLResponse.localizedString(forStatusCode: status)
            throw HTTPError(status: status, message: message)
        }
        return body
    }
}
