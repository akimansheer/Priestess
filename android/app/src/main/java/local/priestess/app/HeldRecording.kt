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

internal class HeldRecording {
    private val released = CompletableDeferred<Unit>()
    val isHeld: Boolean get() = !released.isCompleted

    fun finish() {
        released.complete(Unit)
    }

    @SuppressLint("MissingPermission") // The Activity checks permission for each gesture; the caller handles revocation.
    suspend fun wav(onLimit: () -> Unit): ByteArray? = withContext(Dispatchers.IO) {
        // Avoid opening the microphone for quick taps.
        if (withTimeoutOrNull(150) { released.await() } != null) return@withContext null
        if (!isHeld) return@withContext null
        val bufferSize = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (bufferSize <= 0) throw IOException("Recording format unavailable")
        val recorder = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(bufferSize, 4096))
        val samples = ShortArray(MAX_FRAMES)
        var frames = 0
        try {
            if (!isHeld) return@withContext null
            if (recorder.state != AudioRecord.STATE_INITIALIZED || recorder.sampleRate != RATE ||
                recorder.channelCount != 1 || recorder.audioFormat != AudioFormat.ENCODING_PCM_16BIT
            ) throw IOException("Recording format unavailable")
            recorder.startRecording()
            if (recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IOException("Recording did not start")
            val deadline = SystemClock.elapsedRealtime() + 30_000
            while (isHeld && frames < MAX_FRAMES && SystemClock.elapsedRealtime() < deadline) {
                coroutineContext.ensureActive()
                val read = recorder.read(samples, frames, minOf(640, MAX_FRAMES - frames), AudioRecord.READ_NON_BLOCKING)
                if (read < 0) throw IOException("Recording interrupted")
                frames += read
                if (read == 0) delay(10)
            }
        } finally {
            try {
                if (recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) recorder.stop()
            } finally {
                recorder.release()
            }
        }
        if (isHeld) {
            withContext(Dispatchers.Main.immediate) { if (isHeld) onLimit() }
            released.await()
        }
        if (frames < RATE * 3 / 10) null else encodeWav(samples, frames)
    }

    private companion object {
        const val RATE = 16_000
        const val MAX_FRAMES = RATE * 30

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
