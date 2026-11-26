package local.priestess.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaDataSource
import android.media.MediaPlayer
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.io.IOException

internal data class PlaybackClip(val synthesisId: Long, val turnId: Long, val expiresAt: Long) {
    val path: String get() = "/api/voice/transcriptions/$turnId/synthesis/audio"
    val remainingMillis: Long get() = expiresAt * 1000 - System.currentTimeMillis()

    companion object {
        fun fromEvent(data: String): PlaybackClip? = fromPayload(JSONObject(data))

        fun fromPayload(payload: JSONObject): PlaybackClip? {
            val clip = PlaybackClip(payload.getLong("synthesis_id"), payload.getLong("voice_turn_id"),
                payload.getLong("expires_at"))
            return clip.takeIf {
                it.synthesisId > 0 && it.turnId > 0 && it.remainingMillis > 0 &&
                    payload.getString("audio_url") == it.path
            }
        }
    }
}

internal enum class PlaybackPhase { READY, LOADING, PLAYING }

internal data class PlaybackState(
    val clip: PlaybackClip? = null,
    val phase: PlaybackPhase = PlaybackPhase.READY,
    val notice: String? = null,
)

/** Main-thread player with short-lived focus and no retained audio file. */
internal class VoicePlayback(private val context: Context) {
    private val manager = context.getSystemService(AudioManager::class.java)
    private val attributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private var player: MediaPlayer? = null
    private var focus: AudioFocusRequest? = null
    private var routeReceiver: BroadcastReceiver? = null

    fun play(bytes: ByteArray, started: () -> Unit, finished: (String?) -> Unit) {
        stop()
        val current = MediaPlayer()
        player = current
        fun complete(message: String?) {
            if (player !== current) return
            stop()
            finished(message)
        }
        current.setOnCompletionListener { complete(null) }
        current.setOnErrorListener { _, _, _ ->
            complete("音频无法播放，可重播。")
            true
        }
        current.setOnPreparedListener {
            if (player !== current) return@setOnPreparedListener
            val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(attributes).setWillPauseWhenDucked(true)
                .setOnAudioFocusChangeListener { change ->
                    if (change < 0) complete("播放已被其他音频打断，可手动重播。")
                }.build()
            if (manager.requestAudioFocus(request) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                complete("当前无法获取音频焦点，可稍后重播。")
                return@setOnPreparedListener
            }
            focus = request
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) {
                    if (intent.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                        complete("音频输出已断开，可手动重播。")
                    }
                }
            }
            ContextCompat.registerReceiver(context, receiver, IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY),
                ContextCompat.RECEIVER_NOT_EXPORTED)
            routeReceiver = receiver
            try {
                current.start()
                started()
            } catch (_: IllegalStateException) {
                complete("音频无法播放，可重播。")
            }
        }
        try {
            current.setAudioAttributes(attributes)
            current.setDataSource(object : MediaDataSource() {
                override fun getSize() = bytes.size.toLong()
                override fun close() = Unit
                override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
                    if (size == 0) return 0
                    if (position < 0 || position >= bytes.size) return -1
                    val start = position.toInt()
                    val count = minOf(size, bytes.size - start)
                    bytes.copyInto(buffer, offset, start, start + count)
                    return count
                }
            })
            current.prepareAsync()
        } catch (_: IOException) {
            complete("音频无法读取，可重播。")
        } catch (_: RuntimeException) {
            complete("音频无法播放，可重播。")
        }
    }

    fun stop() {
        val oldPlayer = player
        player = null
        oldPlayer?.release()
        focus?.let(manager::abandonAudioFocusRequest)
        focus = null
        routeReceiver?.let(context::unregisterReceiver)
        routeReceiver = null
    }
}
