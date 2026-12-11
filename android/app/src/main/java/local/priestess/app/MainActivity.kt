package local.priestess.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.TextView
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
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.structuralEqualityPolicy
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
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
import local.priestess.app.ui.chat.MessageBubble
import local.priestess.app.ui.chat.VoiceHud
import local.priestess.app.ui.theme.PriestessTheme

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
            val state = model.state.collectAsStateWithLifecycle()
            val initializing by remember(state) { derivedStateOf { state.value.initializing } }
            val paired by remember(state) { derivedStateOf { state.value.paired } }
            PriestessTheme {
                Surface(Modifier.fillMaxSize()) {
                    Box(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing).imePadding()) {
                        when {
                            initializing -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                            paired -> ChatScreen(state, model)
                            else -> PairingScreen(state.value, model::pair)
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

private data class ChatPresentation(
    val ready: Boolean,
    val deviceName: String,
    val messages: List<ChatMessage>,
    val connection: ConnectionState,
    val voice: VoiceState,
    val playback: PlaybackState,
    val busy: Boolean,
    val error: String?,
    val draft: String,
    val retrySend: Boolean,
)

@Composable
private fun ChatScreen(source: State<ChatState>, model: ChatViewModel) {
    val state by remember(source) {
        derivedStateOf(structuralEqualityPolicy()) {
            val chat = source.value
            ChatPresentation(
                chat.snapshot != null, chat.snapshot?.deviceName ?: chat.server,
                chat.snapshot?.messages.orEmpty(), chat.connection, chat.voice, chat.playback,
                chat.busy, chat.error, chat.draft, chat.retrySend,
            )
        }
    }
    val listState = rememberLazyListState()
    val focus = LocalFocusManager.current
    val messages = state.messages
    LaunchedEffect(messages.size) {
        if (messages.isNotEmpty()) listState.scrollToItem(messages.lastIndex)
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically) {
            Text("共享会话", style = MaterialTheme.typography.headlineSmall)
            TextButton(onClick = model::refresh, enabled = !state.busy) { Text("刷新") }
        }
        Text(state.deviceName, style = MaterialTheme.typography.labelLarge)
        Text(
            when (state.connection) {
                ConnectionState.CONNECTING -> "正在连接同步"
                ConnectionState.LIVE -> "实时同步已连接"
                ConnectionState.RECONNECTING -> "正在重新连接"
            },
            style = MaterialTheme.typography.labelMedium,
        )
        ChatRole(source)
        VoiceHud(state.voice, state.playback, model::replayVoice, model::stopPlayback)
        if (messages.isEmpty()) {
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                if (state.busy) CircularProgressIndicator(Modifier.size(24.dp))
                else if (state.ready) Text("还没有消息", color = MaterialTheme.colorScheme.onSurfaceVariant)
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
                maxLines = 4, enabled = state.ready && !state.retrySend)
            Button(onClick = { focus.clearFocus(); model.send() },
                enabled = state.ready && !state.busy && state.draft.isNotBlank()) {
                Text(if (state.retrySend) "重试发送" else "发送")
            }
        }
        VoiceInput(state.voice, state.ready, model)
        WakeControls(state.ready, model)
        TextButton(onClick = model::unpair, enabled = !state.busy) { Text("清除本机配对") }
    }
}

@Composable
private fun ChatRole(source: State<ChatState>) {
    val available by remember(source) { derivedStateOf { source.value.snapshot != null } }
    if (!available) return
    val visible by remember(source) { derivedStateOf { source.value.snapshot?.avatarVisible == true } }
    val label = remember(source) {
        derivedStateOf {
            source.value.snapshot?.let {
                val avatar = if (it.avatarVisible) "登场" else "隐藏"
                val activity = if (it.roleState.resting) "休息中" else "活动中"
                "角色$avatar · ${it.roleState.mood.label} · $activity"
            }.orEmpty()
        }
    }
    val appearance = remember(source) {
        derivedStateOf(structuralEqualityPolicy()) {
            val chat = source.value
            val voiceInteraction = interactionExpression(chat.voice.phase, chat.playback.phase)
            val waitingForReply = chat.snapshot?.messages.orEmpty().any {
                it.role == "user" && (it.status == "pending" || it.status == "running")
            }
            RoleAppearance(
                chat.snapshot?.roleState?.mood ?: Mood.CALM,
                voiceInteraction ?: InteractionExpression.WAITING.takeIf { waitingForReply },
            )
        }
    }
    val textStyle = MaterialTheme.typography.bodyLarge
    val color = MaterialTheme.colorScheme.onSurfaceVariant.toArgb()
    val density = LocalDensity.current
    val lineHeight = with(density) { textStyle.lineHeight.roundToPx() }
    val textSize = with(density) { textStyle.fontSize.toPx() }
    val letterSpacing = textStyle.letterSpacing.value / textStyle.fontSize.value
    AndroidView(
        factory = { context ->
            TextView(context).apply {
                includeFontPadding = false
                importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
                gravity = Gravity.CENTER_VERTICAL
            }
        },
        modifier = Modifier.fillMaxWidth().semantics { text = AnnotatedString(label.value) },
        update = { view ->
            if (view.currentTextColor != color) view.setTextColor(color)
            if (view.textSize != textSize) view.setTextSize(TypedValue.COMPLEX_UNIT_PX, textSize)
            if (view.letterSpacing != letterSpacing) view.letterSpacing = letterSpacing
            if (view.minimumHeight != lineHeight) view.minimumHeight = lineHeight
            val changed = label.value
            if (view.text.toString() != changed) view.text = changed
        },
    )
    if (visible) RoleExpression(appearance)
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
private fun Notice(message: String?) {
    if (message != null) Text(message, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(vertical = 6.dp))
}
