"""Operator console: one static shell at every /ui route plus a few allowlisted static files.
The server holds no data and no key; the browser fetches everything with the admin key the
operator types in, which stays in that tab's memory."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import config

router = APIRouter(include_in_schema=False)

_DIR = Path(__file__).with_name("ui_static")
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}
_STATIC = {
    "ui.css": "text/css; charset=utf-8",
    "ui-content.css": "text/css; charset=utf-8",
    "ui-motion.css": "text/css; charset=utf-8",
    "theme.js": "text/javascript; charset=utf-8",
    "core.js": "text/javascript; charset=utf-8",
    "console.js": "text/javascript; charset=utf-8",
    "detail.js": "text/javascript; charset=utf-8",
    "admin.js": "text/javascript; charset=utf-8",
}


def _shell() -> HTMLResponse:
    response = HTMLResponse((_DIR / "shell.html").read_text(encoding="utf-8"), headers=_HEADERS)
    if config.DEMO_MODE:
        # Lazy import: app.main imports this module, so a top-level import would be circular.
        from app.main import DEMO_COOKIE, demo_token

        response.set_cookie(
            DEMO_COOKIE, demo_token(), max_age=43200, path="/",
            httponly=True, samesite="lax", secure=True,
        )
    return response


@router.get("/ui")
def ui() -> HTMLResponse:
    return _shell()


@router.get("/ui/policies")
def ui_policies() -> HTMLResponse:
    return _shell()


@router.get("/ui/agents")
def ui_agents() -> HTMLResponse:
    return _shell()


@router.get("/ui/actions/{item_id}")
def ui_action(item_id: str) -> HTMLResponse:
    return _shell()


@router.get("/ui/receipts/{item_id}")
def ui_receipt(item_id: str) -> HTMLResponse:
    return _shell()


@router.get("/ui/static/{name}")
def ui_static(name: str) -> Response:
    media_type = _STATIC.get(name)
    path = _DIR / name
    if media_type is None or not path.is_file():
        return Response("not found", status_code=404, media_type="text/plain", headers=_HEADERS)
    return Response(path.read_bytes(), media_type=media_type, headers=_HEADERS)


@router.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/ui")
