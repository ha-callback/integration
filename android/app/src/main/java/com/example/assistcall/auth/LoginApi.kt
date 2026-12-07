package com.example.assistcall.auth

import android.net.Uri
import org.json.JSONArray
import org.json.JSONObject

/** One field of a Home Assistant login form (username, password, MFA code...). */
data class LoginField(
    val name: String,
    val required: Boolean,
    val options: List<Pair<String, String>>, // value to label; non-empty = picker
) {
    val isSecret get() = "password" in name
    val label: String
        get() = when (name) {
            "username" -> "Username"
            "password" -> "Password"
            "code" -> "Two-factor code"
            "multi_factor_auth_module" -> "Two-factor method"
            else -> name.replace('_', ' ').replaceFirstChar { it.uppercase() }
        }
}

sealed interface LoginStep {
    data class Form(val flowId: String, val fields: List<LoginField>, val error: String?) : LoginStep
    data class Done(val session: HaSession) : LoginStep
}

/**
 * Native sign-in with Home Assistant's login flow API (/auth/login_flow then
 * /auth/token), so users type their normal HA username and password; MFA
 * steps are supported. The client id is the server's own origin and the
 * redirect URI is on the same origin, which HA accepts without fetching
 * anything. Same scheme as the iOS app.
 */
object LoginApi {
    fun clientId(baseUrl: String): String {
        val uri = Uri.parse(baseUrl)
        return "${uri.scheme}://${uri.encodedAuthority}/"
    }

    fun normalize(text: String): String? {
        var t = text.trim()
        if (!t.contains("://")) t = "http://$t"
        t = t.trimEnd('/')
        val uri = Uri.parse(t)
        if (uri.host.isNullOrEmpty() || uri.scheme !in listOf("http", "https")) return null
        return t
    }

    suspend fun start(baseUrl: String): LoginStep {
        val client = clientId(baseUrl)
        val providers = Http.send("$baseUrl/auth/providers", method = "GET")
        val list = (providers as? JSONObject)?.optJSONArray("providers") ?: providers as? JSONArray ?: JSONArray()
        val all = (0 until list.length()).map { list.getJSONObject(it) }
        val provider = all.firstOrNull { it.optString("type") == "homeassistant" } ?: all.firstOrNull()
        val handler = JSONArray()
            .put(provider?.optString("type")?.ifEmpty { null } ?: "homeassistant")
            .put(if (provider == null || provider.isNull("id")) JSONObject.NULL else provider.get("id"))

        val result = Http.send(
            "$baseUrl/auth/login_flow",
            json = JSONObject()
                .put("client_id", client)
                .put("handler", handler)
                .put("redirect_uri", "$client?auth_callback=1"),
        )
        return handle(result, baseUrl)
    }

    suspend fun submit(baseUrl: String, flowId: String, values: Map<String, String>): LoginStep {
        val body = JSONObject().put("client_id", clientId(baseUrl))
        values.forEach { (k, v) -> body.put(k, v) }
        return handle(Http.send("$baseUrl/auth/login_flow/$flowId", json = body), baseUrl)
    }

    private suspend fun handle(result: Any?, baseUrl: String): LoginStep {
        val obj = result as? JSONObject ?: throw HttpException(0, "Unexpected login response")
        return when (val type = obj.optString("type")) {
            "form" -> {
                val schema = obj.optJSONArray("data_schema") ?: JSONArray()
                val fields = (0 until schema.length()).map { i ->
                    val item = schema.getJSONObject(i)
                    LoginField(item.getString("name"), item.optBoolean("required", true), parseOptions(item.opt("options")))
                }
                val errors = obj.optJSONObject("errors")
                val error = errors?.keys()?.asSequence()?.firstOrNull()?.let { describe(errors.getString(it)) }
                LoginStep.Form(obj.getString("flow_id"), fields, error)
            }
            "create_entry" -> LoginStep.Done(exchange(obj.getString("result"), baseUrl))
            else -> throw HttpException(0, "Login stopped: ${obj.optString("reason", type)}")
        }
    }

    private fun parseOptions(raw: Any?): List<Pair<String, String>> = when (raw) {
        is JSONArray -> (0 until raw.length()).mapNotNull { i ->
            val pair = raw.optJSONArray(i) ?: return@mapNotNull null
            if (pair.length() == 2) pair.get(0).toString() to pair.get(1).toString() else null
        }
        is JSONObject -> raw.keys().asSequence().map { it to raw.getString(it) }.toList()
        else -> emptyList()
    }

    private fun describe(error: String) = when (error) {
        "invalid_auth" -> "Wrong username or password."
        "invalid_code" -> "Wrong code."
        else -> error.replace('_', ' ')
    }

    private suspend fun exchange(code: String, baseUrl: String): HaSession {
        val client = clientId(baseUrl)
        val result = Http.send(
            "$baseUrl/auth/token",
            form = mapOf("grant_type" to "authorization_code", "code" to code, "client_id" to client),
        )
        return session(result, baseUrl, client, null)
    }

    suspend fun refresh(s: HaSession): HaSession {
        val result = Http.send(
            "${s.baseUrl}/auth/token",
            form = mapOf("grant_type" to "refresh_token", "refresh_token" to s.refreshToken, "client_id" to s.clientId),
        )
        return session(result, s.baseUrl, s.clientId, s.refreshToken)
    }

    /** Redeem a one-time code from the "Pairing QR code" image in Home Assistant. */
    suspend fun pair(baseUrl: String, code: String): HaSession {
        val client = clientId(baseUrl)
        val result = Http.send(
            "$baseUrl/api/assist_call/pair",
            json = JSONObject().put("code", code).put("client_id", client),
        )
        return session(result, baseUrl, client, null)
    }

    /** Parse assistcall://pair?url=...&code=... into (baseUrl, code). */
    fun parsePairingLink(link: String): Pair<String, String>? {
        val uri = Uri.parse(link)
        if (uri.scheme != "assistcall" || uri.host != "pair") return null
        val url = uri.getQueryParameter("url")?.let(::normalize) ?: return null
        val code = uri.getQueryParameter("code") ?: return null
        return url to code
    }

    suspend fun revoke(s: HaSession) {
        runCatching { Http.send("${s.baseUrl}/auth/revoke", form = mapOf("token" to s.refreshToken)) }
    }

    private fun session(result: Any?, baseUrl: String, clientId: String, refreshToken: String?): HaSession {
        val obj = result as? JSONObject ?: throw HttpException(0, "Unexpected token response")
        val refresh = obj.optString("refresh_token").ifEmpty { null } ?: refreshToken
            ?: throw HttpException(0, "No refresh token")
        val expiresIn = obj.optLong("expires_in", 1800)
        return HaSession(
            baseUrl, clientId, obj.getString("access_token"), refresh,
            System.currentTimeMillis() + expiresIn * 1000,
        )
    }
}
