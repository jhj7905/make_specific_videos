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


# ── 주문 ──────────────────────────────────────────────────────────────────
ORDERS_DIR = DATA_DIR / "orders"
JOBS_DIR = ROOT / "jobs" / "orders"

# 고객에게 보여줄 템플릿. 음원 라이선스가 정리된 것만 올린다.
TEMPLATES = [t.strip() for t in os.environ.get(
    "MV_WEB_TEMPLATES", "scrapbook_love_02,scrapbook_love_01").split(",") if t.strip()]

# 미리보기를 보고 고객이 직접 고쳐 다시 만들 수 있는 횟수. 한 번 다시 만들
# 때마다 렌더가 한 번 돈다(바뀐 장면만 다시 만들어 1분 안팎).
MAX_REVISIONS = int(os.environ.get("MV_WEB_REVISIONS", "2"))
MAX_PHOTO_BYTES = int(os.environ.get("MV_WEB_MAX_PHOTO_MB", "30")) * 1024 * 1024
# 한 번의 업로드 요청 상한. 여러 번 나눠 올릴 수 있다.
MAX_UPLOAD_BYTES = int(os.environ.get("MV_WEB_MAX_UPLOAD_MB", "200")) * 1024 * 1024
MAX_PIXELS = 120_000_000          # 압축 폭탄 방지

# 자동 제작. 1(기본)이면 제출된 주문을 대기열이 순서대로 render → publish 한다.
# 0 이면 운영자가 ./admin.sh render · publish 로 직접 만든다.
AUTO_PRODUCE = os.environ.get("MV_WEB_AUTO_PRODUCE", "1") == "1"
