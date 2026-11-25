package local.priestess.app

import org.json.JSONObject
import java.io.IOException
import java.net.HttpCookie
import java.net.HttpURLConnection
import java.net.URI
import java.net.URISyntaxException
import java.util.Locale

internal data class Session(val server: String, val credential: String)
internal data class ChatMessage(val id: Long, val role: String, val text: String, val status: String)
internal data class Snapshot(
    val conversationId: Long,
    val deviceName: String,
    val messages: List<ChatMessage>,
    val avatarVisible: Boolean,
    val resting: Boolean,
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
        val token = request("/api/devices/pair", JSONObject().put("code", code).put("name", name)) { response ->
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
        return Snapshot(
            conversationId = id,
            deviceName = device.getString("name"),
            messages = List(messages.length()) { index ->
                val row = messages.getJSONObject(index)
                ChatMessage(
                    row.getLong("message_id"), row.getString("role"),
                    row.getString("text"), row.getString("status"),
                )
            },
            avatarVisible = history.getBoolean("avatar_visible"),
            resting = history.getJSONObject("role_state").getBoolean("resting"),
        )
    }

    fun send(conversationId: Long, clientId: String, text: String) {
        json("/api/messages", JSONObject()
            .put("conversation_id", conversationId)
            .put("client_message_id", clientId)
            .put("text", text))
    }

    private fun json(path: String, body: JSONObject? = null): JSONObject =
        request(path, body) { response ->
            JSONObject(response.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
        }

    private fun <T> request(path: String, body: JSONObject?, read: (HttpURLConnection) -> T): T {
        val connection = URI.create(server + path).toURL().openConnection() as HttpURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 5_000
            connection.readTimeout = 8_000
            connection.useCaches = false
            connection.setRequestProperty("Accept", "application/json")
            credential?.let { connection.setRequestProperty("Cookie", "priestess_device=$it") }
            if (body != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                val payload = body.toString().toByteArray(Charsets.UTF_8)
                connection.setFixedLengthStreamingMode(payload.size)
                connection.outputStream.use { it.write(payload) }
            }
            val status = connection.responseCode
            if (status !in 200..299) throw ApiFailure(status)
            return read(connection)
        } finally {
            connection.disconnect()
        }
    }
}
