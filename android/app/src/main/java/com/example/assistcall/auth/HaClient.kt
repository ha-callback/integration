package com.example.assistcall.auth

import android.content.Context
import android.os.Build
import android.provider.Settings
import com.example.assistcall.BuildConfig
import com.google.firebase.FirebaseApp
import com.google.firebase.messaging.FirebaseMessaging
import java.util.UUID
import kotlinx.coroutines.tasks.await
import okhttp3.Request
import org.json.JSONObject

/** Calls to the Assist Call integration and to the push relay. */
object HaClient {
    private val prefs get() = TokenStore.prefs

    /** Stable id for this install, used as the Home Assistant device id. */
    val deviceId: String
        get() = prefs.getString("device_id", null)
            ?: UUID.randomUUID().toString().also { prefs.edit().putString("device_id", it).apply() }

    fun deviceName(context: Context): String = prefs.getString("device_name", null)
        ?: Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
        ?: Build.MODEL

    fun setDeviceName(name: String) = prefs.edit().putString("device_name", name).apply()

    /** FCM token, or null when Firebase isn't configured in this build. */
    suspend fun fcmToken(context: Context): String? {
        if (FirebaseApp.getApps(context).isEmpty()) return null
        return runCatching { FirebaseMessaging.getInstance().token.await() }.getOrNull()
    }

    /** Register (or refresh) this phone in Home Assistant. Returns a status line. */
    suspend fun register(context: Context, fcmToken: String? = null): String {
        val session = TokenStore.valid()
        val token = fcmToken ?: fcmToken(context)
        val body = JSONObject()
            .put("device_id", deviceId)
            .put("name", deviceName(context))
            .put("platform", "android")
            .put("model", "${Build.MANUFACTURER} ${Build.MODEL}")
            .put("app_version", BuildConfig.VERSION_NAME)
        val relay = if (token != null) Relay.registration(token) else null
        if (relay != null) {
            body.put("push_url", relay.first).put("relay_token", relay.second)
        }
        try {
            Http.send("${session.baseUrl}/api/assist_call/devices", json = body, bearer = session.accessToken)
        } catch (e: HttpException) {
            if (e.status == 404) return "Install the Assist Call integration in Home Assistant"
            throw e
        }
        return when {
            token == null -> "Registered, but push isn't set up (no Firebase config)"
            relay == null -> "Registered, but no push relay is configured"
            else -> "Ready to receive calls"
        }
    }

    suspend fun unregister() {
        val s = runCatching { TokenStore.valid() }.getOrNull() ?: return
        runCatching {
            Http.send("${s.baseUrl}/api/assist_call/devices/$deviceId", method = "DELETE", bearer = s.accessToken)
        }
    }

    suspend fun decline(callId: String, reason: String) {
        val s = runCatching { TokenStore.valid() }.getOrNull() ?: return
        runCatching {
            Http.send("${s.baseUrl}/api/assist_call/calls/$callId/decline?reason=$reason", bearer = s.accessToken)
        }
    }

    suspend fun callSocketRequest(callId: String): Request {
        val s = TokenStore.valid()
        val url = "${s.baseUrl}/api/assist_call/calls/$callId/ws"
            .replaceFirst("https://", "wss://").replaceFirst("http://", "ws://")
        return Request.Builder().url(url).header("Authorization", "Bearer ${s.accessToken}").build()
    }

    /** Absolute URL and bearer token for a path Home Assistant sent us. */
    suspend fun resolve(path: String): Pair<String, String> {
        val s = TokenStore.valid()
        return (if (path.contains("://")) path else s.baseUrl + path) to s.accessToken
    }

    /** The push relay that holds the FCM credentials (relay repo). */
    private object Relay {
        /** (push_url, relay_token), cached per FCM token. */
        suspend fun registration(fcmToken: String): Pair<String, String>? {
            val relayUrl = BuildConfig.RELAY_URL.trimEnd('/').ifEmpty { return null }
            val cacheKey = "relay:$relayUrl|$fcmToken"
            prefs.getString(cacheKey, null)?.let {
                val obj = JSONObject(it)
                return obj.getString("push_url") to obj.getString("relay_token")
            }
            val result = Http.send(
                "$relayUrl/v1/register",
                json = JSONObject().put("platform", "android").put("fcm_token", fcmToken),
            ) as? JSONObject ?: throw HttpException(0, "Unexpected relay response")
            prefs.edit().apply {
                prefs.all.keys.filter { it.startsWith("relay:") }.forEach(::remove)
                putString(cacheKey, result.toString())
            }.apply()
            return result.getString("push_url") to result.getString("relay_token")
        }
    }

    fun clearRelayCache() = prefs.edit().apply {
        prefs.all.keys.filter { it.startsWith("relay:") }.forEach(::remove)
    }.apply()
}
