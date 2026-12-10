package local.priestess.app.ui.chat

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import local.priestess.app.InteractionExpression
import local.priestess.app.PlaybackPhase
import local.priestess.app.PlaybackState
import local.priestess.app.VoiceState
import local.priestess.app.interactionExpression

@Composable
internal fun VoiceHud(voice: VoiceState, playback: PlaybackState, replay: () -> Unit, stop: () -> Unit) {
    val interaction = interactionExpression(voice.phase, playback.phase)
    val playbackDetail = playback.notice ?: when (playback.phase) {
        PlaybackPhase.LOADING -> "正在加载语音"
        PlaybackPhase.PLAYING -> "正在播报"
        PlaybackPhase.READY -> null
    }
    val details = listOfNotNull(voice.detail.takeIf { it.isNotBlank() }, playbackDetail).distinct()
    if (interaction == null && details.isEmpty() && playback.clip == null) return

    val colors = MaterialTheme.colorScheme
    val (background, foreground) = when (interaction) {
        InteractionExpression.RECORDING -> colors.errorContainer to colors.onErrorContainer
        InteractionExpression.WAITING -> colors.secondaryContainer to colors.onSecondaryContainer
        InteractionExpression.SPEAKING -> colors.primaryContainer to colors.onPrimaryContainer
        null -> colors.surfaceContainer to colors.onSurface
    }
    Surface(
        modifier = Modifier.fillMaxWidth().testTag("voiceHud"),
        color = background,
        contentColor = foreground,
        shape = MaterialTheme.shapes.medium,
    ) {
        Row(
            Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Column(Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite }) {
                if (interaction != null || playback.clip != null) {
                    Text(interaction?.label ?: "语音回复", style = MaterialTheme.typography.labelLarge)
                }
                details.forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
            }
            if (playback.clip != null) {
                val ready = playback.phase == PlaybackPhase.READY
                TextButton(
                    onClick = if (ready) replay else stop,
                    enabled = !ready || voice.canRecord,
                    colors = ButtonDefaults.textButtonColors(contentColor = foreground),
                ) { Text(if (ready) "重播语音" else "停止播报") }
            }
        }
    }
}
