"""운영자 명령 — 주문을 렌더하고, 확인한 것만 고객 보관함에 올린다.

웹에는 운영자 화면을 두지 않았다. 관리자 로그인을 만들면 그게 곧 가장
위험한 문이 되는데, 혼자 운영하는 동안은 서버에서 치는 명령으로 충분하다.

  ./admin.sh list                 # 처리할 주문
  ./admin.sh show   MXXXXXXXX     # 문구 · 사진 · 수정 요청
  ./admin.sh render MXXXXXXXX     # 검증 → 렌더 (바뀐 씬만)
  (결과물을 직접 재생해 확인한다)
  ./admin.sh publish MXXXXXXXX    # 납품 게이트 통과 시 보관함에 올림
  ./admin.sh purge --days 30      # 완료 후 오래된 고객 사진 파기
"""
from __future__ import annotations
import argparse, json, shutil, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config as engine_config
from engine import preflight
from engine.render import render_job
from engine.spec import Job, load_template
from web import db, orders

TODO = ("submitted", "producing", "revision", "failed")


def _order(code: str) -> dict:
    o = orders.get(code.strip().upper(), None)
    if not o:
        sys.exit(f"✖ 주문이 없습니다: {code}")
    return o


def _render_state(code: str) -> Path:
    return orders.order_dir(code) / "render.json"


def cmd_list(a) -> None:
    rows = orders.list_all(a.status)
    if not a.all and not a.status:
        rows = [o for o in rows if o["status"] in TODO + ("preview",)]
    if not rows:
        print("처리할 주문이 없습니다.")
        return
    for o in rows:
        n = len(orders.photos(o))
        mark = "▶" if o["status"] in TODO else " "
        if o["status"] == "failed":
            mark = "✖"
        print(f"{mark} {o['code']}  {o['status_label']:<8} {o['template']:<20} "
              f"사진 {n:>2}장  스토어 {o['store_order_no'] or '-':<18} "
              f"{(o['submitted_at'] or o['created_at'])[:16]}")
    print("\n▶ = 지금 할 일.  render → (직접 확인) → publish")
    print("✖ = 자동 제작 실패. storage/web/orders/<코드>/auto.log 확인 후 retry")


def cmd_show(a) -> None:
    o = _order(a.code)
    user = db.get_user(o["user_id"]) or {}
    print(f"주문 {o['code']} · {o['status_label']} · {o['template']}")
    print(f"고객  {user.get('nickname') or '-'} <{user.get('email') or '-'}> "
          f"({user.get('provider')})")
    print(f"스토어 주문번호  {o['store_order_no'] or '-'}   ← 결제 대조")
    print(f"job   {orders.job_path(o['code'])}")
    print("\n[문구]")
    for k, v in o["texts"].items():
        print(f"  {k:<10} {v!r}")
    print(f"\n[사진] {len(orders.photos(o))}장")
    for p in orders.photos(o):
        print(f"  {p['pos']:>2}. {p['width']}x{p['height']}  {p['orig_name']}")
    if o["revision_note"]:
        print(f"\n[수정 요청 · {o['revisions_used']}회차]\n{o['revision_note']}")
        print("\n→ job 파일을 고친 뒤 render, 확인 후 publish 하세요.")


def cmd_render(a) -> None:
    o = _order(a.code)
    if o["status"] in ("draft", "done"):
        sys.exit(f"✖ '{o['status_label']}' 상태의 주문은 렌더하지 않습니다.")
    jp = orders.job_path(o["code"])
    if not jp.exists():
        sys.exit(f"✖ job 파일이 없습니다: {jp}")
    job = Job.load(jp)
    tpl = load_template(job.template)
    findings = preflight.run(tpl, job)
    print(preflight.report(tpl, job, findings))
    if preflight.summarize(findings)["error"]:
        sys.exit("✖ ERROR 가 있어 렌더하지 않았습니다.")

    # 렌더가 몇 분 걸리므로 시작할 때 바꿔야 고객 화면에 '제작 중' 이 보인다
    if o["status"] == "submitted":
        orders.set_status(o, "producing")
    res = render_job(job, force=a.force)
    orders.order_dir(o["code"]).mkdir(parents=True, exist_ok=True)
    _render_state(o["code"]).write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n마스터  {res['master']}\n프리뷰  {res.get('preview', '-')}")
    print(f"\n직접 재생해 확인한 뒤:  ./admin.sh publish {o['code']}")


def cmd_retry(a) -> None:
    """실패한 주문을 대기열에 다시 넣는다 (원인을 고친 뒤)."""
    o = _order(a.code)
    if o["status"] not in ("failed", "producing"):
        sys.exit(f"✖ '{o['status_label']}' 상태는 다시 넣을 수 없습니다.")
    orders.set_status(o, "submitted")
    print(f"✔ {o['code']} 를 대기열에 다시 넣었습니다. 웹 서버가 이어서 만듭니다.")


def cmd_publish(a) -> None:
    o = _order(a.code)
    if o["status"] in ("draft", "submitted", "done"):
        sys.exit(f"✖ '{o['status_label']}' 상태에서는 발행할 수 없습니다. 먼저 render 하세요.")
    rs = _render_state(o["code"])
    if not rs.exists():
        sys.exit("✖ 렌더 기록이 없습니다. 먼저 render 하세요.")
    res = json.loads(rs.read_text(encoding="utf-8"))
    master, preview = Path(res["master"]), Path(res.get("preview") or "")
    if not master.is_file() or not preview.is_file():
        sys.exit("✖ 렌더 결과 파일이 없습니다. 다시 render 하세요.")

    jp = orders.job_path(o["code"])
    if jp.stat().st_mtime > rs.stat().st_mtime:
        sys.exit("✖ 렌더한 뒤에 job 파일이 바뀌었습니다. 고친 내용이 영상에 없습니다 — "
                 "다시 render 하세요.")

    # 납품 게이트. 음원 라이선스까지 ERROR 로 본다.
    job = Job.load(jp)
    tpl = load_template(job.template)
    findings = preflight.run(tpl, job, sale=True)
    errs = [f for f in findings if f.level == "error"]
    if errs and not a.force:
        print(preflight.report(tpl, job, findings))
        sys.exit("✖ 납품 기준을 통과하지 못했습니다. (--force 로 무시할 수 있지만 권하지 않습니다)")

    out = orders.deliver_dir(o["code"])
    out.mkdir(parents=True, exist_ok=True)
    for src, name in ((preview, "preview.mp4"), (master, "final.mp4")):
        tmp = out / f".{name}.part"
        shutil.copyfile(src, tmp)
        tmp.replace(out / name)          # 고객이 반쯤 복사된 파일을 받지 않게
    orders.set_status(o, "preview", published_at=db.now())
    print(f"✔ {o['code']} 보관함에 올렸습니다 (미리보기 공개, 최종본은 고객 확정 후 공개).")


def cmd_purge(a) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=a.days)
    victims = [o for o in orders.list_all("done")
               if o["confirmed_at"] and
               datetime.fromisoformat(o["confirmed_at"]) < cutoff
               and orders.photos_dir(o["code"]).exists()]
    if not victims:
        print(f"확정 후 {a.days}일이 지난 주문의 사진이 없습니다.")
        return
    for o in victims:
        code = o["code"]
        targets = [orders.photos_dir(code), orders.job_path(code),
                   *engine_config.WORK_DIR.glob(f"{code}_*"),
                   *engine_config.OUTPUT_DIR.glob(f"{code}_*")]
        print(f"{'삭제' if a.yes else '대상'}  {code}  확정 {o['confirmed_at'][:10]}")
        if not a.yes:
            continue
        for t in targets:
            if t.is_dir():
                shutil.rmtree(t, ignore_errors=True)
            else:
                t.unlink(missing_ok=True)
        with db.conn() as c:
            c.execute("DELETE FROM photos WHERE order_id=?", (o["id"],))
    if not a.yes:
        print("\n실제로 지우려면 --yes 를 붙이세요. 완성본(보관함)은 지우지 않습니다.")


def main() -> None:
    db.init()
    p = argparse.ArgumentParser(prog="admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list", help="처리할 주문")
    s.add_argument("--status"); s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("show", help="주문 상세"); s.add_argument("code")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("render", help="검증 후 렌더"); s.add_argument("code")
    s.add_argument("--force", action="store_true", help="씬 캐시 무시")
    s.set_defaults(fn=cmd_render)
    s = sub.add_parser("retry", help="실패한 주문을 자동 제작 대기열에 다시 넣기")
    s.add_argument("code"); s.set_defaults(fn=cmd_retry)
    s = sub.add_parser("publish", help="보관함에 올리기"); s.add_argument("code")
    s.add_argument("--force", action="store_true", help="납품 게이트 무시")
    s.set_defaults(fn=cmd_publish)
    s = sub.add_parser("purge", help="오래된 고객 사진 파기")
    s.add_argument("--days", type=int, default=30); s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_purge)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
