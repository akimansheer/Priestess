package local.priestess.app

import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Build
import android.os.SystemClock
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File

class VoiceSamplePlaybackTest {
    @Test
    fun playLocalAcousticSample() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("playSample") == "1")
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val sample = File(context.filesDir, "ptt-sample.wav")
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            sample.inputStream().use { player.setDataSource(it.fd) }
            if (Build.VERSION.SDK_INT >= 28) {
                val outputs = context.getSystemService(AudioManager::class.java)
                    .getDevices(AudioManager.GET_DEVICES_OUTPUTS)
                outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
                    ?.let { player.preferredDevice = it }
            }
            player.prepare()
            // Start after the host has opened the app and pressed the microphone control.
            SystemClock.sleep(6_000)
            player.start()
            SystemClock.sleep(player.duration.toLong() + 20_000)
        } finally {
            player.release()
        }
    }
}
