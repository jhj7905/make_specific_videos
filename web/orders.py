"""주문 — 저장, 사진, 검증, job.json 생성.

제작 모델은 주문제작이다. 고객은 자료를 올리고 완성본을 받아갈 뿐
렌더를 직접 돌리지 않는다. 여기서 만든 job.json 을 운영자가 CLI 로
렌더하고(web/admin.py), 눈으로 확인한 것만 보관함에 올린다.

상태 흐름
  draft → submitted → producing → preview ⇄ revision → done
"""
from __future__ import annotations
import json, re, secrets, shutil
from pathlib import Path

from PIL import Image, ImageOps

from engine import preflight
from engine.spec import Job, Template, load_template
from web import config, db

STATUS = {
    "draft":     "작성 중",
    "submitted": "접수됨",
    "producing": "제작 중",
    "preview":   "미리보기 도착",
    "revision":  "수정 반영 중",
    "done":      "완료",
}
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "MPO": ".jpg"}
Image.MAX_IMAGE_PIXELS = config.MAX_PIXELS


class OrderError(Exception):
    """고객에게 그대로 보여줘도 되는 오류."""


# ── 경로 ──────────────────────────────────────────────────────────────────
def order_dir(code: str) -> Path:
    return config.ORDERS_DIR / code


def photos_dir(code: str) -> Path:
    return order_dir(code) / "photos"


def deliver_dir(code: str) -> Path:
    return order_dir(code) / "deliver"


def job_path(code: str) -> Path:
    return config.JOBS_DIR / f"{code}.json"


def auto_state(code: str) -> str | None:
    """자동 제작(MV_WEB_AUTO_PRODUCE)이 이 주문에 실제로 걸렸는지.

    None    자동 제작이 걸린 적 없음 (자동 모드 전에 제출된 주문 포함)
    running 돌고 있거나 끝남
    failed  기록에 실패가 남음

    서버 설정만 보고 '제작을 시작했습니다' 를 띄우면, 자동 모드를 켜기 전에
    제출된 주문은 아무 일도 없는 화면에서 끝없이 기다리게 된다.
    """
    log = order_dir(code) / "auto.log"
    if not log.exists():
        return None
    tail = log.read_bytes()[-4000:].decode("utf-8", "replace")
    if "✖" in tail or "Traceback" in tail:
        return "failed"
    return "running"


def deliverable(code: str, kind: str) -> Path | None:
    p = deliver_dir(code) / {"preview": "preview.mp4", "final": "final.mp4"}[kind]
    return p if p.exists() else None


# ── 템플릿 ────────────────────────────────────────────────────────────────
def template_card(tid: str) -> dict | None:
    try:
        t = load_template(tid)
    except Exception:
        return None
    imgs = [i for i in t.inputs if i.type == "image"]
    return {
        "id": t.id, "name": t.name,
        "seconds": int(round(t.total_duration)),
        "photos_min": sum(1 for i in imgs if i.required),
        "photos_max": len(imgs),
        "texts": sum(1 for i in t.inputs if i.type == "text"),
        "landscape": t.is_landscape,
    }


def offered_templates() -> list[dict]:
    return [c for c in (template_card(t) for t in config.TEMPLATES) if c]


def text_specs(tpl: Template) -> list:
    return [i for i in tpl.inputs if i.type == "text"]


def photo_slots(tpl: Template) -> list:
    return [i for i in tpl.inputs if i.type == "image"]


# ── 주문 ──────────────────────────────────────────────────────────────────
def _new_code() -> str:
    # 헷갈리는 글자(0/O, 1/I)를 뺀 8자. 주소와 파일명에 그대로 쓴다.
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return "M" + "".join(secrets.choice(alphabet) for _ in range(8))


def create(user_id: int, template: str) -> dict:
    if template not in config.TEMPLATES or template_card(template) is None:
        raise OrderError("선택할 수 없는 템플릿입니다.")
    with db.conn() as c:
        code = _new_code()
        c.execute("""INSERT INTO orders (code, user_id, template, created_at, updated_at)
                     VALUES (?,?,?,?,?)""",
                  (code, user_id, template, db.now(), db.now()))
    return get(code, user_id)


def get(code: str, user_id: int | None) -> dict | None:
    """user_id 를 주면 그 사람의 주문일 때만 돌려준다. None 은 운영자 전용."""
    with db.conn() as c:
        if user_id is None:
            row = c.execute("SELECT * FROM orders WHERE code=?", (code,)).fetchone()
        else:
            row = c.execute("SELECT * FROM orders WHERE code=? AND user_id=?",
                            (code, user_id)).fetchone()
    if not row:
        return None
    o = dict(row)
    o["texts"] = json.loads(o.pop("texts_json") or "{}")
    o["status_label"] = STATUS.get(o["status"], o["status"])
    return o


def list_for_user(user_id: int) -> list[dict]:
    with db.conn() as c:
        rows = c.execute("SELECT code FROM orders WHERE user_id=? ORDER BY id DESC",
                         (user_id,)).fetchall()
    return [get(r["code"], user_id) for r in rows]


def list_all(status: str | None = None) -> list[dict]:
    with db.conn() as c:
        if status:
            rows = c.execute("SELECT code FROM orders WHERE status=? ORDER BY id",
                             (status,)).fetchall()
        else:
            rows = c.execute("SELECT code FROM orders ORDER BY id").fetchall()
    return [get(r["code"], None) for r in rows]


def _touch(c, order_id: int, **fields) -> None:
    fields["updated_at"] = db.now()
    sets = ", ".join(f"{k}=?" for k in fields)
    c.execute(f"UPDATE orders SET {sets} WHERE id=?", (*fields.values(), order_id))


def set_status(order: dict, status: str, **extra) -> None:
    with db.conn() as c:
        _touch(c, order["id"], status=status, **extra)


def _require_draft(order: dict) -> None:
    if order["status"] != "draft":
        raise OrderError("이미 접수된 주문은 고칠 수 없습니다. 수정 요청을 이용해 주세요.")


def clean_text(v: str) -> str:
    v = (v or "").replace("\r\n", "\n").replace("\r", "\n").replace("\\n", "\n")
    v = re.sub(r"[ \t]+\n", "\n", v)
    v = re.sub(r"\n{3,}", "\n\n", v)
    return v.strip()


def save_texts(order: dict, form: dict, store_order_no: str) -> list[str]:
    """문구를 저장한다. 길이를 넘긴 항목의 안내 문구를 돌려준다(저장은 한다)."""
    _require_draft(order)
    tpl = load_template(order["template"])
    texts, notes = {}, []
    for spec in text_specs(tpl):
        v = clean_text(str(form.get(f"t_{spec.id}", "")))
        if len(v) > spec.max_len:
            notes.append(f"'{spec.guide or spec.id}' 은(는) {spec.max_len}자까지입니다 "
                         f"(지금 {len(v)}자).")
        if v:
            texts[spec.id] = v
    no = re.sub(r"\s+", "", store_order_no or "")[:40]
    with db.conn() as c:
        _touch(c, order["id"], texts_json=json.dumps(texts, ensure_ascii=False),
               store_order_no=no)
    return notes


def delete_draft(order: dict) -> None:
    _require_draft(order)
    with db.conn() as c:
        c.execute("DELETE FROM photos WHERE order_id=?", (order["id"],))
        c.execute("DELETE FROM orders WHERE id=?", (order["id"],))
    shutil.rmtree(order_dir(order["code"]), ignore_errors=True)


# ── 사진 ──────────────────────────────────────────────────────────────────
def photos(order: dict) -> list[dict]:
    with db.conn() as c:
        rows = c.execute("SELECT * FROM photos WHERE order_id=? ORDER BY pos",
                         (order["id"],)).fetchall()
    return [dict(r) for r in rows]


def photo_file(order: dict, photo_id: int) -> Path | None:
    with db.conn() as c:
        row = c.execute("SELECT stored FROM photos WHERE id=? AND order_id=?",
                        (photo_id, order["id"])).fetchone()
    if not row:
        return None
    p = photos_dir(order["code"]) / row["stored"]
    return p if p.exists() else None


def add_photo(order: dict, tmp: Path, orig_name: str) -> dict:
    """업로드된 임시 파일을 검증해 주문에 붙인다.

    확장자와 고객이 보낸 파일명은 믿지 않는다. Pillow 가 실제로 디코딩한
    형식으로 판정하고, 저장 파일명은 서버가 짓는다.
    """
    _require_draft(order)
    tpl = load_template(order["template"])
    cap = len(photo_slots(tpl))
    if len(photos(order)) >= cap:
        raise OrderError(f"사진은 {cap}장까지 올릴 수 있습니다.")

    try:
        with Image.open(tmp) as im:
            fmt = im.format
            im.verify()                       # 깨진 파일·위장 파일을 거른다
        with Image.open(tmp) as im:           # verify 뒤에는 다시 열어야 한다
            w, h = ImageOps.exif_transpose(im).size
    except Exception:
        raise OrderError(f"'{orig_name[:40]}' 은(는) 이미지로 읽을 수 없습니다.")
    if fmt not in FORMATS:
        raise OrderError(f"'{orig_name[:40]}': JPG · PNG · WEBP 만 올릴 수 있습니다.")

    stored = f"{secrets.token_hex(8)}{FORMATS[fmt]}"
    dest = photos_dir(order["code"])
    dest.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp), dest / stored)
    with db.conn() as c:
        pos = c.execute("SELECT COALESCE(MAX(pos),0)+1 FROM photos WHERE order_id=?",
                        (order["id"],)).fetchone()[0]
        c.execute("""INSERT INTO photos (order_id,pos,stored,orig_name,bytes,width,height,created_at)
                     VALUES (?,?,?,?,?,?,?,?)""",
                  (order["id"], pos, stored, orig_name[:120],
                   (dest / stored).stat().st_size, w, h, db.now()))
        _touch(c, order["id"])
    return {"pos": pos, "width": w, "height": h}


def _renumber(c, order_id: int) -> None:
    rows = c.execute("SELECT id FROM photos WHERE order_id=? ORDER BY pos, id",
                     (order_id,)).fetchall()
    for i, r in enumerate(rows, 1):
        c.execute("UPDATE photos SET pos=? WHERE id=?", (i, r["id"]))


def remove_photo(order: dict, photo_id: int) -> None:
    _require_draft(order)
    f = photo_file(order, photo_id)
    with db.conn() as c:
        c.execute("DELETE FROM photos WHERE id=? AND order_id=?", (photo_id, order["id"]))
        _renumber(c, order["id"])
        _touch(c, order["id"])
    if f:
        f.unlink(missing_ok=True)


def move_photo(order: dict, photo_id: int, delta: int) -> None:
    _require_draft(order)
    with db.conn() as c:
        rows = [r["id"] for r in c.execute(
            "SELECT id FROM photos WHERE order_id=? ORDER BY pos", (order["id"],))]
        if photo_id not in rows:
            return
        i = rows.index(photo_id)
        j = max(0, min(len(rows) - 1, i + delta))
        rows.insert(j, rows.pop(i))
        for n, pid in enumerate(rows, 1):
            c.execute("UPDATE photos SET pos=? WHERE id=?", (n, pid))
        _touch(c, order["id"])


# ── 검증 · job ────────────────────────────────────────────────────────────
def build_job(order: dict) -> Job:
    tpl = load_template(order["template"])
    inputs = dict(order["texts"])
    base = photos_dir(order["code"])
    for slot, ph in zip(photo_slots(tpl), photos(order)):
        inputs[slot.id] = str(base / ph["stored"])
    return Job(template=order["template"], order_id=order["code"],
               preview=True, inputs=inputs)


def review(order: dict) -> dict:
    """고객에게 보여줄 점검 결과.

    engine.preflight 를 그대로 돌리되, 고객이 조치할 수 없는 항목(음원·폰트·
    얼굴모델)은 빼고 슬롯 이름을 사람 말로 바꾼다. 조치할 수 없는 경고를
    보여주면 고객은 경고 전체를 무시하게 된다.
    """
    tpl = load_template(order["template"])
    slots = photo_slots(tpl)
    need = sum(1 for s in slots if s.required)
    have = len(photos(order))
    guides = {s.id: (s.guide or s.id) for s in tpl.inputs}
    photo_ids = {s.id: n for n, s in enumerate(slots, 1)}

    blockers: list[str] = []
    advice: list[str] = []
    if have < need:
        blockers.append(f"사진이 {need - have}장 더 필요합니다 (최소 {need}장, 지금 {have}장).")
    for spec in text_specs(tpl):
        v = order["texts"].get(spec.id, "")
        if spec.required and not v:
            blockers.append(f"'{guides[spec.id]}' 을(를) 입력해 주세요.")
        if len(v) > spec.max_len:
            blockers.append(f"'{guides[spec.id]}' 이(가) {len(v) - spec.max_len}자 깁니다 "
                            f"({spec.max_len}자까지).")
    # 비워 둔 칸에는 엔진이 템플릿의 예시 문구를 넣는다. 일반 문구는 그래도
    # 되지만 날짜·장소 예시('2026. 09. 12 · 남산 서울타워')가 남의 영상에
    # 그대로 나가면 사고다. 숫자가 든 예시는 직접 쓰게 하고, 나머지는
    # 무엇이 들어가는지 그대로 보여준다.
    defaulted = []
    for spec in text_specs(tpl):
        if order["texts"].get(spec.id) or not spec.default or spec.required:
            continue
        if any(ch.isdigit() for ch in spec.default):
            blockers.append(f"'{guides[spec.id]}' 을(를) 입력해 주세요 "
                            f"(날짜·장소는 예시 문구를 쓸 수 없습니다).")
        else:
            defaulted.append(guides[spec.id])
    if defaulted:
        advice.append(f"비워 둔 {len(defaulted)}곳에는 회색 예시 문구가 그대로 들어갑니다: "
                      + ", ".join(defaulted))
    if not order["store_order_no"]:
        blockers.append("스마트스토어 주문번호를 입력해 주세요.")

    def human(where: str) -> str:
        if where in photo_ids:
            return f"{photo_ids[where]}번 사진"
        if where in guides:
            return guides[where]
        return ""

    for f in preflight.run(tpl, build_job(order), sale=False, check_faces=False):
        if f.where in ("bgm", "font", "face") or f.level == "info":
            continue
        if "필수 입력이 비어" in f.message or "잘립니다" in f.message:
            continue                      # 위에서 사람 말로 이미 안내했다
        label = human(f.where)
        msg = f"{label}: {f.message}" if label else f.message
        (blockers if f.level == "error" else advice).append(msg)

    return {"blockers": blockers, "advice": advice,
            "have": have, "need": need, "cap": len(slots)}


def submit(order: dict) -> None:
    _require_draft(order)
    r = review(order)
    if r["blockers"]:
        raise OrderError("아직 제출할 수 없습니다: " + r["blockers"][0])
    job = build_job(order)
    p = job_path(order["code"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(job.model_dump(exclude_none=True), ensure_ascii=False,
                            indent=2), encoding="utf-8")
    set_status(order, "submitted", submitted_at=db.now())


def request_revision(order: dict, note: str) -> None:
    if order["status"] != "preview":
        raise OrderError("미리보기가 도착한 뒤에 수정을 요청할 수 있습니다.")
    if order["revisions_used"] >= config.MAX_REVISIONS:
        raise OrderError(f"수정은 {config.MAX_REVISIONS}회까지 가능합니다.")
    note = clean_text(note)[:1000]
    if len(note) < 5:
        raise OrderError("어디를 어떻게 바꿀지 적어 주세요.")
    set_status(order, "revision", revision_note=note,
               revisions_used=order["revisions_used"] + 1)


def confirm(order: dict) -> None:
    if order["status"] != "preview":
        raise OrderError("미리보기가 도착한 뒤에 확정할 수 있습니다.")
    if deliverable(order["code"], "final") is None:
        raise OrderError("최종본이 아직 준비되지 않았습니다. 잠시 후 다시 시도해 주세요.")
    set_status(order, "done", confirmed_at=db.now())
