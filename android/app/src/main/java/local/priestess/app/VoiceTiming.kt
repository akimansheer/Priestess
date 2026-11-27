package local.priestess.app

import android.os.SystemClock
import android.util.Log

internal fun recordVoiceTiming(stage: String, turnId: Long = 0) {
    if (BuildConfig.DEBUG) {
        Log.d("PriestessVoiceTiming", "$stage at_ms=${SystemClock.elapsedRealtime()} turn=$turnId")
    }
}
