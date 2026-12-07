package com.example.assistcall.auth

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

/** What we keep after signing in (password or QR): a normal HA refresh token. */
data class HaSession(
    val baseUrl: String,
    val clientId: String,
    val accessToken: String,
    val refreshToken: String,
    val expiresAt: Long, // epoch millis
) {
    fun toJson(): String = JSONObject()
        .put("baseUrl", baseUrl).put("clientId", clientId)
        .put("accessToken", accessToken).put("refreshToken", refreshToken)
        .put("expiresAt", expiresAt).toString()

    companion object {
        fun fromJson(text: String): HaSession = JSONObject(text).run {
            HaSession(
                getString("baseUrl"), getString("clientId"), getString("accessToken"),
                getString("refreshToken"), getLong("expiresAt"),
            )
        }
    }
}

class SignedOutException : Exception("Not signed in to Home Assistant")

/** Stores the session encrypted with an Android Keystore key; refreshes tokens. */
object TokenStore {
    private const val KEY_ALIAS = "assist_call_session"
    private const val PREF_SESSION = "session"

    lateinit var prefs: SharedPreferences
        private set
    private val mutex = Mutex()
    private val _session = MutableStateFlow<HaSession?>(null)
    val session: StateFlow<HaSession?> = _session

    fun init(context: Context) {
        prefs = context.getSharedPreferences("assist_call", Context.MODE_PRIVATE)
        _session.value = prefs.getString(PREF_SESSION, null)?.let { stored ->
            runCatching { HaSession.fromJson(decrypt(stored)) }.getOrNull()
        }
    }

    fun set(new: HaSession?) {
        _session.value = new
        prefs.edit().apply {
            if (new == null) remove(PREF_SESSION) else putString(PREF_SESSION, encrypt(new.toJson()))
        }.apply()
    }

    /** A session whose access token is valid for at least another minute. */
    suspend fun valid(): HaSession = mutex.withLock {
        val current = _session.value ?: throw SignedOutException()
        if (current.expiresAt - System.currentTimeMillis() > 60_000) return current
        try {
            LoginApi.refresh(current).also { set(it) }
        } catch (e: HttpException) {
            if (e.status == 400 || e.status == 403) {
                // Refresh token revoked (e.g. the phone was deleted in HA).
                set(null)
                throw SignedOutException()
            }
            throw e
        }
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(
                KeyGenParameterSpec.Builder(
                    KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                )
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build(),
            )
        }.generateKey()
    }

    private fun encrypt(text: String): String {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        val sealed = cipher.iv + cipher.doFinal(text.toByteArray())
        return Base64.encodeToString(sealed, Base64.NO_WRAP)
    }

    private fun decrypt(stored: String): String {
        val raw = Base64.decode(stored, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw, 0, 12))
        }
        return String(cipher.doFinal(raw, 12, raw.size - 12))
    }
}
