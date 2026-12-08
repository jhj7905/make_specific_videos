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

CREATE TABLE IF NOT EXISTS orders (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  code           TEXT NOT NULL UNIQUE,      -- 주소·파일명에 쓰는 공개 식별자
  user_id        INTEGER NOT NULL REFERENCES users(id),
  template       TEXT NOT NULL,
  store_order_no TEXT NOT NULL DEFAULT '',  -- 스마트스토어 주문번호 (결제 대조용)
  status         TEXT NOT NULL DEFAULT 'draft',
  texts_json     TEXT NOT NULL DEFAULT '{}',
  revision_note  TEXT NOT NULL DEFAULT '',
  revisions_used INTEGER NOT NULL DEFAULT 0,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  submitted_at   TEXT,
  published_at   TEXT,
  confirmed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);

CREATE TABLE IF NOT EXISTS photos (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id   INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  pos        INTEGER NOT NULL,              -- 1부터. photo{pos} 슬롯에 들어간다
  stored     TEXT NOT NULL,                 -- 서버가 지은 파일명
  orig_name  TEXT NOT NULL DEFAULT '',      -- 표시용. 경로에는 절대 쓰지 않는다
  bytes      INTEGER NOT NULL,
  width      INTEGER NOT NULL,
  height     INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_photos_order ON photos(order_id, pos);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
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
            (provider, uid, nickname, email, now(), now()))
        row = c.execute(
            "SELECT * FROM users WHERE provider=? AND provider_uid=?",
            (provider, uid)).fetchone()
        return dict(row)


def get_user(user_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None
