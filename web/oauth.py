"""소셜 로그인 — 카카오 · 네이버 · 구글.

엔드포인트는 각 제공자 공식 문서 기준이다. 바뀔 수 있으니 한곳에 모아둔다.
  카카오  https://developers.kakao.com/docs/latest/ko/kakaologin/rest-api
  네이버  https://developers.naver.com/docs/login/api/api.md
  구글    https://accounts.google.com/.well-known/openid-configuration

보안상 지키는 것
  · state 를 쿠키에 묶어 콜백에서 대조한다 (CSRF)
  · 지원하는 제공자에는 PKCE(S256) 를 건다
  · 토큰은 로그에 남기지 않고 쿠키에도 넣지 않는다
"""
from __future__ import annotations
import base64, hashlib, secrets
from dataclasses import dataclass, field
from typing import Callable

import httpx

from web import config


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    authorize_url: str
    token_url: str
    userinfo_url: str
    scope: str = ""
    pkce: bool = False
    # userinfo 응답 → (고유 id, 닉네임, 이메일)
    parse: Callable[[dict], tuple[str, str | None, str | None]] = field(repr=False,
                                                                        default=None)


def _kakao(d: dict):
    acc = d.get("kakao_account") or {}
    prof = acc.get("profile") or {}
    email = acc.get("email") if not acc.get("email_needs_agreement") else None
    return str(d.get("id")), prof.get("nickname"), email


def _naver(d: dict):
    # 네이버는 본문을 response 안에 한 겹 감싼다
    r = d.get("response") or {}
    return str(r.get("id")), r.get("nickname") or r.get("name"), r.get("email")


def _google(d: dict):
    return str(d.get("sub")), d.get("name"), d.get("email")


def _mock(d: dict):
    return str(d.get("id")), d.get("nickname"), d.get("email")


PROVIDERS: dict[str, Provider] = {
    "kakao": Provider(
        "kakao", "카카오로 시작하기",
        "https://kauth.kakao.com/oauth/authorize",
        "https://kauth.kakao.com/oauth/token",
        "https://kapi.kakao.com/v2/user/me",
        scope="profile_nickname,account_email", pkce=True, parse=_kakao),
    "naver": Provider(
        "naver", "네이버로 시작하기",
        "https://nid.naver.com/oauth2.0/authorize",
        "https://nid.naver.com/oauth2.0/token",
        "https://openapi.naver.com/v1/nid/me",
        pkce=False, parse=_naver),       # 네이버는 PKCE 가 문서화돼 있지 않다
    "google": Provider(
        "google", "구글로 시작하기",
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        "https://openidconnect.googleapis.com/v1/userinfo",
        scope="openid email profile", pkce=True, parse=_google),
}

MOCK = Provider(
    "mock", "목 계정으로 시작하기 (개발용)",
    "/_mock/authorize", "/_mock/token", "/_mock/userinfo",
    pkce=False, parse=_mock)


def get(name: str) -> Provider | None:
    """설정된 제공자만 돌려준다.

    클라이언트 ID 가 없는데 내보내면, 주소를 직접 친 사용자가 엉뚱한
    client_id 로 제공자에게 넘어가 그쪽 오류 화면을 보게 된다.
    """
    if name == "mock":
        return MOCK if config.DEV_MOCK else None
    p = PROVIDERS.get(name)
    if p is None or not config.oauth_creds(name)[0]:
        return None
    return p


def enabled() -> list[Provider]:
    """클라이언트 ID 가 설정된 제공자만 로그인 화면에 띄운다."""
    out = [p for n, p in PROVIDERS.items() if config.oauth_creds(n)[0]]
    if config.DEV_MOCK:
        out.append(MOCK)
    return out


def redirect_uri(provider: str) -> str:
    return f"{config.BASE_URL}/auth/{provider}/callback"


def make_verifier() -> str:
    return secrets.token_urlsafe(64)[:96]


def _challenge(verifier: str) -> str:
    d = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(d).decode("ascii").rstrip("=")


def authorize_url(p: Provider, state: str, verifier: str) -> str:
    from urllib.parse import urlencode
    cid, _ = config.oauth_creds(p.name)
    q = {"response_type": "code", "client_id": cid or "mock-client",   # mock 전용 폴백
         "redirect_uri": redirect_uri(p.name), "state": state}
    if p.scope:
        q["scope"] = p.scope
    if p.pkce:
        q["code_challenge"] = _challenge(verifier)
        q["code_challenge_method"] = "S256"
    base = p.authorize_url
    if base.startswith("/"):
        base = config.BASE_URL + base
    return f"{base}?{urlencode(q)}"


async def exchange(p: Provider, code: str, state: str, verifier: str) -> str:
    """인가 코드를 액세스 토큰으로. 실패하면 RuntimeError 를 올린다."""
    cid, secret = config.oauth_creds(p.name)
    data = {"grant_type": "authorization_code", "client_id": cid or "mock-client",
            "code": code, "redirect_uri": redirect_uri(p.name), "state": state}
    if secret:
        data["client_secret"] = secret
    if p.pkce:
        data["code_verifier"] = verifier
    url = p.token_url
    if url.startswith("/"):
        url = config.BASE_URL + url
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(url, data=data,
                         headers={"Accept": "application/json"})
    if r.status_code != 200:
        # 본문에 토큰이 없으므로 그대로 올려도 안전하다
        raise RuntimeError(f"토큰 교환 실패 ({p.name}, HTTP {r.status_code}): "
                           f"{r.text[:200]}")
    tok = r.json().get("access_token")
    if not tok:
        raise RuntimeError(f"토큰 교환 응답에 access_token 이 없습니다 ({p.name})")
    return tok


async def fetch_profile(p: Provider, token: str) -> tuple[str, str | None, str | None]:
    url = p.userinfo_url
    if url.startswith("/"):
        url = config.BASE_URL + url
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(url, headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise RuntimeError(f"프로필 조회 실패 ({p.name}, HTTP {r.status_code})")
    uid, nick, email = p.parse(r.json())
    if not uid or uid == "None":
        raise RuntimeError(f"프로필에 사용자 식별자가 없습니다 ({p.name})")
    return uid, nick, email
