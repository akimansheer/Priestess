package local.priestess.app

import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.io.File

class VoiceAcceptanceTest {
    @get:Rule val compose = createEmptyComposeRule()
    private val instrument get() = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrument.targetContext
    private val open get() = "am start -W -n ${context.packageName}/.MainActivity"
    private val hold get() = compose.onNodeWithTag("holdToTalk")
    private lateinit var session: Session
    private lateinit var api: PriestessApi
    private val client = OkHttpClient()

    @Test
    fun measuresVoiceRoundsAndRecoversFromFaults() {
        val args = InstrumentationRegistry.getArguments()
        val server = args.getString("voiceAcceptanceServer")
        val code = args.getString("voiceAcceptanceCode")
        assumeTrue("Requires the isolated voice acceptance server", server != null && code != null)
        assumeTrue("Requires an unpaired test installation",
            context.getSharedPreferences("device_session", Context.MODE_PRIVATE).all.isEmpty())
        session = PriestessApi(requireNotNull(server)).pair(requireNotNull(code), "M3-08.2 Android")
        api = PriestessApi(session.server, session.credential)
        val store = SessionStore(context)
        val rounds = args.getString("voiceAcceptanceRounds")?.toInt() ?: 20
        try {
            store.save(session)
            shell(open)
            waitFor("实时同步已连接")
            mark("suite-start", "none")
            if (args.getString("voiceAcceptanceLockOnly") == "true") {
                checkLock(context.getSystemService(NotificationManager::class.java))
                return
            }
            val groups = args.getString("voiceAcceptanceGroup")?.let { listOf(it) } ?: listOf("short", "long")
            for (group in groups) {
                configure(group)
                repeat(rounds) { index ->
                    val sample = when {
                        index == 0 && group == "long" -> "long-01"
                        index % 2 == 0 -> "short-01"
                        else -> "short-02"
                    }
                    mark("$group-${index + 1}", sample)
                    record(sample)
                    firstPlayback(stop = index != 0 || group == "long")
                }
            }
            if (args.getString("voiceAcceptanceBaselineOnly") != "true") checkScenarios()
        } finally {
            instrument.runOnMainSync { WakeService.stop(context) }
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun checkScenarios() {
        configure("short")
        compose.onNodeWithText("开启本地唤醒").performClick()
        await { WakeControl.state.value.capturing }
        mark("wake-foreground", "short-01")
        wake()
        play("short-01")
        compose.waitUntil(22_000) {
            visible("正在播报") || visible("没有听到指令，已结束本轮。")
        }
        check(!visible("没有听到指令，已结束本轮。")) { "Automatic wake recording did not capture the command" }
        firstPlayback()
        await { WakeControl.state.value.capturing }

        val before = userMessages()
        shell("input keyevent KEYCODE_HOME")
        await { !WakeControl.visible }
        mark("wake-background", "short-01")
        play("wake")
        val notifications = context.getSystemService(NotificationManager::class.java)
        await { notifications.activeNotifications.any { it.id == 21 } }
        assertFalse(WakeControl.state.value.voiceBusy)
        assertEquals(before, userMessages())
        val entry = notifications.activeNotifications.first { it.id == 21 }.notification.contentIntent
        shell(open)
        waitFor("已听到唤醒词，等待通知确认")
        entry.send()
        waitFor("已唤醒，正在录音，最多 6 秒")
        // Allow the wake recorder to release the microphone and the command recorder to settle.
        SystemClock.sleep(650)
        play("short-01")
        compose.onNodeWithText("结束并发送").performClick()
        firstPlayback()
        await { WakeControl.state.value.capturing }
        compose.onNodeWithText("停止唤醒").performClick()

        mark("gesture-cancel", "short-01")
        val beforeCancel = userMessages()
        hold.performTouchInput { down(center) }
        waitFor("松开发送")
        SystemClock.sleep(350)
        hold.performTouchInput { moveTo(Offset(center.x, -3 * center.y)); up() }
        waitFor("已取消录音")
        assertEquals(beforeCancel, userMessages())
        await { !WakeControl.state.value.voiceBusy }

        configure("weak")
        mark("weak-network", "short-01")
        record("short-01")
        firstPlayback()
        configure("upload-error")
        mark("upload-retry", "short-02")
        record("short-02")
        waitFor("重试语音")
        await { !WakeControl.state.value.voiceBusy }
        compose.onNodeWithText("重试语音").performClick()
        firstPlayback()

        configure("synthesis-error")
        mark("synthesis-timeout", "short-01")
        val beforeTimeout = userMessages()
        record("short-01")
        await { !WakeControl.state.value.voiceBusy }
        assertEquals(beforeTimeout + 1, userMessages())
        assertFalse(visible("正在播报"))

        configure("short")
        mark("synthesis-recovery", "short-02")
        record("short-02")
        firstPlayback()

        if (InstrumentationRegistry.getArguments().getString("voiceAcceptanceSkipLock") != "true") {
            checkLock(notifications)
        }
    }

    private fun checkLock(notifications: NotificationManager) {
        val power = context.getSystemService(PowerManager::class.java)
        val keyguard = context.getSystemService(KeyguardManager::class.java)
        val before = userMessages()
        compose.onNodeWithText("开启本地唤醒").performClick()
        await { WakeControl.state.value.capturing }
        mark("wake-lock", "none")
        shell("input keyevent KEYCODE_HOME")
        shell("input keyevent KEYCODE_SLEEP")
        try {
            await(25_000) { !power.isInteractive && keyguard.isKeyguardLocked }
            repeat(5) { index ->
                SystemClock.sleep(3000)
                assertLockedAndIdle(power, keyguard)
                await { WakeControl.state.value.capturing }
                mark("wake-lock-trial-${index + 1}", "wake")
                play("wake")
                await { notifications.activeNotifications.any { it.id == 21 } }
                assertLockedAndIdle(power, keyguard)
                mark("wake-lock-notified-${index + 1}", "none")
                await(23_000) {
                    WakeControl.state.value.hit == null && WakeControl.state.value.capturing &&
                        notifications.activeNotifications.none { it.id == 21 }
                }
                assertLockedAndIdle(power, keyguard)
                mark("wake-lock-expired-${index + 1}", "none")
            }
        } finally {
            shell("input keyevent KEYCODE_WAKEUP")
        }
        assertEquals(before, userMessages())
    }

    private fun assertLockedAndIdle(power: PowerManager, keyguard: KeyguardManager) {
        check(keyguard.isKeyguardLocked) { "Keyguard was not active" }
        assertFalse(power.isInteractive)
        assertFalse(WakeControl.state.value.voiceBusy)
    }

    private fun wake() {
        play("wake")
        waitFor("已唤醒，正在录音，最多 6 秒")
    }

    private fun record(sample: String) {
        hold.performTouchInput { down(center) }
        waitFor("松开发送")
        SystemClock.sleep(320)
        play(sample)
        hold.performTouchInput { up() }
    }

    private fun firstPlayback(stop: Boolean = true) {
        waitFor("正在播报")
        if (stop) compose.onNodeWithText("停止播报").performClick()
        waitFor("重播语音")
        await { !WakeControl.state.value.voiceBusy && !WakeControl.state.value.playbackBusy }
    }

    private fun play(sample: String) {
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            File(context.filesDir, "voice-acceptance/$sample.wav").inputStream().use { player.setDataSource(it.fd) }
            player.prepare()
            player.start()
            SystemClock.sleep(player.duration.toLong() + 100)
        } finally {
            player.release()
        }
    }

    private fun configure(mode: String) {
        val request = Request.Builder().url("${session.server}/__voice_acceptance/$mode")
            .header("Cookie", "priestess_device=${session.credential}").build()
        client.newCall(request).execute().use { check(it.isSuccessful) }
    }

    private fun userMessages() = api.snapshot(null).messages.count { it.role == "user" }

    private fun mark(name: String, sample: String) =
        Log.i("PriestessVoiceCases", "case=$name sample=$sample at_ms=${SystemClock.elapsedRealtime()}")

    private fun shell(command: String) {
        ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
            .bufferedReader().use { it.readText() }
    }

    private fun await(timeout: Long = 12_000, condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + timeout
        while (!condition()) {
            check(SystemClock.elapsedRealtime() < deadline) { "Timed out waiting for voice acceptance state" }
            SystemClock.sleep(50)
        }
    }

    private fun waitFor(text: String) = compose.waitUntil(22_000) { visible(text) }

    private fun visible(text: String) = compose.onAllNodes(hasText(text))
        .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
}
