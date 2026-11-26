package local.priestess.app

import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.graphics.Rect
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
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

class WakeLifecycleTest {
    @get:Rule
    val compose = createEmptyComposeRule()
    private val instrument get() = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrument.targetContext
    private val notificationManager get() = context.getSystemService(NotificationManager::class.java)
    private val openApp get() = "am start -W -n ${context.packageName}/.MainActivity"

    @Test
    fun exerciseWakeMatrix() {
        val args = InstrumentationRegistry.getArguments()
        val mode = args.getString("wakeMatrix")
        val server = args.getString("wakeServer")
        assumeTrue("Requires a wake lifecycle acceptance server", mode != null && server != null)
        val store = SessionStore(context)
        val session = store.load() ?: PriestessApi(requireNotNull(server)).pair(
            requireNotNull(args.getString("wakeCode")), "M3 wake lifecycle",
        ).also(store::save)
        // Only reuse the pairing for this isolated acceptance service.
        assumeTrue("Will not alter another pairing", session.server == server && server!!.startsWith("http://127.0.0.1:"))
        val api = PriestessApi(session.server, session.credential)
        require(WakeControl.state.value.enabled == false)
        try {
            shell(openApp)
            waitFor("实时同步已连接")
            waitFor("开启本地唤醒")
            mark("initially-stopped mode=$mode")
            compose.onNodeWithText("开启本地唤醒").performClick()
            waitFor("正在本地监听「普瑞赛斯」")
            mark("manual-enable mode=$mode")
            when (mode) {
                "locked" -> checkLocked(api, args.getString("wakeLockSeconds")?.toLong() ?: 1800)
                "background" -> checkBackground(api)
                "manual-notification" -> checkBackground(api, confirmFromShade = true)
                "recovery" -> completeRound(api) { play("wake.wav") }
                "interruption" -> {
                    shell("input keyevent KEYCODE_HOME")
                    waitUntil { !WakeControl.visible }
                    mark("awaiting-host-termination")
                    waitUntil(timeout = 60_000) { !WakeControl.state.value.enabled }
                }
                else -> error("Unknown wake matrix scenario")
            }
        } finally {
            instrument.runOnMainSync { WakeService.stop(context) }
        }
    }

    private fun checkLocked(api: PriestessApi, seconds: Long) {
        val power = context.getSystemService(PowerManager::class.java)
        val keyguard = context.getSystemService(KeyguardManager::class.java)
        val before = userMessages(api)
        shell("input keyevent KEYCODE_HOME")
        shell("input keyevent KEYCODE_SLEEP")
        waitUntil(25_000) { !power.isInteractive && keyguard.isKeyguardLocked }
        val start = SystemClock.elapsedRealtime()
        val spontaneousHits = mutableSetOf<String>()
        mark("locked-start seconds=$seconds")
        while (SystemClock.elapsedRealtime() - start < seconds * 1000) {
            assertFalse("Screen became interactive during the lock interval", power.isInteractive)
            assertTrue("Keyguard released during the lock interval", keyguard.isKeyguardLocked)
            assertTrue("Foreground service stopped during the lock interval", WakeControl.state.value.enabled)
            WakeControl.state.value.hit?.token?.let(spontaneousHits::add)
            SystemClock.sleep(500)
        }
        waitUntil { WakeControl.state.value.capturing }
        play("wake.wav")
        waitUntil { notificationManager.activeNotifications.any { it.id == 21 } }
        assertTrue(keyguard.isKeyguardLocked)
        assertFalse(power.isInteractive)
        assertFalse(WakeControl.state.value.voiceBusy)
        assertEquals(before, userMessages(api))
        mark("locked-wake seconds=${(SystemClock.elapsedRealtime() - start) / 1000} spontaneous=${spontaneousHits.size}")
        shell("input keyevent KEYCODE_WAKEUP")
        waitUntil { power.isInteractive && keyguard.isKeyguardLocked }
        SystemClock.sleep(600)
        mark("keyguard-visible-hit=${wakeTitleBounds() != null}")
        waitUntil(20_000) { WakeControl.state.value.hit == null && WakeControl.state.value.capturing }
        assertEquals(before, userMessages(api))
        mark("untapped-expired-listening-restored")
    }

    private fun checkBackground(api: PriestessApi, confirmFromShade: Boolean = false) {
        val before = userMessages(api)
        shell("input keyevent KEYCODE_HOME")
        waitUntil { !WakeControl.visible }
        play("wake.wav")
        waitUntil { notificationManager.activeNotifications.any { it.id == 21 } }
        assertFalse(WakeControl.state.value.voiceBusy)
        assertEquals(before, userMessages(api))
        if (confirmFromShade) {
            mark("waiting-for-manual-notification-tap")
            completeRound(api) {
                waitUntil(75_000) {
                    if (!WakeControl.state.value.voiceBusy && WakeControl.state.value.hit == null &&
                        !WakeControl.visible) play("wake.wav")
                    WakeControl.state.value.voiceBusy
                }
            }
            mark("manual-notification-tap-confirmed")
            return
        }
        val entry = requireNotNull(notificationManager.activeNotifications.first { it.id == 21 }.notification.contentIntent)
        val metrics = context.resources.displayMetrics
        val x = metrics.widthPixels / 5
        shell("input swipe $x 2 $x ${metrics.heightPixels / 2} 370")
        val end = SystemClock.elapsedRealtime() + 2600
        var bounds = wakeTitleBounds()
        while (bounds == null && SystemClock.elapsedRealtime() < end) {
            SystemClock.sleep(120)
            bounds = wakeTitleBounds()
        }
        if (bounds != null) {
            mark("system-notification-tap")
            completeRound(api) { shell("input tap ${bounds.centerX()} ${bounds.centerY()}") }
        } else {
            mark("system-notification-row-unavailable")
            shell("cmd statusbar collapse")
            shell(openApp)
            waitFor("已听到唤醒词，等待通知确认")
            assertFalse(WakeControl.state.value.voiceBusy)
            completeRound(api) { entry.send() }
        }
    }

    private fun completeRound(api: PriestessApi, trigger: () -> Unit) {
        val before = userMessages(api)
        trigger()
        waitFor("已唤醒，正在录音，最多 6 秒")
        play("command.wav")
        compose.onNodeWithText("结束并发送").performClick()
        waitFor("正在播报")
        assertFalse(WakeControl.state.value.capturing)
        waitFor("正在本地监听「普瑞赛斯」")
        assertEquals(before + 1, userMessages(api))
        mark("round-complete")
    }

    private fun wakeTitleBounds(): Rect? {
        val root = instrument.uiAutomation.rootInActiveWindow ?: return null
        val title = root.findAccessibilityNodeInfosByText("普瑞赛斯")
            .firstOrNull { it.isVisibleToUser && it.text?.contains("听到了") == true } ?: return null
        return Rect().also(title::getBoundsInScreen).takeUnless(Rect::isEmpty)
    }

    private fun userMessages(api: PriestessApi) = api.snapshot(null).messages.count { it.role == "user" }

    private fun play(name: String) {
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            File(context.filesDir, "wake-lifecycle/$name").inputStream().use { player.setDataSource(it.fd) }
            player.prepare()
            player.start()
            SystemClock.sleep(player.duration.toLong() + 100)
        } finally {
            player.release()
        }
    }

    private fun shell(command: String) {
        ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
            .bufferedReader().use { it.readText() }
    }

    private fun waitUntil(timeout: Long = 8_000, condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + timeout
        while (!condition()) {
            check(SystemClock.elapsedRealtime() < deadline) { "Timed out waiting for wake lifecycle transition" }
            SystemClock.sleep(100)
        }
    }

    private fun waitFor(text: String) = compose.waitUntil(timeoutMillis = 20_000) {
        compose.onAllNodes(hasText(text)).fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
    }

    private fun mark(message: String) = Log.i("PriestessWakeMatrix", message)
}
