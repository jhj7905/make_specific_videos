"""주문제작 영상 서비스 — 웹 진입점 (랜딩 · 로그인).

주문·보관함 라우트는 web/routes.py, 운영자 명령은 web/admin.py 에 있다.
제작 모델은 '주문제작' 이므로 고객은 자료를 올리고 완성본을 받아갈 뿐
렌더를 직접 돌리지 않는다.

  uvicorn web.app:app --reload
"""
from __future__ import annotations
from pathlib import Path

from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from web import config, db, oauth, session, worker
from web.deps import BASE, current_user, page
from web.routes import router as order_router


@asynccontextmanager
async def lifespan(_app):
    db.init()
    if not config.SECRET_KEY:
        print("[warn] MV_WEB_SECRET 미설정 — 재시작하면 모든 세션이 끊깁니다")
    if config.DEV_MOCK:
        print("[warn] 목 로그인이 켜져 있습니다 (MV_WEB_DEV_MOCK=1). 운영에서는 끄세요")
    if config.AUTO_PRODUCE:
        worker.start()
        print("[info] 자동 제작 대기열 시작 (MV_WEB_AUTO_PRODUCE=0 으로 끌 수 있습니다)")
    yield
    worker.stop()


app = FastAPI(title="영상 주문제작", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.include_router(order_router)


# ── 화면 ──────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    from web import orders
    return page(request, "index.html", cards=orders.offered_templates())


# 오류는 ASCII 코드로만 넘긴다. HTTP 헤더는 latin-1 만 담을 수 있어서
# Location 에 한글을 그대로 넣으면 인코딩에서 500 으로 죽는다.
ERRORS = {
    "cancelled": "로그인이 취소되었습니다.",
    "expired":   "로그인 요청이 만료되었습니다. 다시 시도해 주세요.",
    "state":     "보안 검증에 실패했습니다. 다시 시도해 주세요.",
    "provider":  "지원하지 않는 로그인 수단입니다.",
    "failed":    "로그인 처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.",
}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", error: str | None = None):
    if current_user(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    return page(request, "login.html", providers=oauth.enabled(),
                next_url=_safe_next(next), error=ERRORS.get(error or ""))


@app.get("/logout")
def logout(request: Request):
    resp = RedirectResponse("/", status_code=303)
    session.logout(resp)
    return resp


@app.get("/me")
def me(request: Request):
    u = current_user(request)
    if not u:
        return JSONResponse({"error": "로그인이 필요합니다"}, status_code=401)
    return {"id": u["id"], "provider": u["provider"],
            "nickname": u["nickname"], "email": u["email"]}


# ── OAuth ────────────────────────────────────────────────────────────────
def _safe_next(v: str | None) -> str:
    """오픈 리다이렉트 방지 — 사이트 내부 경로만 허용한다."""
    if not v or not v.startswith("/") or v.startswith("//"):
        return "/"
    return v


@app.get("/auth/{provider}")
def auth_start(provider: str, request: Request, next: str = "/"):
    p = oauth.get(provider)
    if p is None:
        return RedirectResponse("/login?error=provider",
                                status_code=303)
    verifier = oauth.make_verifier()
    resp = RedirectResponse("/", status_code=303)
    state = session.issue_state(resp, provider, verifier, _safe_next(next))
    resp.headers["location"] = oauth.authorize_url(p, state, verifier)
    return resp


@app.get("/auth/{provider}/callback")
async def auth_callback(provider: str, request: Request,
                        code: str | None = None, state: str | None = None,
                        error: str | None = None):
    resp = RedirectResponse("/login", status_code=303)
    saved = session.take_state(request, resp)

    if error:                      # 사용자가 동의 화면에서 취소한 경우 등
        resp.headers["location"] = "/login?error=cancelled"
        return resp
    if not code or not state or not saved:
        resp.headers["location"] = "/login?error=expired"
        return resp
    if saved.get("s") != state or saved.get("p") != provider:
        # state 불일치 = CSRF 또는 세션 혼선. 조용히 넘기지 않는다.
        resp.headers["location"] = "/login?error=state"
        return resp

    p = oauth.get(provider)
    if p is None:
        resp.headers["location"] = "/login?error=provider"
        return resp

    try:
        token = await oauth.exchange(p, code, state, saved.get("v", ""))
        uid, nick, email = await oauth.fetch_profile(p, token)
    except Exception as e:
        print(f"[oauth] {provider} 실패: {e}")     # 토큰은 로그에 남지 않는다
        resp.headers["location"] = "/login?error=failed"
        return resp

    user = db.upsert_user(provider, uid, nick, email)
    resp.headers["location"] = _safe_next(saved.get("n"))
    session.login(resp, user["id"])
    return resp


# ── 개발용 목 제공자 ──────────────────────────────────────────────────────
# 실제 카카오/네이버/구글 키 없이 로그인 흐름 전체를 돌려보기 위한 것.
# MV_WEB_DEV_MOCK=1 일 때만 열린다.
_mock_codes: dict[str, dict] = {}


@app.get("/_mock/authorize", response_class=HTMLResponse)
def mock_authorize(request: Request, state: str = "", redirect_uri: str = ""):
    if not config.DEV_MOCK:
        return HTMLResponse("not found", status_code=404)
    return page(request, "mock.html", state=state, redirect_uri=redirect_uri)


@app.post("/_mock/approve")
def mock_approve(state: str = Form(...), redirect_uri: str = Form(...),
                 nickname: str = Form("테스트"), email: str = Form("test@example.com"),
                 uid: str = Form("mock-1")):
    if not config.DEV_MOCK:
        return HTMLResponse("not found", status_code=404)
    import secrets as _s
    code = _s.token_urlsafe(16)
    _mock_codes[code] = {"id": uid, "nickname": nickname, "email": email}
    return RedirectResponse(f"{redirect_uri}?code={code}&state={state}",
                            status_code=303)


@app.post("/_mock/token")
async def mock_token(request: Request):
    if not config.DEV_MOCK:
        return JSONResponse({"error": "not found"}, status_code=404)
    form = await request.form()
    code = form.get("code", "")
    if code not in _mock_codes:
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    return {"access_token": f"mock.{code}", "token_type": "bearer"}


@app.get("/_mock/userinfo")
def mock_userinfo(request: Request):
    if not config.DEV_MOCK:
        return JSONResponse({"error": "not found"}, status_code=404)
    auth = request.headers.get("authorization", "")
    code = auth.removeprefix("Bearer ").removeprefix("mock.")
    prof = _mock_codes.get(code)
    if not prof:
        return JSONResponse({"error": "invalid_token"}, status_code=401)
    return prof
