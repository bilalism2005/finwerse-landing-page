"""gzip for the API's answers, except the live-streamed chat routes (owner 2026-12-25).

Starlette 0.37's GZipMiddleware also compresses streaming responses, which would hold a live chat stream back until enough
text is buffered. Paths in STREAM_PREFIXES therefore pass through untouched; everything else gets gzip when the client asks
for it and the answer is at least `minimum_size` bytes.
"""
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

STREAM_PREFIXES = ("/chat", "/chatbot")


class SelectiveGZipMiddleware:
    def __init__(self, app: ASGIApp, minimum_size: int = 1000) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not str(scope.get("path", "")).startswith(STREAM_PREFIXES):
            await self.gzip(scope, receive, send)
            return
        await self.app(scope, receive, send)
