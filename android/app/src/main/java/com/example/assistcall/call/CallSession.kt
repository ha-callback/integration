package com.example.assistcall.call

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.example.assistcall.auth.Http
import com.example.assistcall.auth.HaClient
import java.io.ByteArrayOutputStream
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject

/**
 * One call: the WebSocket to Home Assistant plus the audio engine.
 * Same protocol as the iOS app (see the integration's spec).
 *
 * The socket opens as soon as the phone rings, so Home Assistant can stop the
 * ringing when another phone answers first. If that early connection drops,
 * answering connects again. Everything except the mic callback runs on main.
 */
class CallSession(
    context: Context,
    val callId: String,
    private val listener: Listener,
) {
    interface Listener {
        /** Home Assistant ended the call. [reason]: answered_elsewhere, missed, remote, failed. */
        fun onRemoteEnd(reason: String)
        fun onTranscript(role: String, text: String)
        fun onConnected()
    }

    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val cacheDir = context.cacheDir
    private val audio = CallAudio(context)

    private var socket: WebSocket? = null
    private var socketOpen = false
    private var connecting = false
    private var answered = false
    private var readySent = false
    private var finished = false
    @Volatile private var listening = false
    @Volatile var muted = false

    private var incoming: Incoming? = null

    private class Incoming(val id: Int, val rate: Int, val channels: Int) {
        val data = ByteArrayOutputStream()
    }

    // region Lifecycle

    fun connect() {
        if (finished || socket != null || connecting) return
        connecting = true
        scope.launch {
            try {
                val request = HaClient.callSocketRequest(callId)
                if (!finished) socket = Http.client.newWebSocket(request, SocketListener())
            } catch (e: Exception) {
                Log.w(TAG, "Could not connect call", e)
                if (answered) end("failed")
            } finally {
                connecting = false
            }
        }
    }

    /** The user answered. Throws if the microphone can't be opened. */
    fun answer() {
        if (answered) return
        answered = true
        audio.start { pcm ->
            if (listening && !muted) socket?.send(pcm.toByteString())
        }
        if (socket == null) connect() else sendReadyIfPossible()
    }

    /** Declined, or stopped ringing unanswered ("missed"). */
    fun decline(reason: String = "declined") {
        if (finished) return
        send(JSONObject().put("type", "decline").put("reason", reason))
        teardown()
    }

    /** The user hung up. */
    fun hangUp() {
        if (finished) return
        send(JSONObject().put("type", "hangup"))
        teardown()
    }

    private fun end(reason: String) {
        if (finished) return
        teardown()
        listener.onRemoteEnd(reason)
    }

    private fun teardown() {
        finished = true
        listening = false
        audio.shutdown()
        socket?.close(1000, null)
        socket = null
        socketOpen = false
        scope.cancel()
    }

    private fun socketLost(ws: WebSocket) {
        if (finished || ws !== socket) return
        if (answered) {
            end(if (readySent) "remote" else "failed")
        } else {
            // Only the early connection dropped; answering reconnects.
            socket = null
            socketOpen = false
        }
    }

    private fun sendReadyIfPossible() {
        if (!answered || !socketOpen || !audio.running || readySent) return
        readySent = true
        send(JSONObject().put("type", "ready"))
        listener.onConnected()
    }

    private fun send(message: JSONObject) {
        socket?.send(message.toString())
    }

    private fun played(id: Int) = send(JSONObject().put("type", "played").put("id", id))

    // endregion

    // region Messages

    private inner class SocketListener : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            main.post {
                if (webSocket !== socket || finished) return@post
                socketOpen = true
                if (!answered) send(JSONObject().put("type", "ringing"))
                sendReadyIfPossible()
            }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            main.post {
                if (webSocket === socket && !finished) handle(text)
            }
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            main.post {
                if (webSocket === socket && !finished) incoming?.data?.write(bytes.toByteArray())
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(1000, null)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            main.post {
                socketLost(webSocket)
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            main.post {
                Log.w(TAG, "Call socket failed", t)
                socketLost(webSocket)
            }
        }
    }

    private fun handle(text: String) {
        val msg = runCatching { JSONObject(text) }.getOrNull() ?: return
        val id = msg.optInt("id")
        when (msg.optString("type")) {
            "audio_start" -> incoming = Incoming(id, msg.optInt("rate", 16000), msg.optInt("channels", 1))
            "audio_end" -> {
                val item = incoming?.takeIf { it.id == id } ?: return played(id)
                incoming = null
                audio.playPcm(item.data.toByteArray(), item.rate, item.channels) { played(id) }
            }
            "tone" -> audio.playTone(Tone.named(msg.optString("name"))) { played(id) }
            "play_url" -> playUrl(msg.optString("url"), id)
            "listen" -> {
                audio.playTone(Tone.LISTEN) {}
                listening = true
            }
            "stop_listening" -> listening = false
            "transcript" -> listener.onTranscript(msg.optString("role"), msg.optString("text"))
            "hangup" -> end(if (answered) "remote" else "missed")
            "cancel" -> end(if (msg.optString("reason") == "answered_elsewhere") "answered_elsewhere" else "missed")
        }
    }

    private fun playUrl(path: String, id: Int) {
        scope.launch {
            try {
                val (url, token) = HaClient.resolve(path)
                val file = withContext(Dispatchers.IO) {
                    val request = Request.Builder().url(url).header("Authorization", "Bearer $token").build()
                    Http.client.newCall(request).execute().use { response ->
                        if (!response.isSuccessful) error("HTTP ${response.code}")
                        File.createTempFile("announce", ".media", cacheDir).also { f ->
                            f.outputStream().use { response.body.byteStream().copyTo(it) }
                        }
                    }
                }
                audio.playFile(file) { played(id) }
            } catch (e: Exception) {
                Log.w(TAG, "Could not play $path", e)
                played(id)
            }
        }
    }

    // endregion

    companion object {
        private const val TAG = "AssistCall"
    }
}
