package com.example.assistcall.ui

import android.Manifest
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.MenuAnchorType
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.example.assistcall.auth.LoginField
import com.example.assistcall.call.CallManager
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun RootScreen(model: AppViewModel) {
    val session by model.session.collectAsStateWithLifecycle()
    Scaffold(topBar = { TopAppBar(title = { Text("Assist Call") }) }) { padding ->
        Column(
            Modifier
                .padding(padding)
                .padding(horizontal = 16.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            if (session == null) LoginScreen(model) else HomeScreen(model)
            Spacer(Modifier.size(16.dp))
        }
    }
}

@Composable
private fun LoginScreen(model: AppViewModel) {
    val context = LocalContext.current
    val url by model.serverUrl.collectAsStateWithLifecycle()
    val fields by model.fields.collectAsStateWithLifecycle()
    val values by model.values.collectAsStateWithLifecycle()
    val error by model.error.collectAsStateWithLifecycle()
    val busy by model.busy.collectAsStateWithLifecycle()

    Card {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { scanQr(context, model) }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Default.QrCodeScanner, contentDescription = null)
                Spacer(Modifier.size(8.dp))
                Text("Scan pairing QR code")
            }
            Text(
                "In Home Assistant open the Assist Call device, press \"New pairing code\" " +
                    "and scan the QR code. No password needed.",
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }

    Text("Or sign in with your Home Assistant account", style = MaterialTheme.typography.titleSmall)
    OutlinedTextField(
        value = url,
        onValueChange = { model.serverUrl.value = it },
        label = { Text("Server URL") },
        singleLine = true,
        enabled = fields.isEmpty(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        modifier = Modifier.fillMaxWidth(),
    )
    fields.forEach { field ->
        LoginFieldInput(field, values[field.name] ?: field.options.firstOrNull()?.first ?: "") {
            model.setValue(field.name, it)
        }
    }
    error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Button(onClick = { model.next() }, enabled = !busy) {
            Text(if (fields.isEmpty()) "Continue" else "Sign in")
        }
        if (fields.isNotEmpty()) TextButton(onClick = model::resetLogin) { Text("Start over") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LoginFieldInput(field: LoginField, value: String, onChange: (String) -> Unit) {
    if (field.options.isNotEmpty()) {
        var expanded by remember { mutableStateOf(false) }
        ExposedDropdownMenuBox(expanded = expanded, onExpandedChange = { expanded = it }) {
            OutlinedTextField(
                value = field.options.firstOrNull { it.first == value }?.second ?: value,
                onValueChange = {},
                readOnly = true,
                label = { Text(field.label) },
                trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded) },
                modifier = Modifier.menuAnchor(MenuAnchorType.PrimaryNotEditable).fillMaxWidth(),
            )
            ExposedDropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                field.options.forEach { (optionValue, label) ->
                    DropdownMenuItem(text = { Text(label) }, onClick = { onChange(optionValue); expanded = false })
                }
            }
        }
    } else {
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            label = { Text(field.label) },
            singleLine = true,
            visualTransformation = if (field.isSecret) PasswordVisualTransformation() else
                androidx.compose.ui.text.input.VisualTransformation.None,
            keyboardOptions = KeyboardOptions(
                keyboardType = when {
                    field.isSecret -> KeyboardType.Password
                    field.name == "code" -> KeyboardType.Number
                    else -> KeyboardType.Text
                },
            ),
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

/** Google's code scanner: no camera permission or camera code needed. */
private fun scanQr(context: Context, model: AppViewModel) {
    val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
    GmsBarcodeScanning.getClient(context, options).startScan()
        .addOnSuccessListener { barcode -> barcode.rawValue?.let(model::pair) }
        .addOnFailureListener { model.error.value = "Scanner unavailable: ${it.message}" }
}

@Composable
private fun HomeScreen(model: AppViewModel) {
    val context = LocalContext.current
    val session by model.session.collectAsStateWithLifecycle()
    val registration by model.registration.collectAsStateWithLifecycle()
    val name by model.deviceName.collectAsStateWithLifecycle()
    val transcript by CallManager.lastTranscript.collectAsStateWithLifecycle()

    // Re-check permissions whenever we come back from Settings.
    var refresh by remember { mutableIntStateOf(0) }
    LifecycleResumeEffect(Unit) {
        refresh++
        onPauseOrDispose { }
    }

    Card {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Home Assistant", style = MaterialTheme.typography.titleMedium)
            Text(Uri.parse(session?.baseUrl ?: "").host ?: "", style = MaterialTheme.typography.bodyMedium)
            Text(registration, style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(
                value = name,
                onValueChange = model::setDeviceName,
                label = { Text("Name in Home Assistant") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            FilledTonalButton(onClick = model::register) { Text("Save and register again") }
        }
    }

    androidx.compose.runtime.key(refresh) { Permissions(context) }

    if (transcript.isNotEmpty()) {
        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Last call", style = MaterialTheme.typography.titleMedium)
                transcript.forEach { TranscriptLine(it.role, it.text) }
            }
        }
    }

    HorizontalDivider()
    Text(
        "Use the \"Test call\" button on this phone's device page in Home Assistant to try it.",
        style = MaterialTheme.typography.bodySmall,
    )
    OutlinedButton(onClick = { model.signOut() }) { Text("Sign out", color = MaterialTheme.colorScheme.error) }
}

/** The three things that must be allowed for calls to ring and work. */
@Composable
private fun Permissions(context: Context) {
    val granted = { permission: String ->
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED
    }
    var mic by remember { mutableStateOf(granted(Manifest.permission.RECORD_AUDIO)) }
    var notifications by remember {
        mutableStateOf(Build.VERSION.SDK_INT < 33 || granted(Manifest.permission.POST_NOTIFICATIONS))
    }
    val fullScreen = Build.VERSION.SDK_INT < 34 ||
        context.getSystemService(NotificationManager::class.java).canUseFullScreenIntent()

    val micLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { mic = it }
    val notificationLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { notifications = it }

    if (mic && notifications && fullScreen) return
    Card {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Allow these so calls can ring", style = MaterialTheme.typography.titleMedium)
            if (!notifications && Build.VERSION.SDK_INT >= 33) {
                Button(onClick = { notificationLauncher.launch(Manifest.permission.POST_NOTIFICATIONS) }) {
                    Text("Allow notifications")
                }
            }
            if (!fullScreen) {
                Button(onClick = {
                    context.startActivity(
                        Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:${context.packageName}")),
                    )
                }) { Text("Allow full-screen calls") }
            }
            if (!mic) {
                Button(onClick = { micLauncher.launch(Manifest.permission.RECORD_AUDIO) }) {
                    Text("Allow microphone")
                }
            }
            Text(
                "Some phones also stop apps in the background. If calls don't ring, set Assist Call's " +
                    "battery usage to \"Unrestricted\".",
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

@Composable
fun TranscriptLine(role: String, text: String) {
    Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Icon(
            if (role == "user") Icons.Default.Person else Icons.Default.Home,
            contentDescription = role,
            tint = if (role == "user") Color(0xFF1E88E5) else Color(0xFFFB8C00),
        )
        Text(text)
    }
}
