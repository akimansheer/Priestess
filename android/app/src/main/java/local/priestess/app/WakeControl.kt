package local.priestess.app

import android.os.SystemClock
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import java.util.UUID

internal data class WakeHit(val token: String, val needsTap: Boolean, val expiresAt: Long)

internal data class WakeState(
    val enabled: Boolean = false,
    val capturing: Boolean = false,
    val voiceBusy: Boolean = false,
    val playbackBusy: Boolean = false,
    val cooldownUntil: Long = 0,
    val hit: WakeHit? = null,
    val notice: String? = null,
) {
    val canListen: Boolean
        get() = enabled && !voiceBusy && !playbackBusy && hit == null &&
            SystemClock.elapsedRealtime() >= cooldownUntil
}

/** Process-local ownership of the microphone and one pending wake. Mutations are on the main thread. */
internal object WakeControl {
    private val mutableState = MutableStateFlow(WakeState())
    val state = mutableState.asStateFlow()
    val microphone = Mutex()
    @Volatile var visible = false

    fun enable() {
        mutableState.update { it.copy(enabled = true, notice = null) }
    }

    fun disable(message: String? = null) {
        mutableState.update { it.copy(enabled = false, capturing = false, hit = null, notice = message) }
    }

    fun capturing(active: Boolean) = mutableState.update { it.copy(capturing = active && it.enabled) }

    fun voiceBusy(active: Boolean) =
        mutableState.update { it.copy(voiceBusy = active, hit = if (active) null else it.hit) }

    fun playbackBusy(active: Boolean) = mutableState.update {
        val cooldown = if (it.playbackBusy && !active) SystemClock.elapsedRealtime() + 650 else it.cooldownUntil
        it.copy(playbackBusy = active, hit = if (active) null else it.hit, cooldownUntil = cooldown)
    }

    fun detected(needsTap: Boolean) {
        if (!state.value.canListen) return
        val hit = WakeHit(UUID.randomUUID().toString(), needsTap, SystemClock.elapsedRealtime() + 15_000)
        mutableState.update { it.copy(hit = hit) }
    }

    fun expireBackgroundHit() = mutableState.update {
        if (it.hit != null && SystemClock.elapsedRealtime() >= it.hit.expiresAt) it.copy(hit = null) else it
    }

    fun claim(token: String, fromNotification: Boolean): Boolean {
        val current = state.value
        val hit = current.hit ?: return false
        if (!visible || !current.enabled || current.voiceBusy || current.playbackBusy ||
            hit.token != token || hit.needsTap != fromNotification ||
            SystemClock.elapsedRealtime() >= hit.expiresAt) return false
        voiceBusy(true)
        return true
    }

    fun requireNotificationTap() = mutableState.update {
        if (it.hit?.needsTap == false) {
            it.copy(hit = it.hit.copy(needsTap = true))
        } else it
    }
}
