"""Reject state-changing API requests whose body is not JSON.

Besides correctness, this blocks cross-site HTML form submissions (which cannot
send application/json without a CORS preflight) as an extra CSRF layer for the
unauthenticated login/register endpoints.
"""

from __future__ import annotations

import json

from starlette.types import ASGIApp, Receive, Scope, Send

UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class JsonContentTypeMiddleware:
    def __init__(self, app: ASGIApp, prefix: str = "/api/") -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in UNSAFE
            and scope["path"].startswith(self.prefix)
        ):
            headers = dict(scope["headers"])
            has_body = headers.get(b"content-length", b"0") not in (b"0", b"") or (
                b"transfer-encoding" in headers
            )
            content_type = headers.get(b"content-type", b"").split(b";")[0].strip().lower()
            if has_body and content_type != b"application/json":
                body = json.dumps(
                    {
                        "type": "https://dbchangelab.dev/problems/unsupported_media_type",
                        "title": "Unsupported media type",
                        "status": 415,
                        "detail": "Request bodies must be application/json.",
                        "code": "unsupported_media_type",
                        "instance": scope["path"],
                    }
                ).encode()
                await send(
                    {
                        "type": "http.response.start",
                        "status": 415,
                        "headers": [
                            (b"content-type", b"application/problem+json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
