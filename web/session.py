"""서명 쿠키 세션.

세션 본문에는 user_id 만 담는다. 토큰은 쿠키에 넣지 않는다 — 쿠키는
사용자가 들고 다니는 값이라, 새면 그대로 계정 탈취로 이어진다.
"""
from __future__ import annotations
import secrets
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from web import config

SESSION_COOKIE = "mv_session"
STATE_COOKIE = "mv_oauth"

_secret = config.SECRET_KEY or secrets.token_urlsafe(32)
_ser = URLSafeTimedSerializer(_secret, salt="mv.session")
_state_ser = URLSafeTimedSerializer(_secret, salt="mv.oauth-state")


def _set(resp, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(name, value, max_age=max_age, httponly=True,
                    secure=config.COOKIE_SECURE, samesite="lax", path="/")


def login(resp, user_id: int) -> None:
    _set(resp, SESSION_COOKIE, _ser.dumps({"uid": user_id}),
         config.SESSION_DAYS * 86400)


def logout(resp) -> None:
    resp.delete_cookie(SESSION_COOKIE, path="/")


def current_user_id(request) -> int | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return None
    try:
        data = _ser.loads(raw, max_age=config.SESSION_DAYS * 86400)
    except (BadSignature, SignatureExpired):
        return None
    return data.get("uid")


# ── OAuth state (CSRF) ───────────────────────────────────────────────────
def issue_state(resp, provider: str, verifier: str, next_url: str) -> str:
    """state 를 쿠키에 묶어둔다. 콜백에서 이 값과 대조해야 CSRF 를 막는다."""
    state = secrets.token_urlsafe(24)
    _set(resp, STATE_COOKIE,
         _state_ser.dumps({"s": state, "p": provider, "v": verifier,
                           "n": next_url}),
         600)
    return state


def take_state(request, resp) -> dict | None:
    raw = request.cookies.get(STATE_COOKIE)
    resp.delete_cookie(STATE_COOKIE, path="/")   # 한 번 쓰면 버린다
    if not raw:
        return None
    try:
        return _state_ser.loads(raw, max_age=600)
    except (BadSignature, SignatureExpired):
        return None
