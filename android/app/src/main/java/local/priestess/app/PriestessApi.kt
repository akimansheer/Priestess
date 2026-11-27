package local.priestess.app

import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpCookie
import java.net.HttpURLConnection
import java.net.URI
import java.net.URISyntaxException
import java.util.Locale

internal data class Session(val server: String, val credential: String)
internal data class ChatMessage(val id: Long, val role: String, val text: String, val status: String, val source: String)
internal data class VoiceTurn(val id: Long, val status: String, val messageId: Long?, val failure: String?)
internal data class Snapshot(
    val conversationId: Long,
    val deviceName: String,
    val messages: List<ChatMessage>,
    val avatarVisible: Boolean,
    val avatarActionId: Long,
    val actionIds: List<Long>,
    val eventCursor: Long,
    val roleState: RoleState,
)

internal class ApiFailure(val status: Int) : IOException()
internal class InvalidServerAddress : IllegalArgumentException(
    "请输入完整的 HTTP 或 HTTPS 服务地址，例如 http://192.168.1.4:8000",
)

internal fun serverOrigin(input: String): String {
    val uri = try {
        URI(input.trim())
    } catch (_: URISyntaxException) {
        throw InvalidServerAddress()
    }
    val scheme = uri.scheme?.lowercase(Locale.ROOT)
    val host = uri.host?.lowercase(Locale.ROOT)
    if ((scheme != "http" && scheme != "https") || host.isNullOrEmpty() ||
        uri.rawUserInfo != null || uri.rawQuery != null || uri.rawFragment != null ||
        (uri.rawPath != "" && uri.rawPath != "/") || (uri.port != -1 && uri.port !in 1..65535)
    ) throw InvalidServerAddress()
    val defaultPort = if (scheme == "https") 443 else 80
    val port = if (uri.port == defaultPort) -1 else uri.port
    return URI(scheme, null, host, port, null, null, null).toASCIIString()
}

internal class PriestessApi(private val server: String, private val credential: String? = null) {
    fun pair(code: String, name: String): Session {
        val payload = JSONObject().put("code", code).put("name", name).toString().toByteArray(Charsets.UTF_8)
        val token = request("/api/devices/pair", payload) { response ->
            response.headerFields.entries
                .filter { it.key.equals("Set-Cookie", ignoreCase = true) }
                .flatMap { it.value.flatMap(HttpCookie::parse) }
                .firstOrNull { it.name == "priestess_device" }
                ?.value
        }
        if (token == null || !token.matches(Regex("[A-Za-z0-9_-]{43}"))) throw IOException()
        return Session(server, token)
    }

    fun snapshot(existingConversation: Long?): Snapshot {
        val device = json("/api/devices/me")
        val id = existingConversation ?: json("/api/conversations/default", JSONObject()).getLong("conversation_id")
        val history = json("/api/conversations/$id/history")
        val messages = history.getJSONArray("messages")
        val actions = history.getJSONArray("actions")
        return Snapshot(
            conversationId = id,
            deviceName = device.getString("name"),
            messages = List(messages.length()) { index ->
                val row = messages.getJSONObject(index)
                ChatMessage(
                    row.getLong("message_id"), row.getString("role"),
                    row.getString("text"), row.getString("status"), row.optString("source"),
                )
            },
            avatarVisible = history.getBoolean("avatar_visible"),
            avatarActionId = history.getLong("avatar_action_id"),
            actionIds = List(actions.length()) { index -> actions.getJSONObject(index).getLong("action_id") },
            eventCursor = history.getLong("event_cursor"),
            roleState = RoleState.fromJson(history.getJSONObject("role_state")),
        )
    }

    fun roleState(): RoleState = RoleState.fromJson(json("/api/role-state"))

    fun acknowledge(actionId: Long): Boolean? {
        val result = json("/api/actions/$actionId/ack", JSONObject())
        return if (result.getBoolean("apply")) result.getBoolean("avatar_visible") else null
    }

    fun send(conversationId: Long, clientId: String, text: String) {
        json("/api/messages", JSONObject()
            .put("conversation_id", conversationId)
            .put("client_message_id", clientId)
            .put("text", text))
    }

    fun uploadVoice(chat: Long, recordingId: String, wav: ByteArray): VoiceTurn =
        request("/api/voice/transcriptions?conversation_id=$chat&recording_id=$recordingId", wav, "audio/wav") {
            voiceTurn(readJson(it))
        }

    fun voiceStatus(id: Long): VoiceTurn = voiceTurn(json("/api/voice/transcriptions/$id"))

    fun synthesisStatus(id: Long): JSONObject = json("/api/voice/transcriptions/$id/synthesis")
    fun downloadVoice(clip: PlaybackClip): ByteArray =
        request(clip.path, null, accept = "audio/wav") { response ->
            if (response.contentType?.substringBefore(';') != "audio/wav") throw IOException("Invalid audio type")
            response.inputStream.use { stream ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (true) {
                    val count = stream.read(buffer)
                    if (count < 0) break
                    if (output.size() + count > 2 * 1024 * 1024) throw IOException("Audio is too large")
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            }
        }

    private fun voiceTurn(row: JSONObject) = VoiceTurn(
        row.getLong("turn_id"), row.getString("status"),
        row.optLong("message_id").takeIf { it > 0 },
        if (row.isNull("failure_code")) null else row.getString("failure_code"),
    )

    private fun json(path: String, body: JSONObject? = null): JSONObject =
        request(path, body?.toString()?.toByteArray(Charsets.UTF_8), read = ::readJson)

    private fun readJson(response: HttpURLConnection) =
        JSONObject(response.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })

    private fun <T> request(
        path: String, body: ByteArray?, contentType: String = "application/json; charset=utf-8",
        accept: String = "application/json",
        read: (HttpURLConnection) -> T,
    ): T {
        val connection = URI.create(server + path).toURL().openConnection() as HttpURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 5_000
            connection.readTimeout = 8_000
            connection.useCaches = false
            connection.setRequestProperty("Accept", accept)
            credential?.let { connection.setRequestProperty("Cookie", "priestess_device=$it") }
            if (body != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", contentType)
                connection.setFixedLengthStreamingMode(body.size)
                connection.outputStream.use { it.write(body) }
            }
            val status = connection.responseCode
            if (status !in 200..299) throw ApiFailure(status)
            return read(connection)
        } finally {
            connection.disconnect()
        }
    }
}
