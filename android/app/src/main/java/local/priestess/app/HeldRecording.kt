package local.priestess.app

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.SystemClock
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder

internal class HeldRecording(val automatic: Boolean = false) {
    private val released = CompletableDeferred<Unit>()
    val isHeld: Boolean get() = !released.isCompleted

    fun finish() {
        if (released.complete(Unit)) recordVoiceTiming("capture_end")
    }

    @SuppressLint("MissingPermission") // The Activity checks permission for each gesture; the caller handles revocation.
    suspend fun wav(onLimit: () -> Unit): ByteArray? = withContext(Dispatchers.IO) {
        // Avoid opening the microphone for quick taps.
        if (!automatic && withTimeoutOrNull(150) { released.await() } != null) return@withContext null
        if (!isHeld) return@withContext null
        val bufferSize = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (bufferSize <= 0) throw IOException("Recording format unavailable")
        val source = if (automatic) MediaRecorder.AudioSource.VOICE_RECOGNITION else MediaRecorder.AudioSource.MIC
        val recorder = AudioRecord(source, RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(bufferSize, 4096))
        val maxSeconds = if (automatic) 6 else 30
        val samples = ShortArray(RATE * maxSeconds)
        var frames = 0
        try {
            if (!isHeld) return@withContext null
            if (recorder.state != AudioRecord.STATE_INITIALIZED || recorder.sampleRate != RATE ||
                recorder.channelCount != 1 || recorder.audioFormat != AudioFormat.ENCODING_PCM_16BIT
            ) throw IOException("Recording format unavailable")
            recorder.startRecording()
            if (recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IOException("Recording did not start")
            val deadline = SystemClock.elapsedRealtime() + maxSeconds * 1000
            while (isHeld && frames < samples.size && SystemClock.elapsedRealtime() < deadline) {
                coroutineContext.ensureActive()
                val read = recorder.read(samples, frames, minOf(640, samples.size - frames), AudioRecord.READ_NON_BLOCKING)
                if (read < 0) throw IOException("Recording interrupted")
                frames += read
                if (read == 0) delay(10)
            }
            if (automatic && isHeld) recordVoiceTiming("capture_end")
        } finally {
            try {
                if (recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) recorder.stop()
            } finally {
                recorder.release()
            }
        }
        if (isHeld && !automatic) {
            withContext(Dispatchers.Main.immediate) { if (isHeld) onLimit() }
            released.await()
        }
        val audible = !automatic || hasCommandAudio(samples, frames)
        if (frames < RATE * 3 / 10 || !audible) null else encodeWav(samples, frames)
    }

    private companion object {
        const val RATE = 16_000

        fun hasCommandAudio(samples: ShortArray, frames: Int): Boolean {
            // Ignore residual wake-word audio while the microphone switches to command capture.
            val block = RATE / 50
            var voicedBlocks = 0
            for (start in RATE / 2..frames - block step block) {
                var energy = 0L
                for (index in start until start + block) {
                    val sample = samples[index].toLong()
                    energy += sample * sample
                }
                if (energy >= block * 500L * 500L) voicedBlocks++
                if (voicedBlocks >= 10) return true
            }
            return false
        }

        fun encodeWav(samples: ShortArray, frames: Int): ByteArray {
            val size = frames * 2
            val wav = ByteBuffer.allocate(44 + size).order(ByteOrder.LITTLE_ENDIAN)
            wav.put("RIFF".toByteArray(Charsets.US_ASCII)).putInt(36 + size)
            wav.put("WAVEfmt ".toByteArray(Charsets.US_ASCII)).putInt(16)
            wav.putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16)
            wav.put("data".toByteArray(Charsets.US_ASCII)).putInt(size)
            for (index in 0 until frames) wav.putShort(samples[index])
            return wav.array()
        }
    }
}
