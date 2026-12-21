"""그린로그(GreenLog) FastAPI 웹 서버."""

import asyncio
from pathlib import Path
import shutil
from typing import Any, Literal
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ai_inspector import _build_api_error_result, analyze_leaf_image, get_ai_status
from db import (
    DATA_DIR,
    DB_PATH,
    add_user_crop,
    authenticate_user,
    consume_verification_code,
    create_session,
    create_user,
    create_verification_code,
    delete_community_post,
    delete_growth_log,
    delete_post_comment,
    delete_session,
    delete_user_crop,
    ensure_auth_schema,
    ensure_demo_user,
    format_short_month_day,
    get_app_bootstrap,
    get_messages_between,
    get_uploaded_file_blob,
    get_user_by_session,
    get_user_public_profile,
    insert_community_post,
    insert_message,
    insert_post_comment,
    is_postgres_enabled,
    save_growth_log_with_inspection,
    save_uploaded_file_blob,
    toggle_post_like,
    toggle_market_post_status,
    update_growth_log,
    update_user_crop,
    update_user_password,
    update_user_profile,
    user_exists_by_email,
    user_owns_crop,
)
from init_db import init_database
from mailer import get_smtp_config, send_verification_email

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
UPLOADS_DIR = DATA_DIR / "uploads"
TEMPLATES_DIR = BASE_DIR / "templates"

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
SESSION_COOKIE_NAME = "greenlog_session"

app = FastAPI(title="그린로그 (GreenLog)")

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@app.on_event("startup")
def on_startup() -> None:
    if not is_postgres_enabled() and DATA_DIR != BASE_DIR:
        seed_db = BASE_DIR / "greenlog.db"
        should_seed = not DB_PATH.exists()
        if not should_seed and DB_PATH.exists():
            try:
                import sqlite3
                with sqlite3.connect(DB_PATH) as tmp_conn:
                    cnt = tmp_conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                    if cnt == 0:
                        should_seed = True
            except Exception:
                should_seed = True
        if should_seed and seed_db.exists():
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(seed_db, DB_PATH)
        seed_uploads = BASE_DIR / "uploads"
        if seed_uploads.exists():
            UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
            for item in seed_uploads.iterdir():
                if item.is_file() and item.name != ".gitkeep":
                    dest = UPLOADS_DIR / item.name
                    if not dest.exists():
                        shutil.copy2(item, dest)

    if is_postgres_enabled() or not DB_PATH.exists():
        init_database(seed_demo=False)
    ensure_auth_schema()


def _get_current_user(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return get_user_by_session(token)


def _require_current_user(request: Request) -> dict[str, Any]:
    user = _get_current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return user


def _attach_session_cookie(response: JSONResponse, token: str) -> JSONResponse:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=60 * 60 * 24 * 7,
    )
    return response


class SendCodePayload(BaseModel):
    email: str
    purpose: Literal["signup", "reset_password"]


class SignupPayload(BaseModel):
    nickname: str
    email: str
    password: str
    verification_code: str = ""
    region: str = ""
    crop_location: str = "베란다"


class ResetPasswordPayload(BaseModel):
    email: str
    verification_code: str = ""
    new_password: str


class LoginPayload(BaseModel):
    email: str
    password: str


class SaveLogPayload(BaseModel):
    user_crop_id: int
    log_date: str
    image_path: str
    memo: str
    watered: bool = False
    watering_amount: str = ""
    care_tags: list[str] = []
    inspection: dict[str, Any] | None = None


class UpdateLogPayload(BaseModel):
    log_date: str
    memo: str
    watered: bool | None = None
    watering_amount: str | None = None
    care_tags: list[str] | None = None


class MessagePayload(BaseModel):
    content: str


class PostPayload(BaseModel):
    title: str
    content: str
    crop_id: int | None = None
    user_crop_id: int | None = None
    growth_log_id: int | None = None
    image_path: str = ""
    board_key: str = "foliage"


class CommentPayload(BaseModel):
    content: str
    user_crop_id: int | None = None
    board_key: str | None = None


async def _save_uploaded_image(photo: UploadFile | None) -> str | None:
    if photo is None or not photo.filename:
        return None
    ext = Path(photo.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail="JPG, PNG, WEBP 형식의 이미지 파일만 올릴 수 있습니다.",
        )
    filename = f"{uuid.uuid4().hex[:12]}{ext}"
    target_path = UPLOADS_DIR / filename
    content = await photo.read()
    target_path.write_bytes(content)
    if is_postgres_enabled():
        content_type = photo.content_type or (
            "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        )
        save_uploaded_file_blob(filename, content_type, content)
    return f"uploads/{filename}"


@app.get("/uploads/{filename}")
def serve_uploaded_file(filename: str) -> Response:
    """로컬 디스크 또는 PostgreSQL(uploaded_files)에서 업로드된 사진을 제공합니다."""
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name:
        raise HTTPException(status_code=404, detail="파일을 찾을 수 없습니다.")
    disk_path = UPLOADS_DIR / safe_name
    if disk_path.is_file():
        return FileResponse(disk_path, headers={"Cache-Control": "public, max-age=86400"})
    blob = get_uploaded_file_blob(safe_name)
    if blob is not None:
        data, content_type = blob
        disk_path.parent.mkdir(parents=True, exist_ok=True)
        disk_path.write_bytes(data)
        return Response(
            content=data,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    raise HTTPException(status_code=404, detail="사진 파일을 찾을 수 없습니다.")


@app.get("/", response_class=HTMLResponse)
def index(request: Request, crop_id: int | None = None) -> HTMLResponse:
    user = _get_current_user(request)
    bootstrap = get_app_bootstrap(user["id"] if user else None, active_crop_id=crop_id)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"bootstrap": bootstrap},
    )


@app.get("/api/bootstrap")
def api_bootstrap(
    request: Request, crop_id: int | None = None, board: str | None = None
) -> JSONResponse:
    user = _get_current_user(request)
    return JSONResponse(
        get_app_bootstrap(user["id"] if user else None, active_crop_id=crop_id, board_key=board)
    )


def _is_valid_email(email: str) -> bool:
    clean = email.strip().lower()
    return len(clean) >= 2 and " " not in clean


@app.post("/api/auth/send-code")
def api_send_code(payload: SendCodePayload) -> JSONResponse:
    email = payload.email.strip().lower()
    if not _is_valid_email(email):
        raise HTTPException(status_code=400, detail="올바른 이메일 형식을 입력해 주세요.")

    exists = user_exists_by_email(email)
    if payload.purpose == "signup" and exists:
        raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")
    if payload.purpose == "reset_password" and not exists:
        raise HTTPException(status_code=404, detail="가입되지 않은 이메일입니다.")

    code = create_verification_code(email=email, purpose=payload.purpose)
    try:
        delivery = send_verification_email(to_email=email, code=code, purpose=payload.purpose)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return JSONResponse(
        {
            "ok": True,
            "email": email,
            "purpose": payload.purpose,
            "delivery_mode": delivery["delivery_mode"],
            "preview_code": delivery["preview_code"],
        }
    )


@app.post("/api/auth/signup")
def api_signup(payload: SignupPayload) -> JSONResponse:
    if not payload.nickname.strip():
        raise HTTPException(status_code=400, detail="닉네임을 입력해 주세요.")
    email = payload.email.strip().lower()
    if not _is_valid_email(email):
        raise HTTPException(status_code=400, detail="올바른 이메일 형식을 입력해 주세요.")
    if len(payload.password) < 4:
        raise HTTPException(status_code=400, detail="비밀번호는 4자 이상으로 입력해 주세요.")
    if user_exists_by_email(email):
        raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")

    try:
        user_id = create_user(
            nickname=payload.nickname,
            email=email,
            password=payload.password,
            region=payload.region,
            crop_location=payload.crop_location,
            email_verified=1,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    token = create_session(user_id)
    response = JSONResponse({"bootstrap": get_app_bootstrap(user_id)})
    return _attach_session_cookie(response, token)


@app.post("/api/auth/reset-password")
def api_reset_password(payload: ResetPasswordPayload) -> JSONResponse:
    email = payload.email.strip().lower()
    if not _is_valid_email(email):
        raise HTTPException(status_code=400, detail="올바른 이메일 형식을 입력해 주세요.")
    if len(payload.new_password) < 4:
        raise HTTPException(status_code=400, detail="새 비밀번호는 4자 이상으로 입력해 주세요.")
    if not user_exists_by_email(email):
        raise HTTPException(status_code=404, detail="가입되지 않은 이메일입니다.")

    update_user_password(email=email, new_password=payload.new_password)
    return JSONResponse({"ok": True})


@app.post("/api/auth/login")
def api_login(payload: LoginPayload) -> JSONResponse:
    user = authenticate_user(payload.email, payload.password)
    if user is None:
        raise HTTPException(status_code=401, detail="이메일 또는 비밀번호가 올바르지 않습니다.")

    token = create_session(user["id"])
    response = JSONResponse({"bootstrap": get_app_bootstrap(user["id"])})
    return _attach_session_cookie(response, token)


@app.post("/api/auth/demo")
def api_demo_login() -> JSONResponse:
    """체험 계정(김그린)으로 빠르게 로그인합니다."""
    user = ensure_demo_user()
    token = create_session(user["id"])
    response = JSONResponse({"bootstrap": get_app_bootstrap(user["id"])})
    return _attach_session_cookie(response, token)
    token = create_session(user["id"])
    response = JSONResponse({"bootstrap": get_app_bootstrap(user["id"])})
    return _attach_session_cookie(response, token)


@app.post("/api/auth/logout")
def api_logout(request: Request) -> JSONResponse:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    delete_session(token)
    response = JSONResponse({"bootstrap": get_app_bootstrap(None)})
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response


@app.get("/api/ai-status")
def api_ai_status() -> JSONResponse:
    return JSONResponse(
        get_ai_status(),
        headers={"Access-Control-Allow-Origin": "*"},
    )


@app.get("/api/mail-status")
def api_mail_status() -> JSONResponse:
    cfg = get_smtp_config()
    return JSONResponse(
        {
            "smtp_configured": bool(cfg["host"] and cfg["user"] and cfg["password"]),
            "host": cfg["host"],
            "port": cfg["port"],
        }
    )


async def _resolve_log_image(
    photo: UploadFile | None, demo_image_path: str, require_image: bool = False
) -> tuple[str, Path | None]:
    """업로드된 사진 또는 허용된 기본 자산 경로를 안전하게 해석합니다."""
    uploaded_rel = await _save_uploaded_image(photo)
    if uploaded_rel is not None:
        return uploaded_rel, UPLOADS_DIR / Path(uploaded_rel).name

    clean_demo = (demo_image_path or "").strip()
    if clean_demo:
        safe_demo = Path(clean_demo)
        resolved_demo = (BASE_DIR / safe_demo).resolve()
        assets_root = (STATIC_DIR / "assets").resolve()
        if resolved_demo.is_file() and assets_root in resolved_demo.parents:
            return str(resolved_demo.relative_to(BASE_DIR)), resolved_demo

    if require_image:
        raise HTTPException(status_code=400, detail="AI 잎 점검을 하려면 먼저 작물 사진을 추가해 주세요.")
    return "", None


@app.post("/api/inspect")
async def api_inspect(
    request: Request,
    log_date: str = Form("2026-12-04"),
    memo: str = Form(""),
    crop_name: str = Form("방울토마토"),
    demo_image_path: str = Form(""),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    """사진을 저장한 뒤 AI 잎 상태 보조 점검을 수행합니다."""
    _require_current_user(request)
    stored_rel_path, inspection_target = await _resolve_log_image(
        photo, demo_image_path, require_image=True
    )
    assert inspection_target is not None

    try:
        inspection = await asyncio.to_thread(
            analyze_leaf_image, inspection_target, memo, crop_name
        )
    except Exception as exc:
        inspection = _build_api_error_result(exc)
    return JSONResponse(
        {
            "image_path": stored_rel_path,
            "image_url": f"/{stored_rel_path}",
            "log_date": log_date,
            "date_short_label": format_short_month_day(log_date),
            "memo": memo.strip(),
            "inspection": inspection,
        }
    )


@app.post("/api/crops")
async def api_add_crop(
    request: Request,
    crop_name: str = Form(...),
    nickname: str = Form(""),
    location: str = Form("베란다"),
    started_at: str = Form(""),
    growth_stage: str = Form("모종"),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    """사용자의 내 작물 목록에 새 식물을 추가합니다."""
    user = _require_current_user(request)
    uploaded_rel = await _save_uploaded_image(photo)
    hero_path = uploaded_rel or ""
    try:
        new_id = add_user_crop(
            user_id=user["id"],
            crop_name=crop_name,
            nickname=nickname,
            location=location,
            started_at=started_at,
            growth_stage=growth_stage,
            hero_image_path=hero_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(
        {
            "user_crop_id": new_id,
            "bootstrap": get_app_bootstrap(user["id"], active_crop_id=new_id),
        }
    )


@app.patch("/api/crops/{user_crop_id}")
async def api_update_crop(
    request: Request,
    user_crop_id: int,
    nickname: str = Form(...),
    location: str = Form("베란다"),
    started_at: str = Form(...),
    growth_stage: str = Form("생장기"),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    """내 작물 정보를 수정합니다."""
    user = _require_current_user(request)
    uploaded_rel = await _save_uploaded_image(photo)
    ok = update_user_crop(
        user_id=user["id"],
        user_crop_id=user_crop_id,
        nickname=nickname,
        location=location,
        started_at=started_at,
        growth_stage=growth_stage,
        hero_image_path=uploaded_rel,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="수정할 식물을 찾을 수 없습니다.")
    return JSONResponse(
        {"ok": True, "bootstrap": get_app_bootstrap(user["id"], active_crop_id=user_crop_id)}
    )


@app.delete("/api/crops/{user_crop_id}")
def api_delete_crop(request: Request, user_crop_id: int) -> JSONResponse:
    """내 작물을 삭제합니다 (최소 1개 유지)."""
    user = _require_current_user(request)
    ok, msg = delete_user_crop(user_id=user["id"], user_crop_id=user_crop_id)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return JSONResponse({"ok": True, "bootstrap": get_app_bootstrap(user["id"])})


@app.post("/api/logs")
def api_save_log(request: Request, payload: SaveLogPayload) -> JSONResponse:
    """점검이 끝난 기록을 growth_logs 및 ai_inspections 테이블에 저장합니다."""
    user = _require_current_user(request)
    if not user_owns_crop(user["id"], payload.user_crop_id):
        raise HTTPException(status_code=403, detail="본인의 작물에만 일지를 저장할 수 있습니다.")

    log_id = save_growth_log_with_inspection(
        user_crop_id=payload.user_crop_id,
        log_date=payload.log_date,
        image_path=payload.image_path,
        memo=payload.memo,
        inspection=payload.inspection,
        watered=payload.watered,
        watering_amount=payload.watering_amount,
        care_tags=payload.care_tags,
    )
    return JSONResponse(
        {"log_id": log_id, "bootstrap": get_app_bootstrap(user["id"], active_crop_id=payload.user_crop_id)}
    )


@app.post("/api/logs/direct")
async def api_save_direct_log(
    request: Request,
    user_crop_id: int = Form(...),
    log_date: str = Form("2026-12-04"),
    memo: str = Form(""),
    watered: str = Form("false"),
    watering_amount: str = Form(""),
    care_tags: str = Form("[]"),
    demo_image_path: str = Form(""),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    """AI 점검 없이 물 주기·관리 태그·메모·사진을 성장 일지에 바로 저장합니다."""
    user = _require_current_user(request)
    if not user_owns_crop(user["id"], user_crop_id):
        raise HTTPException(status_code=403, detail="본인의 작물에만 일지를 저장할 수 있습니다.")

    is_watered = watered.strip().lower() in {"1", "true", "yes", "on"}
    stored_rel_path, _ = await _resolve_log_image(photo, demo_image_path)
    log_id = save_growth_log_with_inspection(
        user_crop_id=user_crop_id,
        log_date=log_date,
        image_path=stored_rel_path,
        memo=memo,
        inspection=None,
        watered=is_watered,
        watering_amount=watering_amount,
        care_tags=care_tags,
    )
    return JSONResponse(
        {"log_id": log_id, "bootstrap": get_app_bootstrap(user["id"], active_crop_id=user_crop_id)}
    )


@app.patch("/api/logs/{log_id}")
def api_update_log(
    request: Request, log_id: int, payload: UpdateLogPayload, crop_id: int | None = None
) -> JSONResponse:
    """저장된 성장 일지의 날짜와 메모, 물 주기·관리 태그를 수정합니다."""
    user = _require_current_user(request)
    updated = update_growth_log(
        user_id=user["id"],
        log_id=log_id,
        log_date=payload.log_date,
        memo=payload.memo,
        watered=payload.watered,
        watering_amount=payload.watering_amount,
        care_tags=payload.care_tags,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="수정할 성장 일지를 찾을 수 없습니다.")
    return JSONResponse({"ok": True, "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id)})


@app.delete("/api/logs/{log_id}")
def api_delete_log(request: Request, log_id: int, crop_id: int | None = None) -> JSONResponse:
    """저장된 성장 일지를 삭제합니다."""
    user = _require_current_user(request)
    deleted = delete_growth_log(user_id=user["id"], log_id=log_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="삭제할 성장 일지를 찾을 수 없습니다.")
    return JSONResponse({"ok": True, "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id)})


@app.get("/api/messages/{peer_id}")
def api_get_messages(request: Request, peer_id: int, crop_id: int = 1) -> JSONResponse:
    user = _require_current_user(request)
    messages = get_messages_between(me_id=user["id"], peer_id=peer_id, crop_id=crop_id)
    return JSONResponse({"messages": messages})


@app.post("/api/messages/{peer_id}")
def api_send_message(
    request: Request, peer_id: int, payload: MessagePayload, crop_id: int = 1
) -> JSONResponse:
    user = _require_current_user(request)
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="메시지 내용을 입력해 주세요.")
    msg = insert_message(
        sender_id=user["id"],
        receiver_id=peer_id,
        crop_id=crop_id,
        content=payload.content,
    )
    return JSONResponse({"message": msg})


@app.post("/api/posts")
async def api_create_post(
    request: Request,
    title: str = Form(...),
    content: str = Form(...),
    crop_id: int | None = Form(None),
    user_crop_id: int | None = Form(None),
    growth_log_id: int | None = Form(None),
    image_path: str = Form(""),
    board_key: str = Form("foliage"),
    price: str = Form(""),
    market_status: str = Form(""),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    user = _require_current_user(request)
    if not title.strip() or not content.strip():
        raise HTTPException(status_code=400, detail="제목과 내용을 모두 입력해 주세요.")
    parsed_price: int | None = None
    if price.strip():
        try:
            parsed_price = int(price.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="판매 가격은 숫자로 입력해 주세요.") from exc
        if parsed_price < 0:
            raise HTTPException(status_code=400, detail="판매 가격은 0원 이상이어야 합니다.")

    uploaded_path = await _save_uploaded_image(photo) if photo is not None and photo.filename else None
    final_image_path = uploaded_path if uploaded_path else image_path
    post_id = insert_community_post(
        user_id=user["id"],
        crop_id=crop_id,
        title=title,
        content=content,
        growth_log_id=growth_log_id,
        image_path=final_image_path,
        board_key=board_key,
        price=parsed_price,
        market_status=market_status,
    )
    return JSONResponse(
        {
            "post_id": post_id,
            "bootstrap": get_app_bootstrap(
                user["id"], active_crop_id=user_crop_id, board_key=board_key
            ),
        }
    )


@app.patch("/api/posts/{post_id}/market-status")
def api_toggle_market_status(
    request: Request, post_id: int, crop_id: int | None = None
) -> JSONResponse:
    user = _require_current_user(request)
    next_status = toggle_market_post_status(user_id=user["id"], post_id=post_id)
    if next_status is None:
        raise HTTPException(status_code=404, detail="장터 게시글을 찾을 수 없습니다.")
    return JSONResponse(
        {
            "ok": True,
            "market_status": next_status,
            "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id, board_key="market"),
        }
    )


@app.post("/api/posts/{post_id}/like")
def api_like_post(request: Request, post_id: int) -> JSONResponse:
    user = _require_current_user(request)
    result = toggle_post_like(post_id=post_id, user_id=user["id"])
    if result is None:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    return JSONResponse(
        {
            "post_id": post_id,
            "liked": result["liked"],
            "likes_count": result["likes_count"],
        }
    )


@app.post("/api/posts/{post_id}/comments")
def api_add_comment(request: Request, post_id: int, payload: CommentPayload) -> JSONResponse:
    user = _require_current_user(request)
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="댓글 내용을 입력해 주세요.")
    comment = insert_post_comment(post_id=post_id, user_id=user["id"], content=payload.content)
    return JSONResponse(
        {
            "comment": comment,
            "bootstrap": get_app_bootstrap(
                user["id"], active_crop_id=payload.user_crop_id, board_key=payload.board_key
            ),
        }
    )


@app.delete("/api/comments/{comment_id}")
def api_delete_comment(
    request: Request, comment_id: int, crop_id: int | None = None, board: str | None = None
) -> JSONResponse:
    user = _require_current_user(request)
    deleted = delete_post_comment(user_id=user["id"], comment_id=comment_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="삭제할 댓글을 찾을 수 없습니다.")
    return JSONResponse(
        {
            "ok": True,
            "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id, board_key=board),
        }
    )


@app.delete("/api/posts/{post_id}")
def api_delete_post(
    request: Request, post_id: int, crop_id: int | None = None, board: str | None = None
) -> JSONResponse:
    user = _require_current_user(request)
    deleted = delete_community_post(user_id=user["id"], post_id=post_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="삭제할 게시글을 찾을 수 없습니다.")
    return JSONResponse(
        {
            "ok": True,
            "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id, board_key=board),
        }
    )


@app.patch("/api/profile")
async def api_update_profile(
    request: Request,
    nickname: str = Form(...),
    region: str = Form(""),
    bio: str = Form(""),
    is_public: str = Form("true"),
    crop_id: int | None = Form(None),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    user = _require_current_user(request)
    avatar_path = await _save_uploaded_image(photo) if photo is not None and photo.filename else None
    public_bool = is_public.strip().lower() in ("1", "true", "yes", "on")
    try:
        updated = update_user_profile(
            user_id=user["id"],
            nickname=nickname,
            region=region,
            bio=bio,
            is_public=public_bool,
            avatar_path=avatar_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="사용자를 찾을 수 없습니다.")
    return JSONResponse(
        {
            "ok": True,
            "bootstrap": get_app_bootstrap(user["id"], active_crop_id=crop_id),
        }
    )


@app.get("/api/users/{target_user_id}/profile")
def api_get_user_profile(request: Request, target_user_id: int) -> JSONResponse:
    viewer = _require_current_user(request)
    profile = get_user_public_profile(target_user_id=target_user_id, viewer_user_id=viewer["id"])
    if profile is None:
        raise HTTPException(status_code=404, detail="사용자 프로필을 찾을 수 없습니다.")
    return JSONResponse(profile)
