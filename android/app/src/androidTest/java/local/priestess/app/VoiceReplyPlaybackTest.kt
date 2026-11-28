package local.priestess.app

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.ParcelFileDescriptor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID

class VoiceReplyPlaybackTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun automaticReplayStopAndFocusLoss() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val arguments = InstrumentationRegistry.getArguments()
        val server = arguments.getString("playbackServer")
        val code = arguments.getString("playbackCode")
        val admin = arguments.getString("playbackAdmin")
        assumeTrue("Requires an isolated test server returning a long fixed WAV",
            server != null && code != null && admin != null)
        val context = instrument.targetContext
        val prefs = context.getSharedPreferences("device_session", Context.MODE_PRIVATE)
        assumeTrue("Use an unpaired installation so the test has its own device session", prefs.all.isEmpty())
        val store = SessionStore(context)
        val session = PriestessApi(requireNotNull(server)).pair(requireNotNull(code), "M3 voice playback")
        val api = PriestessApi(session.server, session.credential)
        val manager = context.getSystemService(AudioManager::class.java)
        val competingFocus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build())
            .setOnAudioFocusChangeListener {}.build()
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        val openApp = "am start -W -n local.priestess.app/.MainActivity"
        try {
            store.save(session)
            shell(openApp)
            waitFor("实时同步已连接")
            val conversationId = api.snapshot(null).conversationId
            val beforeVoice = requireNotNull(store.loadCursor())
            api.uploadVoice(conversationId, UUID.randomUUID().toString(), inputWav())
            waitFor("正在播报")
            compose.onNodeWithText("停止播报").performClick()
            waitFor("重播语音")
            assertFalse(visible("正在播报"))

            val saved = requireNotNull(store.loadClip())

            // Leaving the foreground stops playback without resuming it on reconnection.
            compose.onNodeWithText("重播语音").performClick()
            waitFor("正在播报")
            shell("input keyevent KEYCODE_HOME")
            compose.waitUntil(timeoutMillis = 8_000) { !WakeControl.visible }
            shell(openApp)
            compose.waitUntil(timeoutMillis = 8_000) { WakeControl.visible }
            waitFor("实时同步已连接")
            waitFor("重播语音")
            assertFalse(visible("正在播报"))
            assertEquals(saved.synthesisId, store.loadClip()?.synthesisId)

            // Force replay of the same voice.ready after rebuilding the view model.
            val afterVoice = requireNotNull(store.loadCursor())
            instrument.runOnMainSync {
                ActivityLifecycleMonitorRegistry.getInstance().getActivitiesInStage(Stage.RESUMED)
                    .filterIsInstance<MainActivity>().single().finish()
            }
            compose.waitUntil(timeoutMillis = 8_000) { !visible("实时同步已连接") }
            store.saveCursor(beforeVoice)
            shell(openApp)
            waitFor("实时同步已连接")
            compose.waitUntil(timeoutMillis = 8_000) { (store.loadCursor() ?: -1) >= afterVoice }
            waitFor("重播语音")
            assertFalse(visible("正在播报"))

            compose.onNodeWithText("重播语音").performClick()
            waitFor("正在播报")
            instrument.runOnMainSync {
                assertEquals(AudioManager.AUDIOFOCUS_REQUEST_GRANTED, manager.requestAudioFocus(competingFocus))
            }
            waitFor("播放已被其他音频打断，可手动重播。")
            waitFor("重播语音")
            assertFalse(visible("正在播报"))
            instrument.runOnMainSync { manager.abandonAudioFocusRequest(competingFocus) }

            compose.onNodeWithText("重播语音").performClick()
            waitFor("正在播报")
            waitFor("重播语音")
            assertFalse(visible("正在播报"))

            compose.onNodeWithText("重播语音").performClick()
            waitFor("正在播报")
            revokeDevice(session, requireNotNull(admin))
            waitFor("配对设备")
            assertFalse(prefs.contains("credential"))
            assertFalse(visible("正在播报"))
        } finally {
            instrument.runOnMainSync { manager.abandonAudioFocusRequest(competingFocus) }
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun revokeDevice(session: Session, admin: String) {
        val client = OkHttpClient()
        val me = Request.Builder().url("${session.server}/api/devices/me")
            .header("Cookie", "priestess_device=${session.credential}").build()
        val device = client.newCall(me).execute().use {
            assertEquals(200, it.code)
            JSONObject(requireNotNull(it.body).string()).getLong("id")
        }
        val revoke = Request.Builder().url("${session.server}/api/devices/$device").delete()
            .header("Cookie", "priestess_device=$admin").build()
        client.newCall(revoke).execute().use { assertEquals(204, it.code) }
    }

    private fun waitFor(text: String) = compose.waitUntil(timeoutMillis = 15_000) { visible(text) }

    private fun visible(text: String) = compose.onAllNodes(hasText(text))
        .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()

    private fun inputWav(): ByteArray {
        val frames = 320
        return ByteBuffer.allocate(44 + frames * 2).order(ByteOrder.LITTLE_ENDIAN).apply {
            put("RIFF".toByteArray()).putInt(capacity() - 8).put("WAVEfmt ".toByteArray()).putInt(16)
            putShort(1).putShort(1).putInt(16000).putInt(32000).putShort(2).putShort(16)
            put("data".toByteArray()).putInt(frames * 2)
            repeat(frames) { putShort(300) }
        }.array()
    }
}
