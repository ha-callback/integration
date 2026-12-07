package com.example.assistcall.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.FilledIconToggleButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import com.example.assistcall.call.CallUiState

@Composable
fun CallScreen(
    state: CallUiState,
    onAnswer: () -> Unit,
    onDecline: () -> Unit,
    onHangUp: () -> Unit,
    onMute: (Boolean) -> Unit,
    onSpeaker: () -> Unit,
) {
    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.surface) {
        Column(
            Modifier.padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Spacer(Modifier.size(48.dp))
            Text(state.caller, style = MaterialTheme.typography.headlineMedium)
            Text(
                when (state.phase) {
                    CallUiState.Phase.RINGING -> "Incoming call"
                    CallUiState.Phase.CONNECTING -> "Connecting…"
                    CallUiState.Phase.ACTIVE -> "Connected"
                },
                style = MaterialTheme.typography.bodyLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            LazyColumn(
                Modifier.weight(1f).fillMaxWidth().padding(vertical = 24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                items(state.transcript) { TranscriptLine(it.role, it.text) }
            }
            if (state.phase == CallUiState.Phase.RINGING) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                    RoundButton(Icons.Default.CallEnd, "Decline", Color(0xFFE53935), onDecline)
                    RoundButton(Icons.Default.Call, "Answer", Color(0xFF43A047), onAnswer)
                }
            } else {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                    FilledIconToggleButton(
                        checked = state.muted,
                        onCheckedChange = onMute,
                        modifier = Modifier.size(64.dp),
                    ) {
                        Icon(if (state.muted) Icons.Default.MicOff else Icons.Default.Mic, "Mute")
                    }
                    RoundButton(Icons.Default.CallEnd, "Hang up", Color(0xFFE53935), onHangUp)
                    FilledIconToggleButton(
                        checked = state.speaker,
                        onCheckedChange = { onSpeaker() },
                        modifier = Modifier.size(64.dp),
                    ) {
                        Icon(Icons.Default.VolumeUp, "Speaker")
                    }
                }
            }
            Spacer(Modifier.size(32.dp))
        }
    }
}

@Composable
private fun RoundButton(icon: ImageVector, label: String, color: Color, onClick: () -> Unit) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        FilledIconButton(
            onClick = onClick,
            shape = CircleShape,
            colors = IconButtonDefaults.filledIconButtonColors(containerColor = color, contentColor = Color.White),
            modifier = Modifier.size(72.dp),
        ) { Icon(icon, label, Modifier.size(32.dp)) }
        Text(label, style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(top = 8.dp))
    }
}
