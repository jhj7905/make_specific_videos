"""제작 대기열 — 제출된 주문을 한 번에 하나씩 자동으로 만든다.

서비스 모델: 고객이 사진과 문구를 올리고 제출하면 사람 손 없이 영상이
나온다. 운영자가 끼는 건 렌더가 실패했을 때뿐이다.

웹 프로세스 안의 스레드 하나가 DB 를 보고 'submitted' 주문을 꺼내,
운영자 명령(web.admin render → publish)을 별도 프로세스로 돌린다.
  · 한 번에 하나만 — 동시에 여러 개를 돌리면 CPU/GPU 가 버티지 못한다
  · 별도 프로세스 — 렌더가 몇 분 걸려도 웹은 계속 응답하고, 렌더가 죽어도
    웹은 죽지 않는다
  · 서버가 렌더 도중 꺼졌으면 그 주문은 'producing' 에 남는다. 다시 켤 때
    줄에 되돌려 이어서 만든다

uvicorn 을 --workers 2 이상으로 띄우면 대기열 스레드도 여러 개가 된다.
꺼내기(claim)를 원자적으로 해두어 같은 주문을 두 번 만들지는 않지만,
렌더가 동시에 돌게 되므로 워커는 1 로 둔다.
"""
from __future__ import annotations
import subprocess, sys, threading
from pathlib import Path

from web import db, orders

ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 2.0
_stop = threading.Event()
_thread: threading.Thread | None = None


def _claim() -> str | None:
    """가장 먼저 제출된 주문 하나를 '제작 중' 으로 바꾸며 가져온다."""
    with db.conn() as c:
        row = c.execute("""SELECT id, code FROM orders WHERE status='submitted'
                           ORDER BY submitted_at, id LIMIT 1""").fetchone()
        if not row:
            return None
        cur = c.execute("""UPDATE orders SET status='producing', updated_at=?
                           WHERE id=? AND status='submitted'""", (db.now(), row["id"]))
        return row["code"] if cur.rowcount == 1 else None


def _produce(code: str) -> bool:
    d = orders.order_dir(code)
    d.mkdir(parents=True, exist_ok=True)
    with (d / "auto.log").open("ab") as log:
        log.write(f"\n===== {db.now()} 제작 시작 =====\n".encode())
        log.flush()
        for step in ("render", "publish"):
            r = subprocess.run([sys.executable, "-m", "web.admin", step, code],
                               cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                log.write(f"===== {step} 실패 (exit {r.returncode}) =====\n".encode())
                return False
    return True


def _loop() -> None:
    with db.conn() as c:
        n = c.execute("UPDATE orders SET status='submitted' WHERE status='producing'").rowcount
    if n:
        print(f"[worker] 제작 도중 멈췄던 주문 {n}건을 다시 줄 세웠습니다")
    while not _stop.is_set():
        try:
            code = _claim()
        except Exception as e:
            print(f"[worker] 대기열 조회 실패: {e}")
            _stop.wait(POLL_SECONDS * 5)
            continue
        if not code:
            _stop.wait(POLL_SECONDS)
            continue
        print(f"[worker] {code} 제작 시작")
        ok = False
        try:
            ok = _produce(code)
        except Exception as e:
            print(f"[worker] {code} 예외: {e}")
        if not ok:
            o = orders.get(code, None)
            if o and o["status"] == "producing":
                orders.set_status(o, "failed")
            print(f"[worker] {code} 실패 — storage/web/orders/{code}/auto.log")
        else:
            print(f"[worker] {code} 완료")


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="render-queue", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
