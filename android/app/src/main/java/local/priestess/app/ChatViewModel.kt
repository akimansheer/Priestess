package local.priestess.app

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.takeWhile
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONException
import java.io.IOException
import java.security.GeneralSecurityException
import java.util.UUID
import javax.net.ssl.SSLException

internal enum class ConnectionState { CONNECTING, LIVE, RECONNECTING }
internal enum class VoicePhase(val label: String) {
    IDLE(""), RECORDING("正在录音，松开发送，上滑取消"), LIMIT("已达录音上限，松开发送或上滑取消"),
    WAKE_RECORDING("已唤醒，正在录音，最多 6 秒"),
    UPLOADING("正在上传录音"), TRANSCRIBING("正在转写"), WAITING_REPLY("等待文字回复"),
    WAITING_AUDIO("等待语音合成"),
    RETRY(""), NOTICE(""),
}

internal data class VoiceState(val phase: VoicePhase = VoicePhase.IDLE, val detail: String = phase.label) {
    val canRecord: Boolean get() = phase == VoicePhase.IDLE || phase == VoicePhase.NOTICE
}

private class PendingVoice(val conversationId: Long, wav: ByteArray) {
    val recordingId: String = UUID.randomUUID().toString()
    var wav: ByteArray? = wav
    var turnId: Long? = null
}

internal data class ChatState(
    val initializing: Boolean = true,
    val busy: Boolean = false,
    val server: String = "",
    val paired: Boolean = false,
    val snapshot: Snapshot? = null,
    val connection: ConnectionState = ConnectionState.CONNECTING,
    val draft: String = "",
    val retrySend: Boolean = false,
    val error: String? = null,
    val voice: VoiceState = VoiceState(),
    val playback: PlaybackState = PlaybackState(),
)

internal class ChatViewModel(application: Application) : AndroidViewModel(application) {
    private val store = SessionStore(application)
    private val mutableState = MutableStateFlow(ChatState())
    val state = mutableState.asStateFlow()
    private val syncLock = Mutex()
    private var session: Session? = null
    private var cursor: Long? = null
    private var pendingId: String? = null
    private var recording: HeldRecording? = null
    private var voiceJob: Job? = null
    private var pendingVoice: PendingVoice? = null
    private val player = VoicePlayback(application)
    private var playbackJob: Job? = null
    private var expiryJob: Job? = null
    private var foreground = false

    init {
        runRequest {
            try {
                val (stored, savedCursor, clip) = withContext(Dispatchers.IO) {
                    Triple(store.load(), store.loadCursor(), store.loadClip())
                }
                session = stored
                cursor = savedCursor.takeIf { stored != null }
                if (stored != null && clip != null) selectClip(clip)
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
        cursor = null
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

    fun microphoneDenied() {
        showVoice(VoicePhase.NOTICE, "麦克风权限未开启。请授权后重新按住说话。")
    }

    fun enterForeground() {
        foreground = true
    }

    fun leaveForeground() {
        foreground = false
        cancelRecording("已离开前台，录音已取消。")
        stopPlayback()
    }

    fun toggleWake() {
        if (WakeControl.state.value.enabled) {
            WakeService.stop(getApplication())
            if (recording?.automatic == true) cancelRecording("已关闭唤醒，录音已取消。")
        } else if (foreground && session != null && state.value.snapshot != null) {
            WakeService.start(getApplication())
        }
    }

    fun onWake(token: String, fromNotification: Boolean) {
        if (!foreground || session == null || state.value.snapshot == null ||
            voiceJob?.isCompleted == false || !WakeControl.claim(token, fromNotification)) return
        if (state.value.voice.phase == VoicePhase.RETRY) discardVoice()
        if (!startRecording(automatic = true)) WakeControl.voiceBusy(false)
    }

    fun stopPlayback() {
        playbackJob?.cancel()
        playbackJob = null
        player.stop()
        if (state.value.playback.phase != PlaybackPhase.READY) showPlayback(PlaybackPhase.READY)
    }

    fun replayVoice() {
        val stored = session ?: return
        val clip = state.value.playback.clip ?: return
        if (state.value.playback.phase == PlaybackPhase.READY) playVoice(stored, clip)
    }

    private fun playVoice(stored: Session, clip: PlaybackClip) {
        if (!foreground || recording != null) return
        if (clip.remainingMillis <= 0) {
            expireClip()
            return
        }
        showPlayback(PlaybackPhase.LOADING)
        playbackJob = viewModelScope.launch {
            try {
                recordVoiceTiming("download_begin", clip.turnId)
                val bytes = withContext(Dispatchers.IO) { PriestessApi(stored.server, stored.credential).downloadVoice(clip) }
                recordVoiceTiming("download_end", clip.turnId)
                WakeControl.microphone.withLock { }
                if (clip.remainingMillis <= 0) {
                    expireClip()
                } else {
                    player.play(
                        bytes,
                        started = {
                            recordVoiceTiming("playback_start", clip.turnId)
                            showPlayback(PlaybackPhase.PLAYING)
                        },
                        finished = { showPlayback(PlaybackPhase.READY, it) },
                    )
                }
            } catch (error: ApiFailure) {
                when (error.status) {
                    401 -> {
                        playbackJob = null
                        revoke(stored)
                    }
                    404, 410 -> expireClip()
                    else -> showPlayback(PlaybackPhase.READY, "音频暂时不可用，可重播。")
                }
            } catch (_: IOException) {
                showPlayback(PlaybackPhase.READY, "音频下载失败，可重播。")
            }
        }
    }

    private fun selectClip(clip: PlaybackClip) {
        stopPlayback()
        expiryJob?.cancel()
        mutableState.update { it.copy(playback = PlaybackState(clip)) }
        expiryJob = viewModelScope.launch {
            delay(clip.remainingMillis.coerceAtLeast(0))
            expireClip()
        }
    }

    private fun expireClip() {
        stopPlayback()
        mutableState.update { it.copy(playback = PlaybackState(notice = "语音音频已不可用。")) }
    }

    private fun showPlayback(phase: PlaybackPhase, notice: String? = null) {
        WakeControl.playbackBusy(phase != PlaybackPhase.READY)
        mutableState.update { it.copy(playback = it.playback.copy(phase = phase, notice = notice)) }
    }

    fun startRecording(automatic: Boolean = false): Boolean {
        val stored = session ?: return false
        val chat = state.value.snapshot?.conversationId ?: return false
        if (!state.value.voice.canRecord || voiceJob?.isCompleted == false) return false
        WakeControl.voiceBusy(true)
        stopPlayback()
        val hold = HeldRecording(automatic)
        recording = hold
        showVoice(if (automatic) VoicePhase.WAKE_RECORDING else VoicePhase.RECORDING)
        launchVoice {
            val wav = try {
                WakeControl.microphone.withLock { hold.wav { showVoice(VoicePhase.LIMIT) } }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: SecurityException) {
                microphoneDenied()
                return@launchVoice
            } catch (_: IOException) {
                showVoice(VoicePhase.NOTICE, "录音中断或设备不支持此录音格式，请重录。")
                return@launchVoice
            } catch (_: IllegalStateException) {
                showVoice(VoicePhase.NOTICE, "麦克风无法开始录音，请重录。")
                return@launchVoice
            } finally {
                if (recording === hold) recording = null
            }
            if (wav == null) {
                showVoice(VoicePhase.NOTICE, if (automatic) "没有听到指令，已结束本轮。"
                    else "录音太短，请按住说话后松开。")
                return@launchVoice
            }
            val pending = PendingVoice(chat, wav)
            pendingVoice = pending
            submitVoice(stored, pending)
        }
        return true
    }

    fun releaseRecording() {
        recording?.finish()
    }

    fun cancelRecording(message: String = "已取消录音") {
        if (recording?.isHeld != true) return
        voiceJob?.cancel()
        recording = null
        showVoice(VoicePhase.NOTICE, message)
    }

    fun retryVoice() {
        val stored = session ?: return
        val pending = pendingVoice ?: return
        if (voiceJob?.isCompleted == false || state.value.voice.phase != VoicePhase.RETRY) return
        launchVoice { submitVoice(stored, pending) }
    }

    private fun launchVoice(block: suspend () -> Unit) {
        WakeControl.voiceBusy(true)
        voiceJob = viewModelScope.launch {
            try {
                block()
            } finally {
                WakeControl.voiceBusy(false)
            }
        }
    }

    fun discardVoice() {
        if (state.value.voice.phase != VoicePhase.RETRY) return
        pendingVoice = null
        showVoice(VoicePhase.IDLE)
    }

    private suspend fun submitVoice(stored: Session, pending: PendingVoice) {
        val api = PriestessApi(stored.server, stored.credential)
        try {
            val existing = pending.turnId
            showVoice(if (existing == null) VoicePhase.UPLOADING else VoicePhase.TRANSCRIBING)
            var turn = withContext(Dispatchers.IO) {
                if (existing == null) {
                    recordVoiceTiming("upload_begin")
                    api.uploadVoice(pending.conversationId, pending.recordingId, checkNotNull(pending.wav)).also {
                        recordVoiceTiming("upload_end", it.id)
                    }
                } else api.voiceStatus(existing)
            }
            pending.turnId = turn.id
            pending.wav = null
            while (turn.status in activeVoiceStatuses) {
                showVoice(VoicePhase.TRANSCRIBING)
                delay(500)
                turn = withContext(Dispatchers.IO) { api.voiceStatus(turn.id) }
            }
            val messageId = turn.messageId
            if (turn.status == "failed") {
                val reason = when (turn.failure) {
                    "empty_audio", "empty_transcript" -> "没有识别到语音，请重录。"
                    "transcription_timeout" -> "语音转写超时，请重录。"
                    "conversation_limit" -> "会话消息数已达上限。"
                    "rate_limited" -> "发送过于频繁，请稍后重录。"
                    else -> "这段录音未能处理，请重录。"
                }
                showVoice(VoicePhase.NOTICE, reason)
            } else if (turn.status == "completed" && messageId != null) {
                showVoice(VoicePhase.WAITING_REPLY)
                while (session === stored) {
                    val status = state.value.snapshot?.messages?.firstOrNull { it.id == messageId }?.status
                    if (status == "completed" || status == "failed") {
                        if (status == "failed") showVoice(VoicePhase.NOTICE, "转写已保存，文字回复失败。")
                        else {
                            awaitSynthesis(stored, api, turn.id)
                            showVoice(VoicePhase.IDLE)
                        }
                        break
                    }
                    readSnapshot(stored)
                    delay(900)
                }
            } else {
                showVoice(VoicePhase.NOTICE, "未取得可用转写任务，请重录。")
            }
            pendingVoice = null
        } catch (error: ApiFailure) {
            when (error.status) {
                401 -> revoke(stored)
                408, 429, in 500..599 -> showVoice(VoicePhase.RETRY, "语音服务暂时不可用，可重试同一段录音。")
                else -> {
                    pendingVoice = null
                    showVoice(VoicePhase.NOTICE, "录音请求未被接受（HTTP ${error.status}），请重录。")
                }
            }
        } catch (_: IOException) {
            showVoice(VoicePhase.RETRY, "连接中断，可重试同一段录音。")
        } catch (_: JSONException) {
            showVoice(VoicePhase.RETRY, "未能确认语音任务，可重试同一段录音。")
        }
    }

    private suspend fun awaitSynthesis(stored: Session, api: PriestessApi, turnId: Long) {
        try {
            withTimeoutOrNull(15_000) {
                while (session === stored) {
                    val payload = withContext(Dispatchers.IO) { api.synthesisStatus(turnId) }
                    when (payload.getString("status")) {
                        "ready" -> {
                            val clip = PlaybackClip.fromPayload(payload) ?: return@withTimeoutOrNull
                            syncLock.withLock {
                                if (session === stored && clip.synthesisId != state.value.playback.clip?.synthesisId) {
                                    cursor?.let { saveCursor(it, clip) }
                                    selectClip(clip)
                                    playVoice(stored, clip)
                                }
                            }
                            return@withTimeoutOrNull
                        }
                        "pending", "running" -> {
                            showVoice(VoicePhase.WAITING_AUDIO)
                            delay(500)
                        }
                        else -> return@withTimeoutOrNull
                    }
                }
            }
        } catch (error: ApiFailure) {
            if (error.status == 401) revoke(stored)
        } catch (_: IOException) {
            // Text has already been saved. A late SSE event can still deliver audio.
        } catch (_: JSONException) {
            // An incompatible audio response does not invalidate the voice turn.
        }
    }

    suspend fun synchronize() {
        val stored = session ?: return
        var backoff = 1_000L
        try {
            while (session === stored) {
                try {
                    if (cursor == null || state.value.snapshot == null) readSnapshot(stored)
                    val after = cursor ?: return
                    PriestessEvents.stream(stored, after).takeWhile { update ->
                        when (update) {
                            StreamUpdate.Opened -> {
                                // Reconcile acknowledged actions even when the corresponding events expired.
                                readSnapshot(stored)
                                backoff = 1_000L
                                setConnection(ConnectionState.LIVE)
                                true
                            }
                            is StreamUpdate.Event -> when (update.kind) {
                                "device.revoked" -> throw ApiFailure(401)
                                "stream.reset" -> {
                                    setConnection(ConnectionState.RECONNECTING)
                                    readSnapshot(stored, replaceCursor = true)
                                    false
                                }
                                else -> {
                                    applyEvent(stored, update)
                                    session === stored
                                }
                            }
                        }
                    }.collect {}
                } catch (error: IOException) {
                    if (error is ApiFailure && error.status == 401) {
                        revoke(stored)
                        return
                    }
                } catch (_: JSONException) {
                    showError("同步收到无法读取的状态，请检查 Priestess 服务版本。")
                }
                if (session !== stored) return
                setConnection(ConnectionState.RECONNECTING)
                delay(backoff)
                backoff = (backoff * 2).coerceAtMost(8_000L)
            }
        } finally {
            if (session === stored) setConnection(ConnectionState.CONNECTING)
        }
    }

    suspend fun watchMoodExpiry() {
        state.map { it.snapshot?.roleState }.distinctUntilChanged().collectLatest { role ->
            if (role == null || role.mood == Mood.CALM) return@collectLatest
            val stored = session ?: return@collectLatest
            delay(role.moodUntil?.let { (it * 1000 - role.observedAt).coerceAtLeast(250) } ?: 30_000)
            while (session === stored) {
                try {
                    val refreshed = withContext(Dispatchers.IO) {
                        PriestessApi(stored.server, stored.credential).roleState()
                    }
                    val replaced = syncLock.withLock {
                        val current = state.value.snapshot ?: return@withLock false
                        if (session !== stored || !refreshed.newerThan(current.roleState)) return@withLock false
                        mutableState.update { it.copy(snapshot = current.copy(roleState = refreshed)) }
                        true
                    }
                    if (replaced) break
                } catch (error: IOException) {
                    if (error is ApiFailure && error.status == 401) {
                        revoke(stored)
                        return@collectLatest
                    }
                } catch (_: JSONException) {
                    // Keep displaying the last server-confirmed state.
                }
                delay(5_000)
            }
        }
    }

    private suspend fun applyEvent(stored: Session, event: StreamUpdate.Event) = syncLock.withLock {
        val id = event.id ?: return@withLock
        if (session !== stored || id <= (cursor ?: -1)) return@withLock
        val current = state.value.snapshot
        if (event.kind == "role_state.changed" && current != null) {
            if (id > current.eventCursor) {
                val role = withContext(Dispatchers.IO) {
                    PriestessApi(stored.server, stored.credential).roleState()
                }
                if (session !== stored) return@withLock
                if (role.newerThan(current.roleState)) {
                    mutableState.update { it.copy(snapshot = current.copy(roleState = role)) }
                }
            }
            // The full snapshot reconciles role state on reconnect, so replay is safe.
            cursor = id
            return@withLock
        }
        if (event.kind in snapshotEvents && id > (current?.eventCursor ?: -1)) {
            fetchSnapshot(stored, replaceCursor = false)
        }
        val clip = if (event.kind == "voice.ready") {
            try {
                PlaybackClip.fromEvent(event.data)
            } catch (_: JSONException) {
                null
            }
        } else null
        val fresh = clip?.takeUnless { it.synthesisId == state.value.playback.clip?.synthesisId }
        saveCursor(id, fresh)
        if (fresh != null) {
            selectClip(fresh)
            playVoice(stored, fresh)
        }
    }

    private suspend fun readSnapshot(stored: Session, replaceCursor: Boolean = false) = syncLock.withLock {
        if (session === stored) fetchSnapshot(stored, replaceCursor)
    }

    private suspend fun fetchSnapshot(stored: Session, replaceCursor: Boolean) {
        val chat = state.value.snapshot?.conversationId.takeUnless { replaceCursor }
        val snapshot = withContext(Dispatchers.IO) {
            val api = PriestessApi(stored.server, stored.credential)
            var latest = api.snapshot(chat)
            for (id in latest.actionIds) {
                if (id <= latest.avatarActionId) continue
                val visible = api.acknowledge(id) ?: continue
                latest = latest.copy(avatarVisible = visible, avatarActionId = id)
            }
            latest
        }
        if (replaceCursor || cursor == null) saveCursor(snapshot.eventCursor)
        mutableState.update {
            val previous = it.snapshot?.roleState
            val role = if (previous != null && !snapshot.roleState.newerThan(previous)) previous else snapshot.roleState
            it.copy(snapshot = snapshot.copy(roleState = role))
        }
    }

    private suspend fun saveCursor(id: Long, clip: PlaybackClip? = null) {
        withContext(Dispatchers.IO) { store.saveCursor(id, clip) }
        cursor = id
    }

    private suspend fun clearSession(message: String?, expected: Session? = session) = syncLock.withLock {
        if (session !== expected) return@withLock
        session = null
        WakeService.stop(getApplication())
        stopPlayback()
        expiryJob?.cancel()
        if (state.value.voice.phase != VoicePhase.IDLE) {
            recording = null
            pendingVoice = null
            // A 401 from the voice job itself must still finish clearing credentials.
            if (voiceJob != kotlinx.coroutines.currentCoroutineContext()[Job]) voiceJob?.cancel()
        }
        cursor = null
        pendingId = null
        try {
            // Clear durable state before hiding the paired screen, which cancels its stream.
            withContext(Dispatchers.IO) { store.clear() }
        } finally {
            mutableState.update { ChatState(initializing = false, busy = it.busy, server = it.server, error = message) }
        }
    }

    private suspend fun revoke(stored: Session) {
        try {
            clearSession("设备已撤销或凭据失效，请重新配对。", stored)
        } catch (_: IOException) {
            showError("设备已失效，系统未能清除本地记录。")
        }
    }

    private fun runRequest(request: suspend () -> Unit) {
        if (state.value.busy) return
        mutableState.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                request()
            } catch (error: ApiFailure) {
                val current = session
                if (error.status == 401 && current != null) {
                    revoke(current)
                } else if (state.value.error == null) {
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

    private fun setConnection(connection: ConnectionState) = mutableState.update { it.copy(connection = connection) }

    private fun showVoice(phase: VoicePhase, detail: String = phase.label) =
        mutableState.update { it.copy(voice = VoiceState(phase, detail)) }

    override fun onCleared() {
        player.stop()
    }

    private companion object {
        val activeVoiceStatuses = setOf("pending", "transcribing", "processing_text")
        val snapshotEvents = setOf(
            "message.created", "reply.queued", "reply.started", "reply.completed", "reply.failed",
            "role_state.changed", "device.action",
        )
    }
}
