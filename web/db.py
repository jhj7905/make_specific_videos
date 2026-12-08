"""사용자 저장소 — SQLite.

주문제작 단계에서는 사용자 수가 많지 않다. 서버 한 대로 끝나는 동안은
SQLite 로 충분하고, 운영 부담이 없는 쪽이 낫다. 동시 쓰기가 문제가 될
만큼 커지면 그때 옮긴다.
"""
from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from web import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  provider      TEXT NOT NULL,
  provider_uid  TEXT NOT NULL,
  nickname      TEXT,
  email         TEXT,
  created_at    TEXT NOT NULL,
  last_login_at TEXT NOT NULL,
  UNIQUE (provider, provider_uid)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)


def upsert_user(provider: str, uid: str, nickname: str | None,
                email: str | None) -> dict:
    """소셜 계정으로 로그인한 사용자를 만들거나 갱신한다."""
    with conn() as c:
        c.execute(
            """INSERT INTO users (provider, provider_uid, nickname, email,
                                  created_at, last_login_at)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(provider, provider_uid) DO UPDATE SET
                 nickname = COALESCE(excluded.nickname, users.nickname),
                 email    = COALESCE(excluded.email,    users.email),
                 last_login_at = excluded.last_login_at""",
            (provider, uid, nickname, email, _now(), _now()))
        row = c.execute(
            "SELECT * FROM users WHERE provider=? AND provider_uid=?",
            (provider, uid)).fetchone()
        return dict(row)


def get_user(user_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None
