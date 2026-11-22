import logging
from time import perf_counter

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("uvicorn.error")


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        response_started = False

        def record(status: int) -> None:
            route = scope.get("route")
            path = getattr(route, "path_format", None) or "[unmatched or static]"
            logger.info("http method=%s path=%s status=%d elapsed_ms=%.1f",
                        scope["method"], path, status, (perf_counter() - started) * 1000)

        async def send_logged(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                record(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_logged)
        except Exception:
            if not response_started:
                record(500)
            raise
