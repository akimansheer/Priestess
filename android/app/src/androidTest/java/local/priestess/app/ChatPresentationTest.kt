package local.priestess.app

import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import local.priestess.app.ui.chat.MessageBubble
import local.priestess.app.ui.chat.VoiceHud
import local.priestess.app.ui.theme.PriestessTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class ChatPresentationTest {
    @get:Rule
    val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun voiceHudFollowsRecorderAndPlayerPhases() {
        val voice = mutableStateOf(VoiceState())
        val playback = mutableStateOf(PlaybackState())
        var replayed = 0
        var stopped = 0
        compose.runOnUiThread {
            compose.activity.setContent {
                PriestessTheme { VoiceHud(voice.value, playback.value, { replayed++ }, { stopped++ }) }
            }
        }
        compose.onNodeWithTag("voiceHud").assertDoesNotExist()
        for ((phase, label) in listOf(
            VoicePhase.RECORDING to "录音",
            VoicePhase.LIMIT to "录音",
            VoicePhase.WAKE_RECORDING to "录音",
            VoicePhase.UPLOADING to "等待",
            VoicePhase.TRANSCRIBING to "等待",
            VoicePhase.WAITING_REPLY to "等待",
            VoicePhase.WAITING_AUDIO to "等待",
        )) {
            compose.runOnIdle { voice.value = VoiceState(phase) }
            compose.onNodeWithText(label).assertIsDisplayed()
            compose.onNodeWithText(phase.label).assertIsDisplayed()
        }
        val clip = PlaybackClip(1, 1, Long.MAX_VALUE / 1000)
        compose.runOnIdle {
            voice.value = VoiceState()
            playback.value = PlaybackState(clip, PlaybackPhase.LOADING)
        }
        compose.onNodeWithText("等待").assertIsDisplayed()
        compose.onNodeWithText("正在加载语音").assertIsDisplayed()
        compose.runOnIdle { playback.value = PlaybackState(clip, PlaybackPhase.PLAYING) }
        compose.onNodeWithText("播报").assertIsDisplayed()
        compose.onNodeWithText("停止播报").performClick()
        compose.runOnIdle {
            assertEquals(1, stopped)
            playback.value = PlaybackState(clip, notice = "音频暂时不可用，可重播。")
        }
        compose.onNodeWithText("音频暂时不可用，可重播。").assertIsDisplayed()
        compose.onNodeWithText("重播语音").performClick()
        compose.runOnIdle { assertEquals(1, replayed) }
    }

    @Test
    fun chatBubblesAlignByAuthorAndMarkOnlyProactiveMessages() {
        compose.runOnUiThread {
            compose.activity.setContent {
                PriestessTheme {
                    Column(Modifier.fillMaxWidth()) {
                        MessageBubble(ChatMessage(1, "user", "验收发送", "completed", "chat"))
                        MessageBubble(ChatMessage(2, "assistant", "验收回复", "completed", "chat"))
                        MessageBubble(ChatMessage(3, "assistant", "验收主动搭话", "completed", "proactive"))
                    }
                }
            }
        }
        val own = compose.onNodeWithText("验收发送").fetchSemanticsNode().boundsInRoot
        val reply = compose.onNodeWithText("验收回复").fetchSemanticsNode().boundsInRoot
        assertTrue(own.left > reply.left)
        compose.onNodeWithText("主动搭话").assertIsDisplayed()
        compose.onNodeWithText("验收主动搭话").assertIsDisplayed()
    }
}
