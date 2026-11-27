package local.priestess.app

import android.content.Context
import android.os.ParcelFileDescriptor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class ProactiveDeliveryTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun receivesTargetedTextOnceWithoutPlayback() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val address = args.getString("proactiveServer")
        val code = args.getString("proactiveCode")
        assumeTrue("Requires the isolated proactive fixture", address != null && code != null)
        val server = requireNotNull(address)
        val context = instrument.targetContext
        assumeTrue("Requires an unpaired test installation",
            context.getSharedPreferences("device_session", Context.MODE_PRIVATE).all.isEmpty())
        val session = PriestessApi(server).pair(requireNotNull(code), "Android proactive fixture")
        val store = SessionStore(context)
        val client = OkHttpClient()
        val marker = "Priestess-M3073-K4Q2"

        fun fixture(path: String): JSONObject {
            val request = Request.Builder().url(server + path)
                .header("Cookie", "priestess_device=${session.credential}").build()
            return client.newCall(request).execute().use { response ->
                check(response.isSuccessful) { "Fixture returned HTTP ${response.code} for $path" }
                JSONObject(requireNotNull(response.body).string())
            }
        }

        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }

        fun launch() {
            shell("am start -W -n ${context.packageName}/.MainActivity")
            compose.waitUntil(12_000) { count("实时同步已连接") == 1 }
        }

        fun checkTextOnly() {
            assertEquals(1, count(marker))
            assertEquals(1, count("主动搭话"))
            assertEquals(0, count("停止播报"))
            assertEquals(0, count("重播语音"))
            assertNull(store.loadClip())
        }

        try {
            val device = fixture("/api/devices/me").getLong("id")
            store.save(session)
            launch()
            fixture("/__proactive_test/select/$device")
            val before = requireNotNull(store.loadCursor())
            assertFalse(fixture("/__proactive_test/run/quiet").getBoolean("processed"))
            assertEquals(0, count(marker))
            shell("input keyevent KEYCODE_HOME")
            compose.waitUntil(12_000) { !fixture("/__proactive_test/presence/$device").getBoolean("online") }
            assertFalse(fixture("/__proactive_test/run/day").getBoolean("processed"))
            launch()
            assertEquals(0, count(marker))
            assertTrue(fixture("/__proactive_test/run/day").getBoolean("processed"))
            compose.waitUntil(12_000) { count(marker) == 1 && (store.loadCursor() ?: 0) > before }
            val published = requireNotNull(store.loadCursor())
            checkTextOnly()
            assertFalse(fixture("/__proactive_test/run/day").getBoolean("processed"))

            instrument.runOnMainSync {
                ActivityLifecycleMonitorRegistry.getInstance().getActivitiesInStage(Stage.RESUMED)
                    .filterIsInstance<MainActivity>().single().finish()
            }
            compose.waitUntil(12_000) { !fixture("/__proactive_test/presence/$device").getBoolean("online") }
            store.saveCursor(before)
            launch()
            compose.waitUntil(12_000) { store.loadCursor() == published }
            checkTextOnly()
        } finally {
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun count(text: String): Int =
        compose.onAllNodes(hasText(text)).fetchSemanticsNodes(atLeastOneRootRequired = false).size
}
