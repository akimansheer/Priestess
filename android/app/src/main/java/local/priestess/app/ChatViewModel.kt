package local.priestess.app

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONException
import java.io.IOException
import java.security.GeneralSecurityException
import java.util.UUID
import javax.net.ssl.SSLException

internal data class ChatState(
    val initializing: Boolean = true,
    val busy: Boolean = false,
    val server: String = "",
    val paired: Boolean = false,
    val snapshot: Snapshot? = null,
    val draft: String = "",
    val retrySend: Boolean = false,
    val error: String? = null,
)

internal class ChatViewModel(application: Application) : AndroidViewModel(application) {
    private val store = SessionStore(application)
    private val mutableState = MutableStateFlow(ChatState())
    val state = mutableState.asStateFlow()
    private var session: Session? = null
    private var pendingId: String? = null

    init {
        runRequest {
            try {
                session = withContext(Dispatchers.IO) { store.load() }
            } catch (_: IllegalArgumentException) {
                clearSession("本机配对记录已失效，请重新配对。")
            } catch (_: GeneralSecurityException) {
                clearSession("本机配对记录已失效，请重新配对。")
            }
            session?.let { stored ->
                mutableState.update { it.copy(server = stored.server, paired = true, initializing = false) }
                readSnapshot(stored)
            }
        }
    }

    fun pair(address: String, name: String, code: String) = runRequest {
        val origin = serverOrigin(address)
        val stored = withContext(Dispatchers.IO) {
            PriestessApi(origin).pair(code.trim(), name.trim()).also(store::save)
        }
        session = stored
        mutableState.update { it.copy(server = origin, paired = true) }
        readSnapshot(stored)
    }

    fun refresh() {
        val stored = session ?: return
        runRequest { readSnapshot(stored) }
    }

    fun setDraft(text: String) {
        if (pendingId == null && text.codePointCount(0, text.length) <= 8000) {
            mutableState.update { it.copy(draft = text) }
        }
    }

    fun send() {
        val stored = session ?: return
        val chat = state.value.snapshot?.conversationId ?: return
        val text = state.value.draft.trim().ifEmpty { return }
        runRequest {
            val id = pendingId ?: UUID.randomUUID().toString().also { pendingId = it }
            mutableState.update { it.copy(retrySend = true) }
            try {
                withContext(Dispatchers.IO) { PriestessApi(stored.server, stored.credential).send(chat, id, text) }
            } catch (error: ApiFailure) {
                if (error.status in 400..499) {
                    pendingId = null
                    mutableState.update { it.copy(retrySend = false) }
                }
                throw error
            }
            pendingId = null
            mutableState.update { it.copy(draft = "", retrySend = false) }
            readSnapshot(stored)
        }
    }

    fun unpair() = runRequest { clearSession(null) }

    private suspend fun readSnapshot(stored: Session) {
        val chat = state.value.snapshot?.conversationId
        val snapshot = withContext(Dispatchers.IO) { PriestessApi(stored.server, stored.credential).snapshot(chat) }
        mutableState.update { it.copy(snapshot = snapshot) }
    }

    private suspend fun clearSession(message: String?) {
        session = null
        pendingId = null
        mutableState.update { ChatState(initializing = false, busy = true, server = it.server, error = message) }
        withContext(Dispatchers.IO) { store.clear() }
    }

    private fun runRequest(request: suspend () -> Unit) {
        if (state.value.busy) return
        mutableState.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                request()
            } catch (error: ApiFailure) {
                if (session != null && error.status == 401) {
                    try {
                        clearSession("设备已撤销或凭据失效，请重新配对。")
                    } catch (_: IOException) {
                        showError("设备已失效，系统未能清除本地记录。")
                    }
                } else {
                    showError(when (error.status) {
                        400 -> "配对码无效、已使用或已过期。"
                        409 -> if (session == null) "设备名称已使用。" else "会话消息已达上限或发送冲突。"
                        429 -> "发送过于频繁，请稍后再试。"
                        in 300..399 -> "服务发生重定向，请填写最终服务地址。"
                        else -> "服务返回错误（HTTP ${error.status}），请检查服务后重试。"
                    })
                }
            } catch (error: InvalidServerAddress) {
                showError(error.message ?: "请检查服务地址或输入内容。")
            } catch (_: IllegalArgumentException) {
                showError("服务返回了无法读取的数据，请检查 Priestess 服务版本。")
            } catch (_: SSLException) {
                showError("无法验证 HTTPS 连接，请检查服务证书。")
            } catch (_: IOException) {
                showError(if (state.value.retrySend) "未收到发送确认，可重试同一条消息。"
                    else "操作未完成，请检查网络、服务地址或本地存储后重试。")
            } catch (_: JSONException) {
                showError("服务返回了无法读取的数据，请检查 Priestess 服务版本。")
            } catch (_: GeneralSecurityException) {
                showError("无法保存设备凭据，请重新配对。")
            } finally {
                mutableState.update { it.copy(initializing = false, busy = false) }
            }
        }
    }

    private fun showError(message: String) = mutableState.update { it.copy(error = message) }
}
