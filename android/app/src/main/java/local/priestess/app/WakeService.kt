package local.priestess.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.IBinder
import android.util.Log
import androidx.core.content.ContextCompat
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.KeywordSpotter
import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.IOException

class WakeService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var reader: Job? = null
    private var listenedFrames = 0L
    private var nextReport = WAKE_SAMPLE_RATE * 60L
    private val notifications get() = getSystemService(NotificationManager::class.java)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP || !WakeControl.state.value.enabled) {
            WakeControl.disable()
            stopSelf()
            return START_NOT_STICKY
        }
        if (reader != null) return START_NOT_STICKY
        try {
            notifications.createNotificationChannel(NotificationChannel(LISTEN, "普瑞赛斯本地唤醒",
                NotificationManager.IMPORTANCE_LOW))
            notifications.createNotificationChannel(NotificationChannel(HIT, "普瑞赛斯唤醒提醒",
                NotificationManager.IMPORTANCE_DEFAULT).apply { setSound(null, null) })
            startForeground(LISTEN_ID, listeningNotification(WakeControl.state.value))
        } catch (_: RuntimeException) {
            WakeControl.disable("无法开启唤醒，请在 App 前台确认麦克风权限。")
            stopSelf()
            return START_NOT_STICKY
        }
        scope.launch {
            WakeControl.state.collect { state ->
                if (state.enabled) notifications.notify(LISTEN_ID, listeningNotification(state))
                val hit = state.hit?.takeIf { it.needsTap && canNotify() }
                if (hit == null) notifications.cancel(HIT_ID)
                else notifications.notify(HIT_ID, Notification.Builder(this@WakeService, HIT)
                    .setSmallIcon(R.drawable.ic_priestess_mark)
                    .setColor(getColor(R.color.priestess_role_ink))
                    .setContentTitle("听到了「普瑞赛斯」")
                    .setContentText("点此返回 App 开始录音")
                    .setVisibility(Notification.VISIBILITY_PRIVATE)
                    .setAutoCancel(true)
                    .setTimeoutAfter(15_000)
                    .setContentIntent(open(hit))
                    .build())
            }
        }
        reader = scope.launch(Dispatchers.IO) { listen() }
        return START_NOT_STICKY
    }

    private fun canNotify() = notifications.areNotificationsEnabled() &&
        notifications.getNotificationChannel(HIT)?.importance != NotificationManager.IMPORTANCE_NONE

    private fun open(hit: WakeHit? = null): PendingIntent {
        val intent = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        if (hit != null) {
            intent.data = Uri.parse("priestess://wake/${hit.token}")
            intent.putExtra(EXTRA_HIT, hit.token)
        }
        return PendingIntent.getActivity(this, if (hit == null) 10 else 11, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun listeningNotification(state: WakeState): Notification {
        val stop = PendingIntent.getService(this, 12, Intent(this, WakeService::class.java).setAction(STOP),
            PendingIntent.FLAG_IMMUTABLE)
        val text = when {
            state.hit != null -> "已识别唤醒词，等待继续"
            state.capturing -> "正在本地等待唤醒词"
            else -> "准备或暂停监听"
        }
        return Notification.Builder(this, LISTEN)
            .setSmallIcon(R.drawable.ic_priestess_mark)
            .setColor(getColor(R.color.priestess_role_ink))
            .setContentTitle("普瑞赛斯本地唤醒")
            .setContentText(text)
            .setContentIntent(open())
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "停止唤醒", stop).build())
            .build()
    }

    private suspend fun listen() {
        try {
            val spotter = newWakeSpotter(this)
            try {
                while (WakeControl.state.value.enabled) {
                    withContext(Dispatchers.Main.immediate) { WakeControl.expireBackgroundHit() }
                    if (!WakeControl.state.value.canListen) {
                        delay(50)
                        continue
                    }
                    WakeControl.microphone.withLock { capture(spotter) }
                }
            } finally {
                spotter.release()
            }
        } catch (error: kotlinx.coroutines.CancellationException) {
            throw error
        } catch (error: Exception) {
            fail(error)
        } catch (error: LinkageError) {
            fail(error)
        }
    }

    private suspend fun fail(error: Throwable) = withContext(Dispatchers.Main.immediate) {
        Log.w("PriestessWake", "Local listener stopped", error)
        WakeControl.disable("本地唤醒已停止，请检查麦克风权限后重试。")
        stopSelf()
    }

    @SuppressLint("MissingPermission")
    private suspend fun capture(spotter: KeywordSpotter) {
        if (!WakeControl.state.value.canListen) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            throw SecurityException("Microphone permission lost")
        }
        val channels = AudioFormat.CHANNEL_IN_MONO
        val format = AudioFormat.ENCODING_PCM_16BIT
        val minimum = AudioRecord.getMinBufferSize(WAKE_SAMPLE_RATE, channels, format)
        if (minimum <= 0) throw IOException("Wake PCM format unavailable")
        val recorder = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, WAKE_SAMPLE_RATE,
            channels, format, maxOf(4096, minimum))
        try {
            if (recorder.state != AudioRecord.STATE_INITIALIZED) throw IOException("Wake recorder did not initialize")
            recorder.startRecording()
            if (recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
                throw IOException("Wake recorder did not start")
            }
            val pcm = ShortArray(640)
            while (WakeControl.state.value.canListen && scope.isActive) {
                withContext(Dispatchers.Main.immediate) { WakeControl.capturing(true) }
                if (!listenForKeyword(spotter, recorder, pcm)) break
                withContext(Dispatchers.Main.immediate) {
                    WakeControl.capturing(false)
                    val background = !WakeControl.visible || getSystemService(KeyguardManager::class.java).isKeyguardLocked
                    Log.i("PriestessWake", "Local match background=$background")
                    if (!background || canNotify()) WakeControl.detected(background)
                }
                // Preserve the microphone session on a locked device. Discard pending frames
                // instead of recognizing another keyword or using them in a command recording.
                while (WakeControl.state.value.hit?.needsTap == true && scope.isActive) {
                    readWakeFrames(recorder, pcm)
                    withContext(Dispatchers.Main.immediate) { WakeControl.expireBackgroundHit() }
                    delay(20)
                }
            }
        } finally {
            try {
                recorder.release()
            } finally {
                withContext(kotlinx.coroutines.NonCancellable + Dispatchers.Main.immediate) {
                    WakeControl.capturing(false)
                }
            }
        }
    }

    private suspend fun listenForKeyword(spotter: KeywordSpotter, recorder: AudioRecord, pcm: ShortArray): Boolean {
        val stream = spotter.createStream()
        try {
            while (WakeControl.state.value.canListen && scope.isActive) {
                val count = readWakeFrames(recorder, pcm)
                if (count == 0) {
                    delay(10)
                    continue
                }
                listenedFrames += count
                if (listenedFrames >= nextReport) {
                    Log.i("PriestessWake", "Effective listening seconds=${listenedFrames / WAKE_SAMPLE_RATE}")
                    nextReport += WAKE_SAMPLE_RATE * 60L
                }
                stream.acceptWaveform(FloatArray(count) { pcm[it] / 32768f }, WAKE_SAMPLE_RATE)
                while (spotter.isReady(stream)) {
                    spotter.decode(stream)
                    if (spotter.getResult(stream).keyword.isNotEmpty()) return true
                }
            }
        } finally {
            stream.release()
        }
        return false
    }

    private fun readWakeFrames(recorder: AudioRecord, pcm: ShortArray): Int =
        recorder.read(pcm, 0, pcm.size, AudioRecord.READ_NON_BLOCKING).also {
            if (it < 0) throw IOException("Wake microphone read failed")
        }

    override fun onDestroy() {
        scope.cancel()
        if (WakeControl.state.value.enabled) WakeControl.disable()
        notifications.cancel(HIT_ID)
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    internal companion object {
        const val EXTRA_HIT = "local.priestess.app.wake.HIT"
        private const val STOP = "local.priestess.app.wake.STOP"
        private const val LISTEN = "wake_local"
        private const val HIT = "wake_hit"
        private const val LISTEN_ID = 20
        private const val HIT_ID = 21

        fun start(context: Context) {
            if (WakeControl.state.value.enabled) return
            WakeControl.enable()
            try {
                ContextCompat.startForegroundService(context, Intent(context, WakeService::class.java))
            } catch (_: RuntimeException) {
                WakeControl.disable("无法开启本地唤醒，请在 App 前台重试。")
            }
        }

        fun stop(context: Context) {
            WakeControl.disable()
            context.stopService(Intent(context, WakeService::class.java))
        }
    }
}

internal const val WAKE_SAMPLE_RATE = 16_000

internal fun newWakeSpotter(context: Context): KeywordSpotter {
    val suffix = "epoch-12-avg-2-chunk-16-left-64.int8.onnx"
    return KeywordSpotter(context.assets, KeywordSpotterConfig(
        featConfig = FeatureConfig(sampleRate = WAKE_SAMPLE_RATE, featureDim = 80),
        modelConfig = OnlineModelConfig(transducer = OnlineTransducerModelConfig(
            encoder = "kws/encoder-$suffix", decoder = "kws/decoder-$suffix", joiner = "kws/joiner-$suffix",
        ), tokens = "kws/tokens.txt", numThreads = 2, provider = "cpu"),
        maxActivePaths = 4, keywordsFile = "kws/keywords.txt", keywordsScore = 1f,
        keywordsThreshold = .25f, numTrailingBlanks = 1,
    ))
}
