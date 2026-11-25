package local.priestess.app

import android.content.Context
import android.util.Base64
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class PairingSmokeTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun pairAndSend() {
        val address = argument("server")
        val code = argument("code")
        waitForText("配对设备")
        compose.onNodeWithTag("server").performTextReplacement("$address/8000")
        compose.onNodeWithTag("pairingCode").performTextReplacement("invalid-code")
        compose.onNodeWithText("配对").performClick()
        waitForText("请输入完整的 HTTP 或 HTTPS", substring = true)

        compose.onNodeWithTag("server").performTextReplacement(address)
        compose.onNodeWithText("配对").performClick()
        waitForText("配对码无效", substring = true)
        compose.onNodeWithTag("pairingCode").performTextReplacement(code)
        compose.onNodeWithText("配对").performClick()
        waitForText("共享会话")
        waitForText("角色隐藏", substring = true)
        val preferences = sessionPreferences()
        val credential = requireNotNull(preferences.getString("credential", null))
        assertEquals(address, preferences.getString("server", null))
        assertEquals(12 + 43 + 16, Base64.decode(credential, Base64.NO_WRAP).size)
        compose.onNodeWithTag("draft").performTextReplacement(argument("phoneMessage"))
        compose.onNodeWithText("发送").performClick()
        waitForText("我收到你的消息了。")
    }

    @Test
    fun restoresPairAndReadsWebHistory() {
        val message = argument("webMessage")
        waitForText("共享会话")
        waitForText(message)
    }

    @Test
    fun revokedDeviceReturnsToPairing() {
        argument("revoked")
        waitForText("配对设备")
        waitForText("设备已撤销或凭据失效", substring = true)
        compose.waitUntil { !sessionPreferences().contains("credential") }
    }

    private fun argument(name: String): String {
        val value = InstrumentationRegistry.getArguments().getString(name)
        assumeTrue("Run with isolated Priestess acceptance arguments", value != null)
        return requireNotNull(value)
    }

    private fun waitForText(text: String, substring: Boolean = false) {
        compose.waitUntil(timeoutMillis = 12_000) {
            compose.onAllNodes(hasText(text, substring = substring))
                .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
        }
    }

    private fun sessionPreferences() = InstrumentationRegistry.getInstrumentation().targetContext
        .getSharedPreferences("device_session", Context.MODE_PRIVATE)
}
