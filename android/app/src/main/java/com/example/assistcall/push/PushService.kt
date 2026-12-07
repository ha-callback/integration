package com.example.assistcall.push

import android.util.Log
import com.example.assistcall.auth.HaClient
import com.example.assistcall.auth.TokenStore
import com.example.assistcall.call.CallManager
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/** Receives the high-priority FCM data messages that ring the phone. */
class PushService : FirebaseMessagingService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    override fun onMessageReceived(message: RemoteMessage) {
        val data = message.data
        if (data["call_id"].isNullOrEmpty()) return
        CallManager.incoming(
            callId = data.getValue("call_id"),
            caller = data["caller"] ?: "Home Assistant",
            ringTimeoutSeconds = data["ring_timeout"]?.toIntOrNull() ?: 30,
        )
    }

    override fun onNewToken(token: String) {
        if (TokenStore.session.value == null) return
        scope.launch {
            runCatching { HaClient.register(applicationContext, token) }
                .onFailure { Log.w("AssistCall", "Re-registering failed", it) }
        }
    }
}
