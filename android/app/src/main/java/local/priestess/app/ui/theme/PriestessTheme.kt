package local.priestess.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.res.colorResource
import local.priestess.app.R

private val PriestessTypography = Typography()
private val PriestessShapes = Shapes()

@Composable
internal fun PriestessTheme(content: @Composable () -> Unit) {
    val primary = colorResource(R.color.priestess_primary)
    val surface = colorResource(R.color.priestess_surface)
    val container = colorResource(R.color.priestess_surface_container)
    val colors = remember(primary, surface, container) {
        darkColorScheme(
            primary = primary,
            background = surface,
            surface = surface,
            surfaceContainer = container,
        )
    }
    MaterialTheme(
        colorScheme = colors,
        typography = PriestessTypography,
        shapes = PriestessShapes,
        content = content,
    )
}

internal object PriestessRoleColors {
    val ink @Composable get() = colorResource(R.color.priestess_role_ink)
    val midtone @Composable get() = colorResource(R.color.priestess_role_midtone)
    val highlight @Composable get() = colorResource(R.color.priestess_role_highlight)
}
