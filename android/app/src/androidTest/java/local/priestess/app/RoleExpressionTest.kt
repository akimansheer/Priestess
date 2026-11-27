package local.priestess.app

import android.content.Context
import android.os.ParcelFileDescriptor
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class RoleExpressionTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun rendersMoodAndRejectsStaleRoleSnapshotOnReconnect() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val address = args.getString("roleServer")
        val code = args.getString("roleCode")
        val admin = args.getString("roleAdmin")
        assumeTrue("Requires an isolated role-state test server", address != null && code != null && admin != null)
        val server = requireNotNull(address)
        val context = instrument.targetContext
        val prefs = context.getSharedPreferences("device_session", Context.MODE_PRIVATE)
        assumeTrue("Requires an unpaired test installation", prefs.all.isEmpty())
        val session = PriestessApi(server).pair(requireNotNull(code), "Android mood test")
        val client = OkHttpClient()
        fun request(path: String, cookie: String = requireNotNull(admin), method: String = "GET",
                    payload: JSONObject = JSONObject()): JSONObject {
            val request = Request.Builder().url(server + path).header("Cookie", "priestess_device=$cookie")
            if (method != "GET") request.method(method, payload.toString().toRequestBody("application/json".toMediaType()))
            return client.newCall(request.build()).execute().use { response ->
                check(response.isSuccessful) { "Fixture returned HTTP ${response.code}" }
                JSONObject(requireNotNull(response.body).string())
            }
        }
        fun mood(value: String) {
            request("/api/role-state", method = "PUT", payload = JSONObject()
                .put("mood", value).put("timezone", "Asia/Shanghai")
                .put("rest_start", JSONObject.NULL).put("rest_end", JSONObject.NULL))
        }
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        val open = "am start -W -n ${context.packageName}/.MainActivity"
        val device = request("/api/devices/me", session.credential).getLong("id")
        val actionPath = "/api/devices/$device/actions"
        val store = SessionStore(context)
        try {
            mood("calm")
            store.save(session)
            shell(open)
            compose.waitUntil(12_000) { compose.onAllNodes(hasText("实时同步已连接")).fetchSemanticsNodes().isNotEmpty() }
            request(actionPath, method = "POST", payload = JSONObject().put("kind", "show"))
            waitForExpression("平静")
            for ((value, label) in listOf("happy" to "愉快", "quiet" to "安静", "tired" to "疲倦")) {
                mood(value)
                waitForExpression(label)
            }

            request("/__role_test/short", method = "POST")
            mood("happy")
            waitForExpression("愉快")
            request("/__role_test/advance", method = "POST")
            waitForExpression("平静")
            mood("quiet")
            waitForExpression("安静")

            request("/__role_test/reset", method = "POST")
            compose.waitUntil(12_000) {
                compose.onAllNodes(hasText("实时同步已连接")).fetchSemanticsNodes(atLeastOneRootRequired = false)
                    .isNotEmpty() && request("/__role_test/status").getInt("stale_sent") == 2
            }
            waitForExpression("安静")
            assertFalse(visible("疲倦"))
            assertEquals("quiet", request("/api/role-state").getString("mood"))

            request(actionPath, method = "POST", payload = JSONObject().put("kind", "hide"))
            compose.waitUntil(12_000) { !visible("安静") }
            mood("happy")
            compose.waitUntil(12_000) { compose.onAllNodes(hasText("角色隐藏 · 愉快", substring = true))
                .fetchSemanticsNodes().isNotEmpty() }
            assertFalse(visible("愉快"))
        } finally {
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun waitForExpression(label: String) = compose.waitUntil(12_000) { visible(label) }

    private fun visible(label: String) = compose.onAllNodes(hasContentDescription("${label}表情"))
        .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
}
