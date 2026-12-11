package local.priestess.app

import android.content.Context
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class CrossPlatformRoleTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun displaysRoleStatesFromSharedVisualFixture() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val server = args.getString("visualServer")
        val code = args.getString("visualCode")
        assumeTrue("Requires the isolated visual fixture", server != null && code != null)
        val address = requireNotNull(server)
        val context = instrument.targetContext
        check(context.getSharedPreferences("device_session", Context.MODE_PRIVATE).all.isEmpty()) {
            "Use an unpaired Android test installation"
        }
        val session = PriestessApi(address).pair(requireNotNull(code), "Android M6 visual")
        val store = SessionStore(context)
        val client = OkHttpClient()
        fun command(path: String, post: Boolean = false): JSONObject {
            val request = Request.Builder().url("$address/__m6_visual/$path")
            if (post) request.post(ByteArray(0).toRequestBody())
            return client.newCall(request.build()).execute().use { response ->
                check(response.isSuccessful) { "Fixture returned HTTP ${response.code}" }
                JSONObject(requireNotNull(response.body).string())
            }
        }
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        fun seesCaption(caption: String) = compose.onAllNodes(hasText(caption))
            .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()

        try {
            store.save(session)
            shell("am start -W -n ${context.packageName}/.MainActivity")
            compose.waitUntil(15_000) { seesCaption("实时同步已连接") }
            command("ack/0", post = true)
            val deadline = SystemClock.elapsedRealtime() + 135_000
            var previous = 0
            while (SystemClock.elapsedRealtime() < deadline) {
                val step = command("step")
                if (step.optBoolean("finished")) return
                val index = step.optInt("index")
                if (index <= previous) {
                    SystemClock.sleep(150)
                    continue
                }
                val caption = step.getString("caption")
                val expression = step.optString("expression")
                val visible = expression.isNotEmpty()
                val artwork = step.getBoolean("artwork")
                compose.waitUntil(15_000) {
                    val expressionNodes = compose.onAllNodes(
                        hasContentDescription(if (visible) expression else "表情", substring = !visible),
                    ).fetchSemanticsNodes(atLeastOneRootRequired = false)
                    val portraitNodes = compose.onAllNodes(hasTestTag("roleArtwork"))
                        .fetchSemanticsNodes(atLeastOneRootRequired = false)
                    seesCaption(caption) && expressionNodes.isNotEmpty() == visible &&
                        portraitNodes.isNotEmpty() == artwork
                }
                command("ack/$index", post = true)
                previous = index
            }
            error("Timed out waiting for the visual fixture to finish")
        } finally {
            store.clear()
        }
    }
}
