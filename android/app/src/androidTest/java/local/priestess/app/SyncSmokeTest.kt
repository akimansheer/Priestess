package local.priestess.app

import android.content.Context
import android.util.Log
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class SyncSmokeTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun recoversStreamAndKeepsActionsScoped() {
        val run = InstrumentationRegistry.getArguments().getString("run")
        assumeTrue("Run with the isolated M3-04.2 fixture", run != null)
        val prefs = InstrumentationRegistry.getInstrumentation().targetContext
            .getSharedPreferences("device_session", Context.MODE_PRIVATE)
        fun mark(step: String) = Log.i("PriestessSyncTest", "$run $step")

        waitForText("实时同步已连接")
        waitForText("角色隐藏", substring = true)
        mark("ready")

        waitForText("角色登场", substring = true)
        mark("shown")
        waitForText("$run other-device")
        assertVisible()
        mark("scoped")

        waitForText("正在重新连接")
        mark("offline")
        waitForText("$run after-network")
        waitForText("实时同步已连接")
        assertVisible()
        mark("network-recovered")

        waitForText("正在重新连接")
        mark("restarting")
        waitForText("$run after-restart")
        waitForText("实时同步已连接")
        assertVisible()
        mark("server-recovered")

        waitForText("正在重新连接")
        mark("before-reset")
        waitForText("$run after-reset")
        waitForText("实时同步已连接")
        assertVisible()
        mark("cursor-recovered")

        waitForText("角色隐藏", substring = true)
        mark("hidden")
        waitForText("配对设备")
        waitForText("设备已撤销或凭据失效", substring = true)
        assertFalse(prefs.contains("credential"))
        assertFalse(prefs.contains("event_cursor"))
        mark("revoked")
    }

    private fun assertVisible() {
        assertFalse(hasVisibleText("角色隐藏", substring = true))
        waitForText("角色登场", substring = true)
    }

    private fun waitForText(text: String, substring: Boolean = false) {
        compose.waitUntil(timeoutMillis = 35_000) { hasVisibleText(text, substring) }
    }

    private fun hasVisibleText(text: String, substring: Boolean) =
        compose.onAllNodes(hasText(text, substring = substring)).fetchSemanticsNodes().isNotEmpty()
}
