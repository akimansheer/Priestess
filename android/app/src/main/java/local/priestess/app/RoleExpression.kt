package local.priestess.app

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import local.priestess.app.ui.theme.PriestessRoleColors
import local.priestess.app.ui.chat.RoleArtwork

internal enum class Mood(val wireValue: String, val label: String) {
    CALM("calm", "平静"), HAPPY("happy", "愉快"), QUIET("quiet", "安静"), TIRED("tired", "疲倦"),
}

internal enum class InteractionExpression(val label: String) {
    RECORDING("录音"), WAITING("等待"), SPEAKING("播报"),
}

internal data class RoleAppearance(val mood: Mood, val interaction: InteractionExpression?)

internal fun interactionExpression(voice: VoicePhase, playback: PlaybackPhase): InteractionExpression? = when {
    voice == VoicePhase.RECORDING || voice == VoicePhase.WAKE_RECORDING || voice == VoicePhase.LIMIT ->
        InteractionExpression.RECORDING
    playback == PlaybackPhase.PLAYING -> InteractionExpression.SPEAKING
    playback == PlaybackPhase.LOADING || voice == VoicePhase.UPLOADING || voice == VoicePhase.TRANSCRIBING ||
        voice == VoicePhase.WAITING_REPLY || voice == VoicePhase.WAITING_AUDIO -> InteractionExpression.WAITING
    else -> null
}

internal data class RoleState(
    val mood: Mood,
    val resting: Boolean,
    val revision: Long,
    val observedAt: Long,
    val moodUntil: Long?,
) {
    fun newerThan(previous: RoleState) = revision > previous.revision ||
        (revision == previous.revision && observedAt > previous.observedAt)

    companion object {
        fun fromJson(row: JSONObject) = RoleState(
            Mood.entries.firstOrNull { it.wireValue == row.optString("mood") } ?: Mood.CALM,
            row.getBoolean("resting"), row.getLong("revision"), row.getLong("observed_at"),
            row.optLong("mood_until").takeIf { it > 0 },
        )
    }
}

@Composable
internal fun RoleExpression(appearance: State<RoleAppearance>) {
    val key = remember(appearance) {
        derivedStateOf {
            val (mood, interaction) = appearance.value
            "${mood.wireValue}.${interaction?.name?.lowercase() ?: "idle"}"
        }
    }
    RoleArtwork(key, Modifier.semantics {
        val (mood, interaction) = appearance.value
        contentDescription = "${interaction?.label ?: mood.label}表情"
    }) { modifier ->
        val (mood, interaction) = appearance.value
        LegacyRoleExpression(mood, interaction, modifier)
    }
}

@Composable
private fun LegacyRoleExpression(mood: Mood, interaction: InteractionExpression?, modifier: Modifier) {
    val ink = PriestessRoleColors.ink
    val midtone = PriestessRoleColors.midtone
    val highlight = PriestessRoleColors.highlight
    Canvas(modifier.size(width = 72.dp, height = 80.dp)) {
        val width = size.width
        val height = size.height
        val stroke = width * .026f
        fun point(x: Float, y: Float) = Offset(width * x, height * y)
        drawOval(midtone, point(.12f, .57f), Size(width * .76f, height * .40f))
        drawOval(highlight, point(.25f, .08f), Size(width * .5f, height * .56f))
        if (interaction != null) {
            for (eye in listOf(.41f, .59f)) {
                val radius = width * if (interaction == InteractionExpression.RECORDING) .045f else .033f
                drawCircle(ink, radius, point(eye, .32f))
            }
            when (interaction) {
                InteractionExpression.RECORDING ->
                    drawLine(ink, point(.46f, .435f), point(.54f, .435f), stroke, StrokeCap.Round)
                InteractionExpression.WAITING ->
                    for (dot in listOf(.45f, .5f, .55f)) drawCircle(ink, stroke * .5f, point(dot, .45f))
                InteractionExpression.SPEAKING -> drawOval(ink, point(.444f, .397f),
                    Size(width * .112f, height * .095f), style = Stroke(stroke))
            }
            return@Canvas
        }
        for (eye in listOf(.41f, .59f)) {
            when (mood) {
                Mood.CALM -> drawCircle(ink, width * .033f, point(eye, .32f))
                Mood.HAPPY -> drawArc(ink, 180f, 180f, false, point(eye - .049f, .30f),
                    Size(width * .098f, height * .055f), style = Stroke(stroke, cap = StrokeCap.Round))
                Mood.QUIET -> drawLine(ink, point(eye - .044f, .34f), point(eye + .044f, .34f),
                    stroke, StrokeCap.Round)
                Mood.TIRED -> {
                    val tilt = if (eye < .5f) .016f else -.016f
                    drawLine(ink, point(eye - .044f, .34f - tilt), point(eye + .044f, .34f + tilt),
                        stroke, StrokeCap.Round)
                }
            }
        }
        when (mood) {
            Mood.HAPPY -> drawArc(ink, 0f, 180f, false, point(.43f, .38f), Size(width * .14f, height * .082f),
                style = Stroke(stroke, cap = StrokeCap.Round))
            Mood.TIRED -> drawOval(ink, point(.47f, .42f), Size(width * .06f, height * .057f),
                style = Stroke(stroke))
            Mood.CALM -> drawLine(ink, point(.45f, .45f), point(.55f, .45f), stroke, StrokeCap.Round)
            Mood.QUIET -> drawLine(ink, point(.475f, .45f), point(.525f, .45f), stroke, StrokeCap.Round)
        }
    }
}
