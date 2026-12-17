"""그린로그(GreenLog) FastAPI 웹 서버."""

from pathlib import Path
from typing import Any, Literal
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ai_inspector import analyze_leaf_image, get_gemini_config
from db import (
    authenticate_user,
    consume_verification_code,
    create_session,
    create_user,
    create_verification_code,
    delete_session,
    ensure_auth_schema,
    format_short_month_day,
    get_app_bootstrap,
    get_messages_between,
    get_user_by_session,
    increment_post_like,
    insert_community_post,
    insert_message,
    insert_post_comment,
    save_growth_log_with_inspection,
    update_user_password,
    user_exists_by_email,
    user_owns_crop,
)
from init_db import init_database
from mailer import get_smtp_config, send_verification_email

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
UPLOADS_DIR = BASE_DIR / "uploads"
TEMPLATES_DIR = BASE_DIR / "templates"

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
SESSION_COOKIE_NAME = "greenlog_session"

app = FastAPI(title="그린로그 (GreenLog)")

UPLOADS_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@app.on_event("startup")
def on_startup() -> None:
    if not (BASE_DIR / "greenlog.db").exists():
        init_database()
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
    verification_code: str
    region: str = ""
    crop_location: str = "베란다"


class ResetPasswordPayload(BaseModel):
    email: str
    verification_code: str
    new_password: str


class LoginPayload(BaseModel):
    email: str
    password: str


class SaveLogPayload(BaseModel):
    user_crop_id: int
    log_date: str
    image_path: str
    memo: str
    inspection: dict[str, Any] | None = None


class MessagePayload(BaseModel):
    content: str


class PostPayload(BaseModel):
    title: str
    content: str


class CommentPayload(BaseModel):
    content: str


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    user = _get_current_user(request)
    bootstrap = get_app_bootstrap(user["id"] if user else None)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"bootstrap": bootstrap},
    )


@app.get("/api/bootstrap")
def api_bootstrap(request: Request) -> JSONResponse:
    user = _get_current_user(request)
    return JSONResponse(get_app_bootstrap(user["id"] if user else None))


def _is_valid_email(email: str) -> bool:
    clean = email.strip().lower()
    return "@" in clean and "." in clean.split("@", 1)[-1]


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
    if not consume_verification_code(email=email, purpose="signup", code=payload.verification_code):
        raise HTTPException(
            status_code=400,
            detail="이메일 인증번호가 올바르지 않거나 만료되었습니다.",
        )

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
    if not consume_verification_code(
        email=email, purpose="reset_password", code=payload.verification_code
    ):
        raise HTTPException(
            status_code=400,
            detail="인증번호가 올바르지 않거나 만료되었습니다.",
        )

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
    user = authenticate_user("green@example.com", "1234")
    if user is None:
        raise HTTPException(status_code=404, detail="체험 계정을 찾을 수 없습니다.")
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
    api_key, model = get_gemini_config()
    return JSONResponse({"gemini_configured": bool(api_key), "model": model})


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


@app.post("/api/inspect")
async def api_inspect(
    request: Request,
    log_date: str = Form("2026-12-04"),
    memo: str = Form(""),
    demo_image_path: str = Form("static/assets/log-1204-leaf.png"),
    photo: UploadFile | None = File(default=None),
) -> JSONResponse:
    """사진을 저장한 뒤 AI 잎 상태 보조 점검을 수행합니다."""
    _require_current_user(request)

    if photo is not None and photo.filename:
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
        stored_rel_path = f"uploads/{filename}"
        inspection_target = target_path
    else:
        safe_demo = Path(demo_image_path)
        resolved_demo = (BASE_DIR / safe_demo).resolve()
        assets_root = (STATIC_DIR / "assets").resolve()
        if not resolved_demo.is_file() or assets_root not in resolved_demo.parents:
            resolved_demo = assets_root / "log-1204-leaf.png"
            stored_rel_path = "static/assets/log-1204-leaf.png"
        else:
            stored_rel_path = str(resolved_demo.relative_to(BASE_DIR))
        inspection_target = resolved_demo

    inspection = analyze_leaf_image(inspection_target, memo=memo)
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
    )
    return JSONResponse({"log_id": log_id, "bootstrap": get_app_bootstrap(user["id"])})


@app.get("/api/messages/{peer_id}")
def api_get_messages(request: Request, peer_id: int) -> JSONResponse:
    user = _require_current_user(request)
    messages = get_messages_between(me_id=user["id"], peer_id=peer_id, crop_id=1)
    return JSONResponse({"messages": messages})


@app.post("/api/messages/{peer_id}")
def api_send_message(request: Request, peer_id: int, payload: MessagePayload) -> JSONResponse:
    user = _require_current_user(request)
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="메시지 내용을 입력해 주세요.")
    msg = insert_message(
        sender_id=user["id"],
        receiver_id=peer_id,
        crop_id=1,
        content=payload.content,
    )
    return JSONResponse({"message": msg})


@app.post("/api/posts")
def api_create_post(request: Request, payload: PostPayload) -> JSONResponse:
    user = _require_current_user(request)
    if not payload.title.strip() or not payload.content.strip():
        raise HTTPException(status_code=400, detail="제목과 내용을 모두 입력해 주세요.")
    post_id = insert_community_post(
        user_id=user["id"],
        crop_id=1,
        title=payload.title,
        content=payload.content,
    )
    return JSONResponse({"post_id": post_id, "bootstrap": get_app_bootstrap(user["id"])})


@app.post("/api/posts/{post_id}/like")
def api_like_post(request: Request, post_id: int) -> JSONResponse:
    _require_current_user(request)
    likes_count = increment_post_like(post_id)
    return JSONResponse({"post_id": post_id, "likes_count": likes_count})


@app.post("/api/posts/{post_id}/comments")
def api_add_comment(request: Request, post_id: int, payload: CommentPayload) -> JSONResponse:
    user = _require_current_user(request)
    if not payload.content.strip():
        raise HTTPException(status_code=400, detail="댓글 내용을 입력해 주세요.")
    comment = insert_post_comment(post_id=post_id, user_id=user["id"], content=payload.content)
    return JSONResponse({"comment": comment, "bootstrap": get_app_bootstrap(user["id"])})
