package local.priestess.app

import android.content.Context
import android.app.NotificationManager
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.io.File

class WakeRoundTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun localWakeUsesOneRoundAndWaitsForNotificationInBackground() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val arguments = InstrumentationRegistry.getArguments()
        val address = arguments.getString("wakeServer")
        val code = arguments.getString("wakeCode")
        assumeTrue("Requires the isolated wake test server", address != null && code != null)
        val context = instrument.targetContext
        val store = SessionStore(context)
        val prefs = context.getSharedPreferences("device_session", Context.MODE_PRIVATE)
        assumeTrue("Requires an unpaired test installation", prefs.all.isEmpty())
        val session = PriestessApi(requireNotNull(address)).pair(requireNotNull(code), "M3 wake test")
        val api = PriestessApi(session.server, session.credential)
        val fixture = File(context.filesDir, "wake-round-test/wake.wav")
        val notifications = context.getSystemService(NotificationManager::class.java)
        assertTrue(notifications.areNotificationsEnabled())
        val open = "am start -W -n ${context.packageName}/.MainActivity"
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        fun countTurns() = api.snapshot(null).messages.count { it.role == "user" }
        try {
            store.save(session)
            shell(open)
            waitFor("实时同步已连接")
            compose.onNodeWithText("开启本地唤醒").performClick()
            waitFor("正在本地监听「普瑞赛斯」")

            play(fixture)
            waitFor("已唤醒，正在录音，最多 6 秒")
            compose.onNodeWithText("取消本轮").performClick()
            waitFor("正在本地监听「普瑞赛斯」")
            assertEquals(0, countTurns())

            play(fixture)
            waitFor("已唤醒，正在录音，最多 6 秒")
            waitFor("没有听到指令，已结束本轮。")
            waitFor("正在本地监听「普瑞赛斯」")
            assertEquals(0, countTurns())

            play(fixture)
            waitFor("已唤醒，正在录音，最多 6 秒")
            play(fixture)
            play(fixture)
            compose.onNodeWithText("结束并发送").performClick()
            waitFor("正在播报")
            assertFalse(WakeControl.state.value.capturing)
            assertTrue(WakeControl.state.value.playbackBusy)
            waitFor("正在本地监听「普瑞赛斯」")
            assertEquals(1, countTurns())
            assertFalse(visible("已唤醒，正在录音，最多 6 秒"))

            play(fixture)
            waitFor("已唤醒，正在录音，最多 6 秒")
            play(fixture)
            compose.onNodeWithText("结束并发送").performClick()
            waitFor("语音转写超时，请重录。")
            waitFor("正在本地监听「普瑞赛斯」")
            assertEquals(1, countTurns())

            shell("input keyevent KEYCODE_HOME")
            await { !WakeControl.visible }
            play(fixture)
            await { notifications.activeNotifications.any { it.id == 21 } }
            assertFalse(WakeControl.state.value.voiceBusy)
            assertTrue(WakeControl.state.value.hit?.needsTap == true)
            assertEquals(1, countTurns())
            val entry = requireNotNull(notifications.activeNotifications.first { it.id == 21 }.notification.contentIntent)
            // Exercise the posted entry independently of the system notification shade.
            shell(open)
            waitFor("已听到唤醒词，等待通知确认")
            assertFalse(WakeControl.state.value.voiceBusy)
            entry.send()
            waitFor("已唤醒，正在录音，最多 6 秒")
            compose.onNodeWithText("停止唤醒").performClick()
            waitFor("开启本地唤醒")
            assertFalse(WakeControl.state.value.enabled)
            assertEquals(1, countTurns())
        } finally {
            instrument.runOnMainSync { WakeService.stop(context) }
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun play(file: File) {
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            file.inputStream().use { player.setDataSource(it.fd) }
            player.prepare()
            player.start()
            SystemClock.sleep(player.duration.toLong() + 100)
        } finally {
            player.release()
        }
    }

    private fun await(condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + 8_000
        while (SystemClock.elapsedRealtime() < deadline) {
            if (condition()) return
            SystemClock.sleep(80)
        }
        error("Timed out waiting for wake state or notification")
    }

    private fun waitFor(text: String) = compose.waitUntil(timeoutMillis = 20_000) { visible(text) }

    private fun visible(text: String) = compose.onAllNodes(hasText(text))
        .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
}
