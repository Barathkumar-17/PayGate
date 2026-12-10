"""Operator UI: one static page at /ui. It holds no data and no key; the browser fetches
everything with the admin key the operator types in, which stays in that tab's memory."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter(include_in_schema=False)

_PAGE = Path(__file__).with_name("ui.html").read_text(encoding="utf-8")
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


@router.get("/ui")
def ui() -> HTMLResponse:
    return HTMLResponse(_PAGE, headers=_HEADERS)


@router.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/ui")
