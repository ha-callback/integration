package com.example.assistcall.auth

import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.FormBody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject

class HttpException(val status: Int, message: String) : IOException(message)

/** Tiny JSON / form helpers around OkHttp. */
object Http {
    val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .pingInterval(15, TimeUnit.SECONDS) // keeps call WebSockets alive
        .build()

    suspend fun send(
        url: String,
        method: String = "POST",
        json: JSONObject? = null,
        form: Map<String, String>? = null,
        bearer: String? = null,
    ): Any? = withContext(Dispatchers.IO) {
        val body: RequestBody? = when {
            json != null -> json.toString().toRequestBody("application/json".toMediaType())
            form != null -> FormBody.Builder().apply { form.forEach { (k, v) -> add(k, v) } }.build()
            method == "POST" -> ByteArray(0).toRequestBody(null)
            else -> null
        }
        val request = Request.Builder().url(url).method(method, body).apply {
            if (bearer != null) header("Authorization", "Bearer $bearer")
        }.build()
        client.newCall(request).execute().use { response ->
            val parsed = parse(response.body.string())
            if (!response.isSuccessful) {
                val obj = parsed as? JSONObject
                val message = obj?.optString("message")?.ifEmpty { null }
                    ?: obj?.optString("error_description")?.ifEmpty { null }
                    ?: obj?.optString("error")?.ifEmpty { null }
                    ?: "HTTP ${response.code}"
                throw HttpException(response.code, message)
            }
            parsed
        }
    }

    private fun parse(text: String): Any? {
        val t = text.trim()
        return try {
            when {
                t.startsWith("{") -> JSONObject(t)
                t.startsWith("[") -> JSONArray(t)
                else -> null
            }
        } catch (_: Exception) {
            null
        }
    }
}
