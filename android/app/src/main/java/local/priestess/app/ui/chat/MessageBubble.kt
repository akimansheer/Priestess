package local.priestess.app.ui.chat

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import local.priestess.app.ChatMessage

@Composable
internal fun MessageBubble(message: ChatMessage) {
    val own = message.role == "user"
    val proactive = message.role == "assistant" && message.source == "proactive"
    val colors = MaterialTheme.colorScheme
    Box(Modifier.fillMaxWidth(), contentAlignment = if (own) Alignment.CenterEnd else Alignment.CenterStart) {
        Surface(
            modifier = Modifier.widthIn(max = 460.dp),
            shape = RoundedCornerShape(
                topStart = if (own) 20.dp else 6.dp,
                topEnd = if (own) 6.dp else 20.dp,
                bottomEnd = 20.dp,
                bottomStart = 20.dp,
            ),
            color = if (own) colors.primaryContainer else colors.surfaceContainer,
            contentColor = if (own) colors.onPrimaryContainer else colors.onSurface,
        ) {
            Column(
                Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(if (own) "你" else "Priestess", style = MaterialTheme.typography.labelSmall)
                if (proactive) {
                    Surface(
                        color = colors.secondaryContainer,
                        contentColor = colors.onSecondaryContainer,
                        shape = MaterialTheme.shapes.small,
                    ) {
                        Text("主动搭话", Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                            style = MaterialTheme.typography.labelSmall)
                    }
                }
                Text(message.text, style = MaterialTheme.typography.bodyLarge)
                if (own && message.status != "completed") {
                    Text(if (message.status == "failed") "回复失败" else "等待回复",
                        style = MaterialTheme.typography.labelSmall)
                }
            }
        }
    }
}
