"""'Has it changed?' for the app's read endpoints (UI pass 2026-12-22, owner: "snappy and instant").

GET responses on the listed paths get a fingerprint (ETag = hash of the JSON body). When the app sends that fingerprint
back (If-None-Match) and the answer is the same, the reply is an empty 304 instead of the whole body. The fingerprint is
of THIS user's answer, so it can only ever match that user's own copy; responses are marked `private` so no shared cache
keeps them. Streaming (the chat) and paths not listed are untouched, and a response that already sets its own ETag
(the search index) is left as it is."""
import hashlib
from typing import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

ETAG_PATH_PREFIXES = ("/stocks/", "/portfolio/health", "/portfolio/holdings", "/alerts",
                      "/sentiment-feed", "/analyzer/impulse")
SKIP_PREFIXES = ("/chat", "/stocks/search-index")
SKIP_SUFFIXES = ("/live-price",)     # GET /stocks/{symbol}/live-price: Cache-Control private, no-store and no ETag (spec/api.md)
MAX_BODY = 2_000_000


def etag_for(body: bytes) -> str:
    return 'W/"' + hashlib.sha256(body).hexdigest()[:32] + '"'


def matches(header: str, etag: str) -> bool:
    tags = [t.strip() for t in header.split(",") if t.strip()]
    bare = etag[2:] if etag.startswith("W/") else etag
    return "*" in tags or any(t in (etag, bare) or (t.startswith("W/") and t[2:] == bare) for t in tags)


def wanted(path: str, prefixes: Iterable[str] = ETAG_PATH_PREFIXES) -> bool:
    return not path.startswith(SKIP_PREFIXES) and not path.rstrip("/").endswith(SKIP_SUFFIXES) and path.startswith(tuple(prefixes))


class ETagMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.method != "GET" or not wanted(request.url.path):
            return await call_next(request)
        response = await call_next(request)
        if response.status_code != 200 or "etag" in response.headers or \
                not response.headers.get("content-type", "").startswith("application/json"):
            return response
        body = b""
        async for chunk in response.body_iterator:
            body += chunk
            if len(body) > MAX_BODY:
                break
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length",)}
        if len(body) > MAX_BODY:
            return Response(body, status_code=200, headers=headers, media_type=response.media_type)
        tag = etag_for(body)
        headers["ETag"] = tag
        headers["Cache-Control"] = "private, no-cache"
        if matches(request.headers.get("if-none-match", ""), tag):
            keep = {k: v for k, v in headers.items() if k.lower() in ("etag", "cache-control", "vary")}
            return Response(status_code=304, headers=keep)
        return Response(body, status_code=200, headers=headers, media_type=response.media_type)
