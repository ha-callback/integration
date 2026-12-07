package com.example.assistcall.call

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.telecom.DisconnectCause
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.core.telecom.CallAttributesCompat
import androidx.core.telecom.CallControlScope
import androidx.core.telecom.CallEndpointCompat
import androidx.core.telecom.CallsManager
import com.example.assistcall.CallActivity
import com.example.assistcall.auth.HaClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** What the call screen shows. */
data class CallUiState(
    val caller: String,
    val phase: Phase,
    val transcript: List<Line> = emptyList(),
    val muted: Boolean = false,
    val speaker: Boolean = false,
) {
    enum class Phase { RINGING, CONNECTING, ACTIVE }
    data class Line(val role: String, val text: String)
}

/**
 * Bridges FCM pushes, Android Telecom (via androidx core-telecom, so
 * Bluetooth headsets, cars and watches see a real call), the notification
 * and the call session. One call at a time.
 */
object CallManager {
    private const val TAG = "AssistCall"

    private lateinit var app: Context
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var callsManager: CallsManager? = null

    private val _state = MutableStateFlow<CallUiState?>(null)
    val state: StateFlow<CallUiState?> = _state
    private val _lastTranscript = MutableStateFlow<List<CallUiState.Line>>(emptyList())
    val lastTranscript: StateFlow<List<CallUiState.Line>> = _lastTranscript

    private var current: Call? = null

    private class Call(val callId: String, val caller: String) {
        lateinit var session: CallSession
        var telecom: CallControlScope? = null
        var telecomJob: Job? = null
        var ringJob: Job? = null
        var answered = false
        var ended = false
        var endpoints: List<CallEndpointCompat> = emptyList()
    }

    fun init(context: Context) {
        app = context.applicationContext
        callsManager = runCatching {
            CallsManager(app).apply { registerAppWithTelecom(CallsManager.CAPABILITY_BASELINE) }
        }.onFailure { Log.w(TAG, "Telecom unavailable; using notifications only", it) }.getOrNull()
    }

    // region Incoming

    fun incoming(callId: String, caller: String, ringTimeoutSeconds: Int) = scope.launch {
        if (current != null) {
            HaClient.decline(callId, "busy")
            return@launch
        }
        val call = Call(callId, caller)
        current = call
        call.session = CallSession(app, callId, sessionListener(call))
        _state.value = CallUiState(caller, CallUiState.Phase.RINGING)

        // Connect while ringing so Home Assistant can stop the ringing if
        // another phone answers first.
        call.session.connect()
        val ringMs = ringTimeoutSeconds * 1000L
        Notifications.showIncoming(app, caller, ringMs)
        call.ringJob = scope.launch {
            delay(ringMs)
            if (!call.answered) finish(call, "missed", notifyServer = true)
        }
        call.telecomJob = scope.launch { addToTelecom(call) }
    }

    private suspend fun addToTelecom(call: Call) {
        val manager = callsManager ?: return
        val attributes = CallAttributesCompat(
            call.caller,
            Uri.fromParts("assistcall", call.callId, null),
            CallAttributesCompat.DIRECTION_INCOMING,
            CallAttributesCompat.CALL_TYPE_AUDIO_CALL,
        )
        try {
            manager.addCall(
                attributes,
                onAnswer = { answer(fromTelecom = true) },
                onDisconnect = { finishFromTelecom(call) },
                onSetActive = {},
                onSetInactive = {},
            ) {
                call.telecom = this
                launch { isMuted.collect { muted -> setMuted(muted, fromTelecom = true) } }
                launch { availableEndpoints.collect { call.endpoints = it } }
                launch {
                    currentCallEndpoint.collect { endpoint ->
                        _state.update { it?.copy(speaker = endpoint.type == CallEndpointCompat.TYPE_SPEAKER) }
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Could not add call to Telecom", e)
        }
    }

    // endregion

    // region User actions

    val microphoneAllowed: Boolean
        get() = ContextCompat.checkSelfPermission(app, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    fun answer(fromTelecom: Boolean = false) {
        val call = current ?: return
        if (call.answered || call.ended) return
        call.answered = true
        call.ringJob?.cancel()
        Notifications.cancelIncoming(app)
        _state.update { it?.copy(phase = CallUiState.Phase.CONNECTING) }
        CallService.start(app, call.caller)
        if (!fromTelecom) {
            call.telecom?.let { scope.launch { it.answer(CallAttributesCompat.CALL_TYPE_AUDIO_CALL) } }
        }
        try {
            call.session.answer()
        } catch (e: Exception) {
            Log.w(TAG, "Could not start audio", e)
            finish(call, "failed", notifyServer = true)
            return
        }
        if (fromTelecom) {
            // Answered from a headset or watch: bring up the call screen.
            app.startActivity(
                Intent(app, CallActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
        }
    }

    fun decline() {
        val call = current ?: return
        if (!call.answered) finish(call, "declined", notifyServer = true) else hangUp()
    }

    fun hangUp() {
        val call = current ?: return
        finish(call, "local", notifyServer = true)
    }

    fun setMuted(muted: Boolean, fromTelecom: Boolean = false) {
        val call = current ?: return
        call.session.muted = muted
        _state.update { it?.copy(muted = muted) }
        if (!fromTelecom) {
            // Keep Telecom's view (and headsets) in step when possible.
            @Suppress("DEPRECATION")
            app.getSystemService(AudioManager::class.java).isMicrophoneMute = muted
        }
    }

    fun toggleSpeaker() {
        val call = current ?: return
        val wantSpeaker = !(state.value?.speaker ?: false)
        val telecom = call.telecom
        val target = call.endpoints.firstOrNull {
            it.type == if (wantSpeaker) CallEndpointCompat.TYPE_SPEAKER else CallEndpointCompat.TYPE_EARPIECE
        }
        if (telecom != null && target != null) {
            scope.launch { telecom.requestEndpointChange(target) }
        } else {
            val audio = app.getSystemService(AudioManager::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                if (wantSpeaker) {
                    audio.availableCommunicationDevices
                        .firstOrNull { it.type == android.media.AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
                        ?.let(audio::setCommunicationDevice)
                } else {
                    audio.clearCommunicationDevice()
                }
            } else {
                @Suppress("DEPRECATION")
                audio.isSpeakerphoneOn = wantSpeaker
            }
            _state.update { it?.copy(speaker = wantSpeaker) }
        }
    }

    // endregion

    // region Ending

    private fun sessionListener(call: Call) = object : CallSession.Listener {
        override fun onRemoteEnd(reason: String) = finish(call, reason, notifyServer = false)

        override fun onTranscript(role: String, text: String) {
            _state.update { it?.copy(transcript = it.transcript + CallUiState.Line(role, text)) }
        }

        override fun onConnected() {
            _state.update { it?.copy(phase = CallUiState.Phase.ACTIVE) }
            call.telecom?.let { scope.launch { it.setActive() } }
        }
    }

    /** Telecom ended the call (e.g. declined from a watch or car). */
    private fun finishFromTelecom(call: Call) {
        if (call.ended) return
        call.telecom = null // already disconnected
        finish(call, if (call.answered) "local" else "declined", notifyServer = true)
    }

    /**
     * End the call everywhere. [reason]: declined, missed, local, remote,
     * answered_elsewhere, failed. [notifyServer]: tell Home Assistant (false
     * when Home Assistant ended it).
     */
    private fun finish(call: Call, reason: String, notifyServer: Boolean) {
        if (call.ended) return
        call.ended = true
        call.ringJob?.cancel()

        if (notifyServer) {
            when {
                !call.answered -> {
                    val serverReason = if (reason == "missed") "missed" else "declined"
                    call.session.decline(serverReason)
                    // Also over HTTP, in case the socket isn't connected.
                    scope.launch { HaClient.decline(call.callId, serverReason) }
                }
                else -> call.session.hangUp()
            }
        }

        call.telecom?.let { telecom ->
            val cause = when (reason) {
                "declined" -> DisconnectCause.REJECTED
                "missed" -> DisconnectCause.MISSED
                "local" -> DisconnectCause.LOCAL
                "answered_elsewhere" -> DisconnectCause.ANSWERED_ELSEWHERE
                "failed" -> DisconnectCause.ERROR
                else -> DisconnectCause.REMOTE
            }
            scope.launch {
                runCatching { telecom.disconnect(DisconnectCause(cause)) }
                call.telecomJob?.cancel()
            }
        }

        Notifications.cancelIncoming(app)
        CallService.stop(app)
        _lastTranscript.value = _state.value?.transcript.orEmpty()
        _state.value = null
        if (current === call) current = null
    }

    // endregion
}
