package local.priestess.app

import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.channels.trySendBlocking
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import java.io.IOException
import java.util.concurrent.TimeUnit

internal sealed interface StreamUpdate {
    data object Opened : StreamUpdate
    data class Event(val id: Long?, val kind: String?, val data: String) : StreamUpdate
}

internal object PriestessEvents {
    private val sources = EventSources.createFactory(OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .build())

    fun stream(session: Session, after: Long): Flow<StreamUpdate> = callbackFlow {
        val request = Request.Builder()
            .url("${session.server}/api/events?after=$after")
            .header("Accept", "text/event-stream")
            .header("Cookie", "priestess_device=${session.credential}")
            .build()
        val source = sources.newEventSource(request, object : EventSourceListener() {
            override fun onOpen(eventSource: EventSource, response: Response) {
                trySendBlocking(StreamUpdate.Opened)
            }

            override fun onEvent(eventSource: EventSource, id: String?, type: String?, data: String) {
                trySendBlocking(StreamUpdate.Event(id?.toLongOrNull(), type, data))
            }

            override fun onClosed(eventSource: EventSource) {
                close()
            }

            override fun onFailure(eventSource: EventSource, t: Throwable?, response: Response?) {
                close(if (response?.code == 401) ApiFailure(401) else IOException("Event stream disconnected", t))
            }
        })
        awaitClose { source.cancel() }
    }
}
