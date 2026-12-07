package com.example.assistcall.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.example.assistcall.auth.HaClient
import com.example.assistcall.auth.HaSession
import com.example.assistcall.auth.LoginApi
import com.example.assistcall.auth.LoginField
import com.example.assistcall.auth.LoginStep
import com.example.assistcall.auth.SignedOutException
import com.example.assistcall.auth.TokenStore
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/** Sign-in state (login flow or QR pairing) and registration status. */
class AppViewModel(app: Application) : AndroidViewModel(app) {
    val session: StateFlow<HaSession?> = TokenStore.session

    val registration = MutableStateFlow("Not registered")
    val deviceName = MutableStateFlow(HaClient.deviceName(app))

    // Login form
    val serverUrl = MutableStateFlow("http://homeassistant.local:8123")
    val fields = MutableStateFlow<List<LoginField>>(emptyList())
    val values = MutableStateFlow<Map<String, String>>(emptyMap())
    val error = MutableStateFlow<String?>(null)
    val busy = MutableStateFlow(false)
    private var flowId: String? = null
    private var baseUrl: String? = null

    val inFlow get() = flowId != null

    fun next() = launchBusy {
        val step = if (flowId != null && baseUrl != null) {
            val submitted = fields.value.associate { f ->
                f.name to (values.value[f.name] ?: f.options.firstOrNull()?.first ?: "")
            }
            LoginApi.submit(baseUrl!!, flowId!!, submitted)
        } else {
            val url = LoginApi.normalize(serverUrl.value)
                ?: throw IllegalArgumentException("Enter your Home Assistant URL")
            baseUrl = url
            LoginApi.start(url)
        }
        when (step) {
            is LoginStep.Form -> {
                if (step.fields != fields.value) values.value = emptyMap()
                flowId = step.flowId
                fields.value = step.fields
                error.value = step.error
            }
            is LoginStep.Done -> signedIn(step.session)
        }
    }

    fun resetLogin() {
        flowId = null
        fields.value = emptyList()
        values.value = emptyMap()
        error.value = null
    }

    fun setValue(name: String, value: String) {
        values.value = values.value + (name to value)
    }

    /** assistcall://pair?url=...&code=... from the QR code. */
    fun pair(link: String) = launchBusy {
        val (url, code) = LoginApi.parsePairingLink(link)
            ?: throw IllegalArgumentException("That is not an Assist Call pairing code")
        signedIn(LoginApi.pair(url, code))
    }

    private suspend fun signedIn(session: HaSession) {
        TokenStore.set(session)
        resetLogin()
        doRegister()
    }

    fun register() {
        viewModelScope.launch { doRegister() }
    }

    private suspend fun doRegister() {
        if (TokenStore.session.value == null) return
        registration.value = try {
            HaClient.register(getApplication())
        } catch (_: SignedOutException) {
            "Signed out"
        } catch (e: Exception) {
            "Registration failed: ${e.message}"
        }
    }

    fun setDeviceName(name: String) {
        deviceName.value = name
        HaClient.setDeviceName(name)
    }

    fun signOut() = viewModelScope.launch {
        HaClient.unregister()
        TokenStore.session.value?.let { LoginApi.revoke(it) }
        TokenStore.set(null)
        HaClient.clearRelayCache()
        registration.value = "Not registered"
    }

    private fun launchBusy(block: suspend () -> Unit) = viewModelScope.launch {
        busy.value = true
        error.value = null
        try {
            block()
        } catch (e: Exception) {
            error.value = e.message ?: e.toString()
        } finally {
            busy.value = false
        }
    }
}
