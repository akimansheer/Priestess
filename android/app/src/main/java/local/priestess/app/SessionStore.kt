package local.priestess.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.io.IOException
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal class SessionStore(context: Context) {
    private val preferences = context.getSharedPreferences("device_session", Context.MODE_PRIVATE)
    private val alias = "priestess_device_session"

    fun load(): Session? {
        val server = preferences.getString("server", null) ?: return null
        val encoded = preferences.getString("credential", null) ?: return null
        require(serverOrigin(server) == server)
        val stored = Base64.decode(encoded, Base64.NO_WRAP)
        require(stored.size > 12)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(create = false), GCMParameterSpec(128, stored, 0, 12))
        cipher.updateAAD(server.toByteArray(Charsets.UTF_8))
        val credential = cipher.doFinal(stored, 12, stored.size - 12).toString(Charsets.UTF_8)
        return Session(server, credential)
    }

    fun save(session: Session) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key(create = true))
        cipher.updateAAD(session.server.toByteArray(Charsets.UTF_8))
        val encrypted = cipher.iv + cipher.doFinal(session.credential.toByteArray(Charsets.UTF_8))
        if (!preferences.edit().putString("server", session.server)
                .putString("credential", Base64.encodeToString(encrypted, Base64.NO_WRAP))
                .remove("event_cursor").remove("audio_id").remove("audio_turn").remove("audio_expires").commit()
        ) throw IOException("Could not save device session")
    }

    fun loadCursor(): Long? = preferences.getLong("event_cursor", -1).takeIf { it >= 0 }

    fun loadClip(): PlaybackClip? {
        val id = preferences.getLong("audio_id", 0)
        val turn = preferences.getLong("audio_turn", 0)
        val expires = preferences.getLong("audio_expires", 0)
        return PlaybackClip(id, turn, expires).takeIf { id > 0 && turn > 0 && it.remainingMillis > 0 }
    }

    fun saveCursor(cursor: Long, clip: PlaybackClip? = null) {
        val edit = preferences.edit().putLong("event_cursor", cursor)
        if (clip != null) edit.putLong("audio_id", clip.synthesisId)
            .putLong("audio_turn", clip.turnId).putLong("audio_expires", clip.expiresAt)
        if (!edit.commit()) {
            throw IOException("Could not save event cursor")
        }
    }

    fun clear() {
        if (!preferences.edit().clear().commit()) throw IOException("Could not remove device session")
    }

    private fun key(create: Boolean): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        if (!create) throw GeneralSecurityException("Device session key is missing")
        val config = KeyGenParameterSpec.Builder(
            alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        ).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(config)
            generateKey()
        }
    }
}
