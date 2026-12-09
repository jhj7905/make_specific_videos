"""주문 · 보관함 라우트.

모든 주문 접근은 orders.get(code, user_id) 를 거친다 — 남의 주문은
'없는 주문' 과 똑같이 404 다. 있다/없다를 구분해 주면 주문 코드를
캐낼 단서가 된다.
"""
from __future__ import annotations
import os, secrets, subprocess, sys
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from PIL import Image, ImageOps

from engine.spec import load_template
from web import config, orders
from web.deps import current_user, login_redirect, page, csrf_ok, flash
from web.orders import OrderError

router = APIRouter()


def _to(url: str, messages: list[str] | None = None, kind: str = "ok") -> RedirectResponse:
    resp = RedirectResponse(url, status_code=303)
    flash(resp, messages or [], kind)
    return resp


def _auto_produce(code: str) -> None:
    """테스트용: 운영자 명령(render → publish)을 백그라운드 프로세스로 돌린다.

    웹 프로세스 안에서 렌더하면 그 몇 분 동안 서버가 묶인다. 별도 프로세스로
    떼어 두면 웹은 그대로 응답하고, 실패해도 웹이 죽지 않는다. 출력은 주문
    폴더의 auto.log 에 남는다.
    """
    d = orders.order_dir(code)
    d.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    py = sys.executable
    cmd = (f'"{py}" -m web.admin render {code} && "{py}" -m web.admin publish {code}')
    with (d / "auto.log").open("ab") as log:
        subprocess.Popen(["bash", "-c", cmd], cwd=root, env=dict(os.environ),
                         stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)


def _not_found(request: Request):
    return page(request, "notfound.html", status_code=404)


# ── 주문 만들기 ───────────────────────────────────────────────────────────
@router.get("/order/new")
def order_new(request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    return page(request, "order_new.html", user=user,
                cards=orders.offered_templates())


@router.post("/order")
async def order_create(request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    form = await request.form()
    if not csrf_ok(user, form.get("csrf")):
        return _to("/order/new", ["요청이 만료되었습니다. 다시 시도해 주세요."], "err")
    try:
        o = orders.create(user["id"], str(form.get("template", "")))
    except OrderError as e:
        return _to("/order/new", [str(e)], "err")
    return _to(f"/order/{o['code']}")


# ── 주문 화면 (작성 중이면 편집, 그 뒤로는 진행 상황) ────────────────────
@router.get("/order/{code}")
def order_page(code: str, request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    o = orders.get(code, user["id"])
    if not o:
        return _not_found(request)
    card = orders.template_card(o["template"])
    if o["status"] == "draft":
        tpl = load_template(o["template"])
        return page(request, "order_edit.html", user=user, o=o, card=card,
                    specs=orders.text_specs(tpl), photos=orders.photos(o),
                    review=orders.review(o))
    return page(request, "order_view.html", user=user, o=o, card=card,
                auto=orders.auto_state(code),
                has_preview=orders.deliverable(code, "preview") is not None,
                has_final=orders.deliverable(code, "final") is not None,
                revisions_left=max(0, config.MAX_REVISIONS - o["revisions_used"]))


async def _receive(upload, limit: int) -> Path | None:
    """업로드 한 건을 임시 파일로. 상한을 넘으면 버리고 None."""
    tmp_dir = config.ORDERS_DIR / ".incoming"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / secrets.token_hex(12)
    size = 0
    with tmp.open("wb") as f:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                f.close()
                tmp.unlink(missing_ok=True)
                return None
            f.write(chunk)
    return tmp


@router.post("/order/{code}/update")
async def order_update(code: str, request: Request):
    """작성 화면의 모든 버튼이 여기로 온다.

    문구·사진·순서 버튼이 한 폼 안에 있고, 무슨 버튼을 누르든 문구부터
    저장한다. 사진을 올리다가 써둔 문구가 날아가는 일을 막기 위해서다.
    """
    user = current_user(request)
    if not user:
        return login_redirect(request)
    o = orders.get(code, user["id"])
    if not o:
        return _not_found(request)
    back = f"/order/{code}"

    # 본문을 받기 전에 크기부터 본다. 길이 없는 요청은 받지 않는다 —
    # 그러지 않으면 디스크가 찰 때까지 흘려보낼 수 있다.
    try:
        length = int(request.headers.get("content-length", ""))
    except ValueError:
        return Response("Length Required", status_code=411)
    if length > config.MAX_UPLOAD_BYTES:
        mb = config.MAX_UPLOAD_BYTES // (1024 * 1024)
        return _to(back, [f"한 번에 {mb}MB 까지 올릴 수 있습니다. 나눠서 올려 주세요."], "err")

    form = await request.form(max_files=60, max_fields=200)
    if not csrf_ok(user, form.get("csrf")):
        return _to(back, ["요청이 만료되었습니다. 다시 시도해 주세요."], "err")

    action = str(form.get("action", "save"))
    done: list[str] = []      # 잘 된 일
    notes: list[str] = []     # 고객이 알아야 할 문제
    try:
        notes += orders.save_texts(o, form, str(form.get("store_order_no", "")))
        o = orders.get(code, user["id"])

        if action == "upload":
            added = 0
            for up in form.getlist("photos"):
                if not getattr(up, "filename", None):
                    continue
                tmp = await _receive(up, config.MAX_PHOTO_BYTES)
                if tmp is None:
                    mb = config.MAX_PHOTO_BYTES // (1024 * 1024)
                    notes.append(f"'{up.filename[:40]}' 은(는) {mb}MB 를 넘어 받지 않았습니다.")
                    continue
                try:
                    orders.add_photo(o, tmp, up.filename)
                    added += 1
                except OrderError as e:
                    notes.append(str(e))
                finally:
                    tmp.unlink(missing_ok=True)
            if added:
                done.append(f"사진 {added}장을 올렸습니다.")
        elif action.startswith(("del:", "up:", "down:")):
            verb, _, pid = action.partition(":")
            if pid.isdigit():
                if verb == "del":
                    orders.remove_photo(o, int(pid))
                else:
                    orders.move_photo(o, int(pid), -1 if verb == "up" else 1)
        elif action == "submit":
            orders.submit(o)
            if config.AUTO_PRODUCE:
                _auto_produce(code)
                return _to(back, ["접수되었습니다. 테스트 모드라 바로 제작을 시작합니다 — "
                                  "몇 분 뒤 이 화면에 미리보기가 나타납니다."])
            return _to(back, ["접수되었습니다. 제작을 시작하면 이 화면에 표시됩니다."])
        elif action == "delete":
            orders.delete_draft(o)
            return _to("/vault", ["작성 중이던 주문을 삭제했습니다."])
        elif action == "save":
            done.append("저장했습니다.")
    except OrderError as e:
        return _to(back, [str(e)] + notes, "err")

    return _to(back + ("#photos" if action != "save" else ""),
               done + notes, "err" if notes else "ok")


@router.post("/order/{code}/revise")
async def order_revise(code: str, request: Request):
    return await _customer_action(code, request, "revise")


@router.post("/order/{code}/confirm")
async def order_confirm(code: str, request: Request):
    return await _customer_action(code, request, "confirm")


async def _customer_action(code: str, request: Request, what: str):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    o = orders.get(code, user["id"])
    if not o:
        return _not_found(request)
    form = await request.form()
    back = f"/order/{code}"
    if not csrf_ok(user, form.get("csrf")):
        return _to(back, ["요청이 만료되었습니다. 다시 시도해 주세요."], "err")
    try:
        if what == "revise":
            orders.request_revision(o, str(form.get("note", "")))
            return _to(back, ["수정 요청을 받았습니다. 반영되면 미리보기를 다시 올려드립니다."])
        orders.confirm(o)
        return _to(back, ["확정되었습니다. 최종본을 내려받으실 수 있습니다."])
    except OrderError as e:
        return _to(back, [str(e)], "err")


# ── 파일 ──────────────────────────────────────────────────────────────────
@router.get("/order/{code}/photo/{photo_id}")
def order_photo(code: str, photo_id: int, request: Request):
    """썸네일. 원본은 내보내지 않는다."""
    user = current_user(request)
    o = orders.get(code, user["id"]) if user else None
    src = orders.photo_file(o, photo_id) if o else None
    if not src:
        return Response(status_code=404)
    thumb = src.parent / ".thumbs" / (src.stem + ".jpg")
    if not thumb.exists():
        thumb.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((520, 520))
            im.save(thumb, "JPEG", quality=82)
    return FileResponse(thumb, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})


@router.get("/order/{code}/media/{kind}")
def order_media(code: str, kind: str, request: Request, download: int = 0):
    user = current_user(request)
    o = orders.get(code, user["id"]) if user else None
    if not o or kind not in ("preview", "final"):
        return Response(status_code=404)
    # 최종본은 고객이 확정한 뒤에만 나간다
    allowed = {"preview": ("preview", "revision", "done"), "final": ("done",)}[kind]
    f = orders.deliverable(code, kind) if o["status"] in allowed else None
    if not f:
        return Response(status_code=404)
    name = f"우리의이야기_{code}.mp4" if kind == "final" else f"미리보기_{code}.mp4"
    return FileResponse(
        f, media_type="video/mp4",
        filename=name if download else None,
        headers={"Cache-Control": "private, no-store"})


# ── 보관함 ────────────────────────────────────────────────────────────────
@router.get("/vault")
def vault(request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    items = orders.list_for_user(user["id"])
    for o in items:
        o["card"] = orders.template_card(o["template"])
        o["n_photos"] = len(orders.photos(o))
    return page(request, "vault.html", user=user, items=items)
