"""라우트가 함께 쓰는 것 — 현재 사용자, 화면 렌더, CSRF, 일회성 알림."""
from __future__ import annotations
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import URLSafeTimedSerializer, BadSignature
from urllib.parse import quote

from web import config, db, session

BASE = Path(__file__).resolve().parent
tpl = Jinja2Templates(directory=str(BASE / "templates"))

_csrf = URLSafeTimedSerializer(session._secret, salt="mv.csrf")
_flash = URLSafeTimedSerializer(session._secret, salt="mv.flash")
FLASH_COOKIE = "mv_flash"


def current_user(request: Request) -> dict | None:
    uid = session.current_user_id(request)
    return db.get_user(uid) if uid else None


def login_redirect(request: Request) -> RedirectResponse:
    nxt = request.url.path if request.method == "GET" else "/vault"
    return RedirectResponse(f"/login?next={quote(nxt)}", status_code=303)


# ── CSRF ─────────────────────────────────────────────────────────────────
# 쿠키가 SameSite=Lax 라 교차 사이트 POST 에는 세션이 실리지 않지만,
# 그것 하나에만 기대지 않는다. 상태를 바꾸는 요청은 전부 토큰을 확인한다.
def csrf_token(user: dict | None) -> str:
    return _csrf.dumps(user["id"]) if user else ""


def csrf_ok(user: dict, token: str | None) -> bool:
    try:
        return _csrf.loads(token or "", max_age=config.SESSION_DAYS * 86400) == user["id"]
    except BadSignature:
        return False


# ── 일회성 알림 ───────────────────────────────────────────────────────────
# 서명한 값은 base64 라 ASCII 다. 쿠키와 헤더에 한글을 그대로 실으면
# latin-1 인코딩에서 죽으므로 문구는 반드시 이 경로로만 넘긴다.
def flash(resp, messages: list[str], kind: str = "ok") -> None:
    if messages:
        resp.set_cookie(FLASH_COOKIE, _flash.dumps({"k": kind, "m": messages[:8]}),
                        max_age=60, httponly=True, secure=config.COOKIE_SECURE,
                        samesite="lax", path="/")


def page(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
    user = ctx.pop("user", None) or current_user(request)
    note = None
    raw = request.cookies.get(FLASH_COOKIE)
    if raw:
        try:
            note = _flash.loads(raw, max_age=60)
        except BadSignature:
            note = None
    resp = tpl.TemplateResponse(
        request, name,
        {"user": user, "csrf": csrf_token(user), "flash": note, **ctx},
        status_code=status_code)
    if raw:
        resp.delete_cookie(FLASH_COOKIE, path="/")
    return resp
