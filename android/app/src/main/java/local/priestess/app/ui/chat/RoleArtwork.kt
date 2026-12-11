package local.priestess.app.ui.chat

import android.animation.ValueAnimator
import android.content.Context
import android.content.res.AssetManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.util.LruCache
import android.view.View
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.withContext
import local.priestess.app.Mood
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import kotlin.math.PI
import kotlin.math.cos

private data class ArtworkFrame(
    val layers: List<Pair<String, Bitmap>>,
    val ratio: Float,
    val speakingMouth: Bitmap? = null,
)

private data class DisplayedArtwork(val frame: ArtworkFrame, val speaking: Boolean)

private class ArtworkLibrary(private val assets: AssetManager) {
    private val textures = object : LruCache<String, Bitmap>(24 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.allocationByteCount
    }
    private val idleFrames = LruCache<String, ArtworkFrame>(4)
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

    private fun bitmap(file: String): Bitmap? {
        if (file.isEmpty()) return null
        return textures.get(file) ?: try {
            assets.open("role-artwork/$file").use { stream ->
                // Runtime artwork is displayed below the source canvas size.
                val options = BitmapFactory.Options().apply { inSampleSize = 2 }
                BitmapFactory.decodeStream(stream, null, options)
            }?.also {
                it.prepareToDraw()
                textures.put(file, it)
            }
        } catch (_: IOException) {
            null
        }
    }

    fun cachedIdle(key: String): ArtworkFrame? = idleFrames.get(key)

    @Synchronized
    fun load(key: String): ArtworkFrame? = cachedIdle(key) ?: decode(key)?.also {
        if (key.endsWith(".idle")) idleFrames.put(key, it)
    }

    private fun decode(key: String): ArtworkFrame? {
        val config = manifest ?: return null
        val canvas = config.optJSONObject("canvas") ?: return null
        val width = canvas.optInt("width").takeIf { it > 0 } ?: return null
        val height = canvas.optInt("height").takeIf { it > 0 } ?: return null
        val ratio = width.toFloat() / height
        val files = config.optJSONObject("assets") ?: return null
        fun image(id: String, format: String = "webp"): Bitmap? =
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

private class ArtworkView(context: Context) : View(context) {
    private val bounds = RectF()
    private val paint = Paint(Paint.FILTER_BITMAP_FLAG)
    private var artwork: ArtworkFrame? = null
    private var breathing = false
    private var speaking = false
    private var animationStart = 0L
    private var speechStart = 0L
    private var visible = false
    private val breathFrame = object : Runnable {
        override fun run() {
            if (!visible || !breathing || !ValueAnimator.areAnimatorsEnabled()) {
                scaleX = 1f
                scaleY = 1f
                return
            }
            val elapsed = SystemClock.uptimeMillis() - animationStart
            val phase = elapsed % 5_000L / 5_000.0
            val scale = (1.0 + 0.0045 * (1 - cos(2 * PI * phase))).toFloat()
            // Reuse the portrait display list while only its transform changes.
            scaleX = scale
            scaleY = scale
            postOnAnimation(this)
        }
    }
    private val mouthFrame = object : Runnable {
        override fun run() {
            if (!visible || !speaking || !ValueAnimator.areAnimatorsEnabled()) return
            invalidate()
            scheduleMouthFrame()
        }
    }

    fun show(frame: ArtworkFrame, speaking: Boolean) {
        if (artwork === frame && this.speaking == speaking) return
        val breath = frame.layers.first().first != "fallback"
        val now = SystemClock.uptimeMillis()
        val animationChanged = breathing != breath || this.speaking != speaking
        if (breath && !breathing) animationStart = now
        if (speaking && !this.speaking) speechStart = now
        artwork = frame
        breathing = breath
        this.speaking = speaking
        if (animationChanged) restartAnimation()
        invalidate()
    }

    override fun onSizeChanged(width: Int, height: Int, oldWidth: Int, oldHeight: Int) {
        bounds.set(0f, 0f, width.toFloat(), height.toFloat())
        pivotX = bounds.centerX()
        pivotY = bounds.bottom * .98f
    }

    override fun onVisibilityAggregated(isVisible: Boolean) {
        super.onVisibilityAggregated(isVisible)
        visible = isVisible
        restartAnimation()
    }

    override fun onDetachedFromWindow() {
        visible = false
        restartAnimation()
        super.onDetachedFromWindow()
    }

    private fun restartAnimation() {
        removeCallbacks(breathFrame)
        removeCallbacks(mouthFrame)
        if (visible && breathing && ValueAnimator.areAnimatorsEnabled()) postOnAnimation(breathFrame)
        else {
            scaleX = 1f
            scaleY = 1f
        }
        if (visible && speaking && ValueAnimator.areAnimatorsEnabled()) scheduleMouthFrame()
    }

    private fun scheduleMouthFrame() {
        val elapsed = SystemClock.uptimeMillis() - speechStart
        postDelayed(mouthFrame, 180L - elapsed % 180L)
    }

    override fun onDraw(canvas: Canvas) {
        val frame = artwork ?: return
        val now = SystemClock.uptimeMillis()
        val animate = breathing && ValueAnimator.areAnimatorsEnabled()
        val open = speaking && (!animate || (now - speechStart) / 180L % 2L == 0L)
        val alternate = frame.speakingMouth
        for ((layer, image) in frame.layers) {
            val bitmap = if (layer == "mouth" && open && alternate != null) alternate else image
            canvas.drawBitmap(bitmap, null, bounds, paint)
        }
    }
}

@Composable
internal fun RoleArtwork(
    key: State<String>,
    modifier: Modifier,
    legacy: @Composable (Modifier) -> Unit,
) {
    val assets = LocalContext.current.applicationContext.assets
    val library = remember(assets) { ArtworkLibrary(assets) }
    var displayed by remember(library) { mutableStateOf<DisplayedArtwork?>(null) }
    val ratio by remember(library) { derivedStateOf { displayed?.frame?.ratio } }
    LaunchedEffect(library, key) {
        snapshotFlow { key.value }.collectLatest { selected ->
            val frame = library.cachedIdle(selected) ?: withContext(Dispatchers.IO) { library.load(selected) }
            displayed = frame?.let { DisplayedArtwork(it, selected.endsWith(".speaking") && it.speakingMouth != null) }
        }
    }
    LaunchedEffect(library) {
        withContext(Dispatchers.IO) {
            for (mood in Mood.entries) library.load("${mood.wireValue}.idle")
        }
    }
    val aspect = ratio
    if (aspect == null) {
        legacy(modifier)
        return
    }

    val portraitHeight = (LocalConfiguration.current.screenHeightDp - 560).coerceIn(80, 156).dp
    AndroidView(
        factory = ::ArtworkView,
        modifier = modifier.height(portraitHeight).aspectRatio(aspect).testTag("roleArtwork"),
        update = { view ->
            val cached = library.cachedIdle(key.value)
            if (cached != null) view.show(cached, speaking = false)
            else displayed?.let { view.show(it.frame, it.speaking) }
        },
    )
}
