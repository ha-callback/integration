package com.example.assistcall

import android.app.Application
import com.example.assistcall.auth.TokenStore
import com.example.assistcall.call.CallManager
import com.example.assistcall.call.Notifications

class AssistCallApp : Application() {
    override fun onCreate() {
        super.onCreate()
        TokenStore.init(this)
        Notifications.createChannels(this)
        CallManager.init(this)
    }
}
