package local.priestess.app.ui.chat

import android.animation.ValueAnimator
import android.content.res.AssetManager
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException

private data class ArtworkFrame(
    val layers: List<Pair<String, ImageBitmap>>,
    val ratio: Float,
    val speakingMouth: ImageBitmap? = null,
)

private class ArtworkLibrary(private val assets: AssetManager) {
    private val textures = object : LruCache<String, ImageBitmap>(12 * 1024 * 1024) {
        override fun sizeOf(key: String, value: ImageBitmap): Int = value.width * value.height * 4
    }
    private val manifest by lazy {
        try {
            assets.open("role-artwork/manifest.json").bufferedReader().use { JSONObject(it.readText()) }
                .takeIf { it.optInt("schemaVersion") == 1 && it.optString("role") == "priestess" }
        } catch (_: IOException) {
            null
        } catch (_: JSONException) {
            null
        }
    }

    private fun bitmap(file: String): ImageBitmap? {
        if (file.isEmpty()) return null
        return textures.get(file) ?: try {
            assets.open("role-artwork/$file").use { stream ->
                // Runtime artwork is displayed below the source canvas size.
                val options = BitmapFactory.Options().apply { inSampleSize = 2 }
                BitmapFactory.decodeStream(stream, null, options)?.asImageBitmap()
            }?.also { textures.put(file, it) }
        } catch (_: IOException) {
            null
        }
    }

    fun load(key: String): ArtworkFrame? {
        val config = manifest ?: return null
        val canvas = config.optJSONObject("canvas") ?: return null
        val width = canvas.optInt("width").takeIf { it > 0 } ?: return null
        val height = canvas.optInt("height").takeIf { it > 0 } ?: return null
        val ratio = width.toFloat() / height
        val files = config.optJSONObject("assets") ?: return null
        fun image(id: String, format: String = "webp"): ImageBitmap? =
            bitmap(files.optJSONObject(id)?.optJSONObject(format)?.optString("path").orEmpty())

        val combination = config.optJSONObject("combinations")?.optJSONObject(key)
        val order = config.optJSONArray("layerOrder")
        if (combination != null && order != null) {
            val layers = (0 until order.length()).map { order.optString(it) }
                .filter { !combination.isNull(it) }
                .map { layer -> layer to image(combination.optString(layer)) }
            val speaking = if (combination.isNull("speakingMouth")) null
                else image(combination.optString("speakingMouth"))
            if (layers.isNotEmpty() && layers.all { it.second != null } &&
                (combination.isNull("speakingMouth") || speaking != null)
            ) return ArtworkFrame(layers.map { (layer, image) -> layer to requireNotNull(image) }, ratio, speaking)
        }
        val fallback = config.optString("fallback")
        return (image(fallback) ?: image(fallback, "png"))
            ?.let { ArtworkFrame(listOf("fallback" to it), ratio) }
    }
}

@Composable
internal fun RoleArtwork(
    key: String,
    modifier: Modifier,
    legacy: @Composable (Modifier) -> Unit,
) {
    val assets = LocalContext.current.applicationContext.assets
    val library = remember(assets) { ArtworkLibrary(assets) }
    var frame by remember(library) { mutableStateOf<ArtworkFrame?>(null) }
    LaunchedEffect(library, key) {
        frame = withContext(Dispatchers.IO) { library.load(key) }
    }
    val loaded = frame
    if (loaded == null) {
        legacy(modifier)
        return
    }

    val alternate = loaded.speakingMouth.takeIf { key.endsWith(".speaking") }
    var open by remember(alternate) { mutableStateOf(alternate != null) }
    LaunchedEffect(alternate) {
        if (alternate == null || !ValueAnimator.areAnimatorsEnabled()) return@LaunchedEffect
        while (true) {
            delay(180)
            open = !open
        }
    }
    val portraitHeight = (LocalConfiguration.current.screenHeightDp - 560).coerceIn(80, 156).dp
    val breathing = if (loaded.layers.first().first != "fallback" && ValueAnimator.areAnimatorsEnabled()) {
        rememberInfiniteTransition(label = "portrait breathing").animateFloat(
            initialValue = 1f,
            targetValue = 1.009f,
            animationSpec = infiniteRepeatable(tween(durationMillis = 2500), RepeatMode.Reverse),
            label = "portrait scale",
        )
    } else null
    Box(
        modifier.height(portraitHeight).aspectRatio(loaded.ratio).testTag("roleArtwork").graphicsLayer {
            val scale = breathing?.value ?: 1f
            scaleX = scale
            scaleY = scale
            transformOrigin = TransformOrigin(.5f, .98f)
        },
    ) {
        loaded.layers.forEach { (layer, image) ->
            Image(
                bitmap = if (layer == "mouth" && open && alternate != null) alternate else image,
                contentDescription = null,
                modifier = Modifier.matchParentSize(),
                contentScale = ContentScale.Fit,
            )
        }
    }
}
