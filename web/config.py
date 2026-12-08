"""웹 설정 — 전부 환경변수에서 읽는다.

비밀값은 코드에 두지 않는다. .env.example 을 복사해 .env 로 쓰고,
.env 는 커밋하지 않는다.
"""
from __future__ import annotations
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MV_WEB_DATA", ROOT / "storage" / "web"))
DB_PATH = DATA_DIR / "app.db"

# 세션 쿠키 서명 키. 운영에서는 반드시 지정한다 — 미지정이면 프로세스를
# 재시작할 때마다 모든 세션이 끊긴다.
SECRET_KEY = os.environ.get("MV_WEB_SECRET", "")
BASE_URL = os.environ.get("MV_WEB_BASE_URL", "http://localhost:8000").rstrip("/")

# https 로 서비스할 때 1. 로컬 http 개발에서는 0 이어야 쿠키가 전달된다.
COOKIE_SECURE = os.environ.get("MV_WEB_COOKIE_SECURE", "0") == "1"
SESSION_DAYS = int(os.environ.get("MV_WEB_SESSION_DAYS", "14"))

# 실제 OAuth 키 없이 로그인 흐름을 돌려보기 위한 목 제공자. 운영에서는 끈다.
DEV_MOCK = os.environ.get("MV_WEB_DEV_MOCK", "0") == "1"


def oauth_creds(provider: str) -> tuple[str, str]:
    p = provider.upper()
    return (os.environ.get(f"MV_{p}_CLIENT_ID", ""),
            os.environ.get(f"MV_{p}_CLIENT_SECRET", ""))
