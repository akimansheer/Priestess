package local.priestess.app

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.disabled
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp

@Composable
internal fun VoiceInput(state: VoiceState, hasConversation: Boolean, model: ChatViewModel) {
    val context = LocalContext.current
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (!granted) model.microphoneDenied()
    }
    val available by rememberUpdatedState(hasConversation && state.canRecord)
    val held = state.phase == VoicePhase.RECORDING || state.phase == VoicePhase.LIMIT
    val colors = MaterialTheme.colorScheme

    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
        if (state.detail.isNotEmpty()) {
            Text(state.detail, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(bottom = 6.dp))
        }
        if (state.phase == VoicePhase.RETRY) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TextButton(onClick = model::retryVoice) { Text("重试语音") }
                TextButton(onClick = model::discardVoice) { Text("放弃重试") }
            }
        }
        if (state.phase == VoicePhase.WAKE_RECORDING) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TextButton(onClick = model::releaseRecording) { Text("结束并发送") }
                TextButton(onClick = { model.cancelRecording() }) { Text("取消本轮") }
            }
        }
        Surface(
            Modifier.fillMaxWidth().testTag("holdToTalk")
                .semantics {
                    role = Role.Button
                    if (!available && !held) disabled()
                }
                .pointerInput(model) {
                    val cancelDistance = 56.dp.toPx()
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false)
                        if (!available) return@awaitEachGesture
                        if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                            down.consume()
                            permission.launch(Manifest.permission.RECORD_AUDIO)
                            return@awaitEachGesture
                        }
                        if (!model.startRecording()) return@awaitEachGesture
                        down.consume()
                        try {
                            while (true) {
                                val event = awaitPointerEvent()
                                val finger = event.changes.firstOrNull { it.id == down.id }
                                if (finger == null || finger.isConsumed || event.changes.any { it.id != down.id && it.pressed }) {
                                    break
                                }
                                finger.consume()
                                if (down.position.y - finger.position.y >= cancelDistance) break
                                if (!finger.pressed) {
                                    model.releaseRecording()
                                    break
                                }
                            }
                        } finally {
                            model.cancelRecording()
                        }
                    }
                },
            color = when {
                held -> colors.primary
                available -> colors.primaryContainer
                else -> colors.surfaceContainer
            },
            contentColor = when {
                held -> colors.onPrimary
                available -> colors.onPrimaryContainer
                else -> colors.onSurfaceVariant
            },
            shape = MaterialTheme.shapes.medium,
        ) {
            Box(Modifier.fillMaxWidth().heightIn(min = 48.dp), contentAlignment = Alignment.Center) {
                Text(if (held) "松开发送" else "按住说话", style = MaterialTheme.typography.labelLarge)
            }
        }
    }
}
