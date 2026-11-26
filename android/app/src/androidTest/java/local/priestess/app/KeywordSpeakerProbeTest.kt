package local.priestess.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.os.ParcelFileDescriptor
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs

class KeywordSpeakerProbeTest {
    @Test
    @SuppressLint("MissingPermission")
    fun captureBuiltInSpeakerForLocalKeywordSpotting() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("keywordSpeakerProbe") == "1")
        val instrument = InstrumentationRegistry.getInstrumentation()
        val context = instrument.targetContext
        assertEquals(PackageManager.PERMISSION_GRANTED, context.checkSelfPermission(Manifest.permission.RECORD_AUDIO))
        val files = File(context.filesDir, "m3061")
        val output = File(files, "output").apply { mkdirs() }
        val speaker = context.getSystemService(AudioManager::class.java).getDevices(AudioManager.GET_DEVICES_OUTPUTS)
            .first { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
        fun shell(command: String) {
            ParcelFileDescriptor.AutoCloseInputStream(instrument.uiAutomation.executeShellCommand(command))
                .bufferedReader().use { it.readText() }
        }
        shell("am start -W -n ${context.packageName}/.MainActivity")
        try {
            for (name in listOf("Serena-names", "Cherry-names", "Serena-greeting", "Cherry-command")) {
                capture(File(files, "input/$name.wav"), File(output, "$name.wav"), speaker)
            }
        } finally {
            shell("input keyevent KEYCODE_HOME")
        }
    }

    @SuppressLint("MissingPermission")
    private fun capture(input: File, output: File, speaker: AudioDeviceInfo) {
        val rate = 16_000
        val channels = AudioFormat.CHANNEL_IN_MONO
        val format = AudioFormat.ENCODING_PCM_16BIT
        val minimum = AudioRecord.getMinBufferSize(rate, channels, format)
        assertTrue(minimum > 0)
        val record = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, rate, channels, format, minimum * 2)
        val player = MediaPlayer()
        try {
            assertEquals(AudioRecord.STATE_INITIALIZED, record.state)
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            input.inputStream().use { player.setDataSource(it.fd) }
            player.prepare()
            player.setPreferredDevice(speaker)
            val prefix = rate / 4
            val samples = ShortArray(prefix + (player.duration + 750) * rate / 1000)
            record.startRecording()
            assertEquals(AudioRecord.RECORDSTATE_RECORDING, record.recordingState)
            fun fill(start: Int, end: Int) {
                var offset = start
                while (offset < end) {
                    val read = record.read(samples, offset, minOf(end - offset, rate / 10), AudioRecord.READ_BLOCKING)
                    assertTrue("Microphone returned $read", read > 0)
                    offset += read
                }
            }
            fill(0, prefix)
            player.start()
            fill(prefix, prefix + rate / 2)
            assertEquals(AudioDeviceInfo.TYPE_BUILTIN_SPEAKER, player.routedDevice?.type)
            fill(prefix + rate / 2, samples.size)
            val peak = samples.maxOf { abs(it.toInt()) }
            assertTrue("No useful microphone signal", peak > 64)
            val wav = ByteBuffer.allocate(44 + samples.size * 2).order(ByteOrder.LITTLE_ENDIAN)
                .put("RIFF".toByteArray()).putInt(36 + samples.size * 2).put("WAVEfmt ".toByteArray())
                .putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate * 2).putShort(2).putShort(16)
                .put("data".toByteArray()).putInt(samples.size * 2)
            samples.forEach { wav.putShort(it) }
            output.writeBytes(wav.array())
            Log.i("PriestessKeywordProbe", "${input.name} frames=${samples.size} peak=$peak route=builtin_speaker")
        } finally {
            player.release()
            if (record.recordingState == AudioRecord.RECORDSTATE_RECORDING) record.stop()
            record.release()
        }
    }
}
