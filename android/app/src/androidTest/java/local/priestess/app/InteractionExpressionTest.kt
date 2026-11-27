package local.priestess.app

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.io.File

class InteractionExpressionTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    @Test
    fun restoresLatestMoodAfterCancelPlaybackAndFailure() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val address = args.getString("expressionServer")
        val code = args.getString("expressionCode")
        val admin = args.getString("expressionAdmin")
        assumeTrue("Requires the isolated interaction-expression fixture", address != null && code != null && admin != null)
        val server = requireNotNull(address)
        val context = instrument.targetContext
        assumeTrue("Requires an unpaired test installation",
            context.getSharedPreferences("device_session", Context.MODE_PRIVATE).all.isEmpty())
        val session = PriestessApi(server).pair(requireNotNull(code), "Android expression fixture")
        val client = OkHttpClient()
        fun request(path: String, method: String, body: JSONObject? = null, token: String = requireNotNull(admin)): JSONObject {
            val query = Request.Builder().url(server + path).header("Cookie", "priestess_device=$token")
                .method(method, body?.toString()?.toRequestBody("application/json".toMediaType()))
            return client.newCall(query.build()).execute().use { response ->
                check(response.isSuccessful) { "Fixture returned HTTP ${response.code}" }
                JSONObject(requireNotNull(response.body).string())
            }
        }
        fun mood(value: String) {
            request("/api/role-state", "PUT", JSONObject().put("mood", value).put("timezone", "Asia/Shanghai")
                .put("rest_start", JSONObject.NULL).put("rest_end", JSONObject.NULL))
        }
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        val device = request("/api/devices/me", "GET", token = session.credential).getLong("id")
        fun action(kind: String) {
            request("/api/devices/$device/actions", "POST", JSONObject().put("kind", kind))
        }
        val store = SessionStore(context)
        val hold = compose.onNodeWithTag("holdToTalk")
        try {
            mood("calm")
            store.save(session)
            shell("am start -W -n ${context.packageName}/.MainActivity")
            waitText("实时同步已连接")
            action("show")
            waitExpression("平静")

            hold.performTouchInput { down(center) }
            waitExpression("录音")
            mood("quiet")
            waitText("角色登场 · 安静")
            waitExpression("录音")
            hold.performTouchInput { moveTo(Offset(center.x, -3 * center.y)); up() }
            waitText("已取消录音")
            waitExpression("安静")
            // Let the canceled AudioRecord release the microphone before the next gesture.
            SystemClock.sleep(400)

            hold.performTouchInput { down(center) }
            waitExpression("录音")
            SystemClock.sleep(250)
            play(File(context.filesDir, "interaction-test/command.wav"))
            hold.performTouchInput { up() }
            waitExpression("等待")
            mood("tired")
            waitText("角色登场 · 疲倦")
            waitExpression("播报")
            action("hide")
            waitText("角色隐藏 · 疲倦")
            assertFalse(hasExpression("播报"))
            mood("happy")
            waitText("角色隐藏 · 愉快")
            assertFalse(hasExpression("愉快"))
            compose.onNodeWithText("停止播报").performClick()
            action("show")
            waitExpression("愉快")

            request("/__interaction_test/fail-download", "POST", JSONObject())
            compose.onNodeWithText("重播语音").performClick()
            waitExpression("等待")
            waitText("音频暂时不可用，可重播。")
            waitExpression("愉快")
            assertFalse(hasExpression("等待"))

            compose.onNodeWithText("重播语音").performClick()
            waitExpression("播报")
            waitExpression("愉快")
            assertFalse(hasExpression("播报"))
        } finally {
            store.clear()
            shell("input keyevent KEYCODE_HOME")
        }
    }

    private fun play(file: File) {
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build())
            file.inputStream().use { player.setDataSource(it.fd) }
            player.prepare()
            player.start()
            SystemClock.sleep(player.duration.toLong() + 100)
        } finally {
            player.release()
        }
    }

    private fun waitText(text: String) = compose.waitUntil(12_000) {
        compose.onAllNodes(hasText(text, substring = true)).fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
    }

    private fun waitExpression(label: String) = compose.waitUntil(12_000) { hasExpression(label) }

    private fun hasExpression(label: String) = compose.onAllNodes(hasContentDescription("${label}表情"))
        .fetchSemanticsNodes(atLeastOneRootRequired = false).isNotEmpty()
}
