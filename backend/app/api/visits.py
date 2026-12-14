"""Site visits: the website reports each page view (no body). Counted as page views, distinct visitors
(the browser's random X-User-Id) and sessions (X-Session-Id); nothing else about the visitor is kept."""
from fastapi import APIRouter, Request

from ..services import counters
from ..services.access import is_admin

router = APIRouter(tags=["visits"])


@router.post("/api/visit", status_code=204)
def visit(request: Request) -> None:
    if is_admin():
        return
    addr = counters.client_addr(request.headers, request.client.host if request.client else None)
    counters.record_visit(addr, request.headers.get("x-user-id"), request.headers.get("x-session-id"))
