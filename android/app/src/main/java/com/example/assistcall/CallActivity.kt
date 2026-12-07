package com.example.assistcall

import android.Manifest
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.example.assistcall.call.CallManager
import com.example.assistcall.ui.AppTheme
import com.example.assistcall.ui.CallScreen

/** Incoming / ongoing call screen. Shows over the lock screen. */
class CallActivity : ComponentActivity() {
    private val micPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        // Home Assistant needs to hear the answer, so a call without the mic is useless.
        if (granted) CallManager.answer() else CallManager.decline()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handle(intent)
        setContent {
            AppTheme {
                val state = CallManager.state.collectAsStateWithLifecycle().value
                if (state == null) {
                    LaunchedEffect(Unit) { finish() }
                } else {
                    CallScreen(
                        state = state,
                        onAnswer = ::answer,
                        onDecline = CallManager::decline,
                        onHangUp = CallManager::hangUp,
                        onMute = CallManager::setMuted,
                        onSpeaker = CallManager::toggleSpeaker,
                    )
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    private fun handle(intent: Intent?) {
        if (intent?.action == ACTION_ANSWER) answer()
    }

    private fun answer() {
        if (CallManager.microphoneAllowed) CallManager.answer()
        else micPermission.launch(Manifest.permission.RECORD_AUDIO)
    }

    companion object {
        const val ACTION_ANSWER = "com.example.assistcall.ANSWER"
    }
}
