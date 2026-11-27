package local.priestess.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val model: ChatViewModel by viewModels()
    private val notificationHit = MutableStateFlow<String?>(null)

    override fun onStart() {
        super.onStart()
        model.enterForeground()
    }

    override fun onStop() {
        model.leaveForeground()
        super.onStop()
    }

    override fun onResume() {
        super.onResume()
        WakeControl.visible = true
    }

    override fun onPause() {
        WakeControl.visible = false
        WakeControl.requireNotificationTap()
        super.onPause()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        readWakeIntent(intent)
    }

    private fun readWakeIntent(intent: Intent) {
        intent.getStringExtra(WakeService.EXTRA_HIT)?.let { notificationHit.value = it }
        intent.removeExtra(WakeService.EXTRA_HIT)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        readWakeIntent(intent)
        enableEdgeToEdge()
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                model.state.map { it.paired }.distinctUntilChanged().collectLatest { paired ->
                    if (paired) model.synchronize()
                }
            }
        }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) { model.watchMoodExpiry() }
        }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.RESUMED) {
                val chatReady = model.state.map { it.snapshot != null }.distinctUntilChanged()
                combine(chatReady, WakeControl.state, notificationHit) { ready, wake, tapped ->
                    if (!ready) null else wake.hit?.takeIf { !it.needsTap || it.token == tapped }
                }.collect { hit ->
                    if (hit != null) {
                        model.onWake(hit.token, hit.needsTap)
                        if (notificationHit.value == hit.token) notificationHit.value = null
                    }
                }
            }
        }
        setContent {
            val state by model.state.collectAsStateWithLifecycle()
            MaterialTheme(colorScheme = darkColorScheme(
                primary = Color(0xFFD1BEFF),
                background = Color(0xFF121019),
                surface = Color(0xFF121019),
                surfaceContainer = Color(0xFF211B2D),
            )) {
                Surface(Modifier.fillMaxSize()) {
                    Box(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing).imePadding()) {
                        when {
                            state.initializing -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                            state.paired -> ChatScreen(state, model)
                            else -> PairingScreen(state, model::pair)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PairingScreen(state: ChatState, pair: (String, String, String) -> Unit) {
    var server by rememberSaveable(state.server) { mutableStateOf(state.server) }
    var name by rememberSaveable { mutableStateOf("Android") }
    var code by remember { mutableStateOf("") }
    val focus = LocalFocusManager.current
    Column(
        Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Priestess", style = MaterialTheme.typography.headlineLarge)
        Text("配对设备", style = MaterialTheme.typography.titleLarge)
        Text("在电脑网页的设备管理中生成一次性配对码。")
        OutlinedTextField(server, { server = it }, Modifier.fillMaxWidth().testTag("server"), label = { Text("服务地址") },
            placeholder = { Text("http://192.168.1.4:8000") }, singleLine = true, enabled = !state.busy,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false))
        OutlinedTextField(name, { if (it.length <= 48) name = it }, Modifier.fillMaxWidth(),
            label = { Text("设备名称") }, singleLine = true, enabled = !state.busy)
        OutlinedTextField(code, { if (it.length <= 128) code = it }, Modifier.fillMaxWidth().testTag("pairingCode"),
            label = { Text("配对码") }, singleLine = true, enabled = !state.busy,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii, autoCorrectEnabled = false))
        Notice(state.error)
        Button(
            onClick = { focus.clearFocus(); pair(server, name, code) },
            enabled = !state.busy && server.isNotBlank() && name.isNotBlank() && code.isNotBlank(),
        ) { Text(if (state.busy) "正在配对" else "配对") }
    }
}

@Composable
private fun ChatScreen(state: ChatState, model: ChatViewModel) {
    val snapshot = state.snapshot
    val listState = rememberLazyListState()
    val focus = LocalFocusManager.current
    val messages = snapshot?.messages.orEmpty()
    LaunchedEffect(messages.size) {
        if (messages.isNotEmpty()) listState.scrollToItem(messages.lastIndex)
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically) {
            Text("共享会话", style = MaterialTheme.typography.headlineSmall)
            TextButton(onClick = model::refresh, enabled = !state.busy) { Text("刷新") }
        }
        Text(snapshot?.deviceName ?: state.server, style = MaterialTheme.typography.labelLarge)
        Text(
            when (state.connection) {
                ConnectionState.CONNECTING -> "正在连接同步"
                ConnectionState.LIVE -> "实时同步已连接"
                ConnectionState.RECONNECTING -> "正在重新连接"
            },
            style = MaterialTheme.typography.labelMedium,
        )
        if (snapshot != null) {
            val avatar = if (snapshot.avatarVisible) "登场" else "隐藏"
            val activity = if (snapshot.roleState.resting) "休息中" else "活动中"
            Text("角色$avatar · ${snapshot.roleState.mood.label} · $activity",
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (snapshot.avatarVisible) RoleExpression(snapshot.roleState.mood,
                interactionExpression(state.voice.phase, state.playback.phase))
        }
        if (messages.isEmpty()) {
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                if (state.busy) CircularProgressIndicator(Modifier.size(24.dp))
                else if (snapshot != null) Text("还没有消息", color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth().padding(vertical = 12.dp),
                state = listState, verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(messages, key = { it.id }) { message -> MessageBubble(message) }
            }
        }
        Notice(state.error)
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(state.draft, model::setDraft, Modifier.weight(1f).testTag("draft"), label = { Text("输入消息") },
                maxLines = 4, enabled = snapshot != null && !state.retrySend)
            Button(onClick = { focus.clearFocus(); model.send() },
                enabled = snapshot != null && !state.busy && state.draft.isNotBlank()) {
                Text(if (state.retrySend) "重试发送" else "发送")
            }
        }
        PlaybackControls(state.playback, state.voice.canRecord, model)
        VoiceInput(state.voice, snapshot != null, model)
        WakeControls(snapshot != null, model)
        TextButton(onClick = model::unpair, enabled = !state.busy) { Text("清除本机配对") }
    }
}

@Composable
private fun WakeControls(hasConversation: Boolean, model: ChatViewModel) {
    val wake by WakeControl.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val permissions = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            model.toggleWake()
        } else model.microphoneDenied()
    }
    val label = wake.notice ?: when {
        !wake.enabled -> null
        wake.hit?.needsTap == true -> "已听到唤醒词，等待通知确认"
        wake.capturing -> "正在本地监听「普瑞赛斯」"
        wake.voiceBusy || wake.playbackBusy -> "本地唤醒已暂停"
        else -> "准备监听"
    }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label.orEmpty(), Modifier.weight(1f), style = MaterialTheme.typography.labelSmall)
        TextButton(enabled = hasConversation, onClick = {
            if (wake.enabled) model.toggleWake()
            else {
                val needed = buildList {
                    if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                        add(Manifest.permission.RECORD_AUDIO)
                    }
                    if (Build.VERSION.SDK_INT >= 33 &&
                        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                        add(Manifest.permission.POST_NOTIFICATIONS)
                    }
                }
                if (needed.isEmpty()) model.toggleWake() else permissions.launch(needed.toTypedArray())
            }
        }) { Text(if (wake.enabled) "停止唤醒" else "开启本地唤醒") }
    }
}

@Composable
private fun PlaybackControls(state: PlaybackState, canReplay: Boolean, model: ChatViewModel) {
    val label = state.notice ?: when (state.phase) {
        PlaybackPhase.LOADING -> "正在加载语音"
        PlaybackPhase.PLAYING -> "正在播报"
        PlaybackPhase.READY -> null
    }
    if (state.clip == null && label == null) return
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label ?: "语音回复", Modifier.weight(1f), style = MaterialTheme.typography.labelMedium)
        if (state.clip != null) {
            if (state.phase == PlaybackPhase.READY) {
                TextButton(onClick = model::replayVoice, enabled = canReplay) { Text("重播语音") }
            } else {
                TextButton(onClick = model::stopPlayback) { Text("停止播报") }
            }
        }
    }
}

@Composable
private fun MessageBubble(message: ChatMessage) {
    val own = message.role == "user"
    Box(Modifier.fillMaxWidth(), contentAlignment = if (own) Alignment.CenterEnd else Alignment.CenterStart) {
        Card(Modifier.widthIn(max = 460.dp), colors = CardDefaults.cardColors(
            containerColor = if (own) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainer,
        )) {
            Column(Modifier.padding(horizontal = 14.dp, vertical = 10.dp)) {
                if (message.role == "assistant" && message.source == "proactive") {
                    Text("主动搭话", style = MaterialTheme.typography.labelSmall)
                }
                Text(message.text, style = MaterialTheme.typography.bodyLarge)
                if (own && message.status != "completed") {
                    Text(if (message.status == "failed") "回复失败" else "等待回复",
                        style = MaterialTheme.typography.labelSmall)
                }
            }
        }
    }
}

@Composable
private fun Notice(message: String?) {
    if (message != null) Text(message, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(vertical = 6.dp))
}
