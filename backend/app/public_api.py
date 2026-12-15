"""The published site's API: an explicit allowlist.

With READ_ONLY on, every request is checked against PUBLIC_ROUTES before it reaches the app; anything
else under /api (admin, research, review, uploads, visibility, identity search) answers 404 as if it
did not exist. Website pages (any GET outside /api) are served as usual. This sits on top of the
read-only database and the disabled admin key, so a mistake in one layer is caught by another.
"""
import json
import re

PUBLIC_ROUTES: list[tuple[str, str]] = [
    ("GET", r"/api/health"),
    ("GET", r"/api/meta"),
    ("GET", r"/api/identity/providers"),
    ("GET", r"/api/persons"),
    ("GET", r"/api/persons/[^/]+"),
    ("GET", r"/api/persons/[^/]+/graph"),
    ("GET", r"/api/persons/[^/]+/entities/[^/]+"),
    ("GET", r"/api/persons/[^/]+/evidence"),
    ("GET", r"/api/persons/[^/]+/sources"),
    ("GET", r"/api/persons/[^/]+/claims"),
    ("POST", r"/api/persons/[^/]+/chat"),
    ("POST", r"/api/persons/[^/]+/chat/stream"),
    ("GET", r"/api/persons/[^/]+/chat/starters"),
    ("POST", r"/api/visit"),
]
_COMPILED = [(m, re.compile(rf"^{p}/?$")) for m, p in PUBLIC_ROUTES]
_API = ("/api/", "/docs", "/redoc", "/openapi.json")


def allowed(method: str, path: str) -> bool:
    method = "GET" if method == "HEAD" else method
    if not path.startswith(_API) and path != "/api":
        return method == "GET"  # website pages and static files
    return any(m == method and rx.match(path) for m, rx in _COMPILED)


class PublicOnlyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not allowed(scope["method"], scope["path"]):
            body = json.dumps({"detail": "Not Found"}).encode()
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
