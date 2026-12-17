"""그린로그(GreenLog) SQLite 데이터베이스 접근 및 회원 인증 함수 모음."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "greenlog.db"
REFERENCE_DATE = date(2026, 12, 4)

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]
PBKDF2_ITERATIONS = 100_000


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """SQLite 연결을 열고 dict처럼 컬럼명으로 읽을 수 있도록 row_factory를 설정합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()


def hash_password(password: str) -> str:
    """비밀번호를 무작위 솔트 + PBKDF2-SHA256 해시로 안전하게 변환합니다."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """입력한 비밀번호가 DB에 저장된 해시와 일치하는지 확인합니다."""
    if not stored_hash or "$" not in stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    _, salt, expected_digest = parts
    actual_digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return hmac.compare_digest(actual_digest, expected_digest)


def ensure_auth_schema() -> None:
    """기존 DB 데이터를 유지한 채 회원가입/로그인/메일인증용 컬럼과 테이블을 보강합니다."""
    if not DB_PATH.exists():
        return
    with get_conn() as conn:
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "password_hash" not in cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''"
            )
        if "email_verified" not in cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1"
            )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                purpose TEXT NOT NULL CHECK (purpose IN ('signup', 'reset_password')),
                code TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
            """
        )

        # 기존 샘플 계정들에 비밀번호가 비어 있으면 체험용 기본 비밀번호('1234') 설정
        empty_pw_users = conn.execute(
            "SELECT id FROM users WHERE password_hash = '' OR password_hash IS NULL"
        ).fetchall()
        if empty_pw_users:
            default_hash = hash_password("1234")
            for row in empty_pw_users:
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (default_hash, row["id"]),
                )
        conn.commit()


def user_exists_by_email(email: str) -> bool:
    """해당 이메일로 가입된 사용자가 있는지 확인합니다."""
    clean_email = email.strip().lower()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM users WHERE lower(email) = ? LIMIT 1",
            (clean_email,),
        ).fetchone()
    return row is not None


def create_verification_code(email: str, purpose: str, ttl_minutes: int = 10) -> str:
    """6자리 인증번호를 생성해 email_verifications 테이블에 저장합니다."""
    clean_email = email.strip().lower()
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = (datetime.now() + timedelta(minutes=ttl_minutes)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with get_conn() as conn:
        # 이전 미사용 코드들은 만료 처리
        conn.execute(
            "UPDATE email_verifications SET used = 1 WHERE lower(email) = ? AND purpose = ? AND used = 0",
            (clean_email, purpose),
        )
        conn.execute(
            """
            INSERT INTO email_verifications (email, purpose, code, expires_at, used)
            VALUES (?, ?, ?, ?, 0)
            """,
            (clean_email, purpose, code, expires_at),
        )
        conn.commit()
    return code


def consume_verification_code(email: str, purpose: str, code: str) -> bool:
    """인증번호가 유효(미사용 + 만료 전 + 코드 일치)한지 검사하고 사용 처리합니다."""
    clean_email = email.strip().lower()
    clean_code = code.strip()
    if not clean_code:
        return False

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, code, expires_at
            FROM email_verifications
            WHERE lower(email) = ? AND purpose = ? AND used = 0
            ORDER BY id DESC
            LIMIT 1
            """,
            (clean_email, purpose),
        ).fetchone()
        if row is None:
            return False
        if row["expires_at"] < now_str:
            return False
        if not hmac.compare_digest(row["code"], clean_code):
            return False

        conn.execute(
            "UPDATE email_verifications SET used = 1 WHERE id = ?",
            (row["id"],),
        )
        conn.commit()
    return True


def update_user_password(email: str, new_password: str) -> bool:
    """비밀번호 재설정 시 새 해시로 변경하고 기존 로그인 세션을 모두 정리합니다."""
    clean_email = email.strip().lower()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM users WHERE lower(email) = ? LIMIT 1",
            (clean_email,),
        ).fetchone()
        if row is None:
            return False
        user_id = int(row["id"])
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(new_password), user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    return True


def create_user(
    nickname: str,
    email: str,
    password: str,
    region: str = "",
    crop_location: str = "베란다",
    email_verified: int = 1,
) -> int:
    """새 회원을 users 테이블에 추가하고 기본 작물(방울토마토)을 연결합니다."""
    clean_nickname = nickname.strip()
    clean_email = email.strip().lower()
    clean_region = region.strip()
    clean_location = crop_location.strip() or "베란다"

    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE lower(email) = ?",
            (clean_email,),
        ).fetchone()
        if existing is not None:
            raise ValueError("이미 가입된 이메일입니다.")

        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO users (nickname, email, password_hash, email_verified, region, avatar_path)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                clean_nickname,
                clean_email,
                hash_password(password),
                email_verified,
                clean_region,
                "",
            ),
        )
        user_id = int(cur.lastrowid)

        crop_row = conn.execute(
            "SELECT id FROM crops WHERE name = '방울토마토' LIMIT 1"
        ).fetchone()
        if crop_row is None:
            cur.execute(
                "INSERT INTO crops (name, description, care_guide) VALUES (?, ?, ?)",
                ("방울토마토", "가정용 방울토마토입니다.", "햇빛과 물주기를 기록해 보세요."),
            )
            crop_id = int(cur.lastrowid)
        else:
            crop_id = int(crop_row["id"])

        cur.execute(
            """
            INSERT INTO user_crops (
                user_id, crop_id, nickname, location, started_at, growth_stage, hero_image_path
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                crop_id,
                "방울토마토",
                clean_location,
                date.today().isoformat(),
                "모종",
                "static/assets/home-hero.png",
            ),
        )
        conn.commit()
    return user_id


def authenticate_user(email: str, password: str) -> dict[str, Any] | None:
    """이메일과 비밀번호를 검증해 일치하면 사용자 정보를 반환합니다."""
    clean_email = email.strip().lower()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, nickname, email, password_hash, region, avatar_path
            FROM users
            WHERE lower(email) = ?
            LIMIT 1
            """,
            (clean_email,),
        ).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        return None
    return {
        "id": row["id"],
        "nickname": row["nickname"],
        "email": row["email"],
        "region": row["region"],
        "avatar_path": row["avatar_path"],
    }


def create_session(user_id: int) -> str:
    """새 로그인 세션 토큰을 발급해 sessions 테이블에 저장합니다."""
    token = secrets.token_urlsafe(32)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id) VALUES (?, ?)",
            (token, user_id),
        )
        conn.commit()
    return token


def get_user_by_session(token: str | None) -> dict[str, Any] | None:
    """세션 토큰으로 현재 로그인된 사용자를 조회합니다."""
    if not token:
        return None
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.nickname, u.email, u.region, u.avatar_path
            FROM sessions s
            JOIN users u ON s.user_id = u.id
            WHERE s.token = ?
            LIMIT 1
            """,
            (token,),
        ).fetchone()
    return dict(row) if row is not None else None


def delete_session(token: str | None) -> None:
    """로그아웃 시 DB에서 세션 토큰을 삭제합니다."""
    if not token:
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()


def format_korean_date(iso_date: str, include_year: bool = False) -> str:
    """YYYY-MM-DD 날짜를 '12월 4일 (금)' 또는 '2026년 12월 4일 (금)' 형식으로 바꿉니다."""
    try:
        parsed = datetime.strptime(iso_date, "%Y-%m-%d").date()
    except ValueError:
        return iso_date
    weekday = WEEKDAY_KO[parsed.weekday()]
    if include_year:
        return f"{parsed.year}년 {parsed.month}월 {parsed.day}일 ({weekday})"
    return f"{parsed.month}월 {parsed.day}일 ({weekday})"


def format_short_month_day(iso_date: str) -> str:
    """YYYY-MM-DD 날짜를 '12월 1일' 형식으로 바꿉니다."""
    try:
        parsed = datetime.strptime(iso_date, "%Y-%m-%d").date()
    except ValueError:
        return iso_date
    return f"{parsed.month}월 {parsed.day}일"


def compute_days_elapsed(started_at: str, target_date: str | None = None) -> int:
    """심은 날짜부터 기준일(또는 특정 날짜)까지의 일차를 계산합니다."""
    try:
        start = datetime.strptime(started_at, "%Y-%m-%d").date()
        end = (
            datetime.strptime(target_date, "%Y-%m-%d").date()
            if target_date
            else REFERENCE_DATE
        )
    except ValueError:
        return 1
    return max(1, (end - start).days)


def _format_relative_time(created_at: str) -> str:
    """게시글 작성 시각을 읽기 쉬운 시간 표기로 변환합니다."""
    try:
        dt = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
        ref = datetime(2026, 12, 4, 12, 15, 0)
        diff_hours = int((ref - dt).total_seconds() // 3600)
        if diff_hours <= 0:
            return "방금 전"
        if diff_hours < 24:
            return f"{diff_hours}시간 전"
        return f"{diff_hours // 24}일 전"
    except ValueError:
        return created_at


def _normalize_asset_url(path: str) -> str:
    if not path:
        return ""
    if path.startswith("/"):
        return path
    return f"/{path}"


def get_app_bootstrap(user_id: int | None = None) -> dict[str, Any]:
    """로그인 여부에 따라 초기 화면 데이터를 반환합니다."""
    if user_id is None:
        return {
            "authenticated": False,
            "me": None,
            "today_label": "12월 4일 금요일",
            "my_crop": None,
            "logs": [],
            "latest_inspected_log": None,
            "growers": [],
            "posts": [],
        }

    with get_conn() as conn:
        me_row = conn.execute(
            "SELECT id, nickname, email, region FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if me_row is None:
            return get_app_bootstrap(None)
        me = dict(me_row)

        my_crop_row = conn.execute(
            """
            SELECT uc.id, uc.user_id, uc.crop_id, uc.nickname, uc.location,
                   uc.started_at, uc.growth_stage, uc.hero_image_path,
                   c.name AS crop_name
            FROM user_crops uc
            JOIN crops c ON uc.crop_id = c.id
            WHERE uc.user_id = ?
            LIMIT 1
            """,
            (me["id"],),
        ).fetchone()
        my_crop = dict(my_crop_row)
        my_crop["days_elapsed"] = compute_days_elapsed(my_crop["started_at"])
        my_crop["started_at_label"] = format_short_month_day(my_crop["started_at"])
        my_crop["hero_image_url"] = _normalize_asset_url(my_crop["hero_image_path"])

        logs = list_growth_logs(conn, my_crop["id"], my_crop["started_at"])
        latest_inspected = next(
            (log for log in logs if log["inspection"] is not None),
            None,
        )
        growers = list_recommended_growers(conn, me["id"], my_crop["crop_id"])
        posts = list_community_posts(conn, my_crop["crop_id"])

    return {
        "authenticated": True,
        "me": me,
        "today_label": "12월 4일 금요일",
        "my_crop": my_crop,
        "logs": logs,
        "latest_inspected_log": latest_inspected,
        "growers": growers,
        "posts": posts,
    }


def user_owns_crop(user_id: int, user_crop_id: int) -> bool:
    """해당 작물 ID가 현재 로그인한 사용자의 소유인지 확인합니다."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_crops WHERE id = ? AND user_id = ?",
            (user_crop_id, user_id),
        ).fetchone()
    return row is not None


def list_growth_logs(
    conn: sqlite3.Connection, user_crop_id: int, started_at: str
) -> list[dict[str, Any]]:
    """성장 일지와 연결된 AI 점검 결과를 최신 날짜순으로 반환합니다."""
    rows = conn.execute(
        """
        SELECT gl.id, gl.user_crop_id, gl.log_date, gl.title, gl.image_path, gl.memo, gl.created_at,
               ai.id AS ai_id, ai.status AS ai_status, ai.badge_label AS ai_badge_label,
               ai.headline AS ai_headline, ai.summary AS ai_summary,
               ai.check_items_json AS ai_check_items_json,
               ai.guidance AS ai_guidance, ai.disclaimer AS ai_disclaimer
        FROM growth_logs gl
        LEFT JOIN ai_inspections ai ON gl.id = ai.growth_log_id
        WHERE gl.user_crop_id = ?
        ORDER BY gl.log_date DESC, gl.id DESC
        """,
        (user_crop_id,),
    ).fetchall()

    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        inspection = None
        if item["ai_id"] is not None:
            try:
                check_items = json.loads(item["ai_check_items_json"] or "[]")
            except json.JSONDecodeError:
                check_items = []
            inspection = {
                "id": item["ai_id"],
                "status": item["ai_status"],
                "badge_label": item["ai_badge_label"],
                "headline": item["ai_headline"],
                "summary": item["ai_summary"],
                "check_items": check_items,
                "guidance": item["ai_guidance"],
                "disclaimer": item["ai_disclaimer"],
            }

        result.append(
            {
                "id": item["id"],
                "user_crop_id": item["user_crop_id"],
                "log_date": item["log_date"],
                "date_label": format_korean_date(item["log_date"]),
                "short_date_label": format_short_month_day(item["log_date"]),
                "day_number": compute_days_elapsed(started_at, item["log_date"]),
                "title": item["title"] or (item["memo"][:18] + ("..." if len(item["memo"]) > 18 else "")),
                "image_path": item["image_path"],
                "image_url": _normalize_asset_url(item["image_path"]),
                "memo": item["memo"],
                "inspection": inspection,
            }
        )
    return result


def list_recommended_growers(
    conn: sqlite3.Connection, my_user_id: int, crop_id: int
) -> list[dict[str, Any]]:
    """같은 작물을 키우는 다른 재배자 목록을 조회합니다."""
    rows = conn.execute(
        """
        SELECT u.id AS user_id, u.nickname, u.avatar_path,
               uc.location, uc.started_at
        FROM user_crops uc
        JOIN users u ON uc.user_id = u.id
        WHERE uc.crop_id = ? AND u.id != ?
        ORDER BY uc.id ASC
        """,
        (crop_id, my_user_id),
    ).fetchall()

    growers = []
    for row in rows:
        item = dict(row)
        item["days_elapsed"] = compute_days_elapsed(item["started_at"])
        item["avatar_url"] = _normalize_asset_url(item["avatar_path"])
        growers.append(item)
    return growers


def list_community_posts(conn: sqlite3.Connection, crop_id: int) -> list[dict[str, Any]]:
    """커뮤니티 경험 공유 게시글과 댓글을 조회합니다."""
    post_rows = conn.execute(
        """
        SELECT cp.id, cp.user_id, cp.crop_id, cp.growth_log_id, cp.title,
               cp.content, cp.image_path, cp.likes_count, cp.created_at,
               u.nickname AS author_nickname
        FROM community_posts cp
        JOIN users u ON cp.user_id = u.id
        WHERE cp.crop_id = ?
        ORDER BY cp.created_at DESC, cp.id DESC
        """,
        (crop_id,),
    ).fetchall()

    posts: list[dict[str, Any]] = []
    for row in post_rows:
        post = dict(row)
        comment_rows = conn.execute(
            """
            SELECT cc.id, cc.content, cc.created_at, u.nickname AS author_nickname
            FROM community_comments cc
            JOIN users u ON cc.user_id = u.id
            WHERE cc.post_id = ?
            ORDER BY cc.id ASC
            """,
            (post["id"],),
        ).fetchall()
        comments = [dict(c) for c in comment_rows]
        post["comments"] = comments
        post["comments_count"] = len(comments)
        post["time_label"] = _format_relative_time(post["created_at"])
        post["image_url"] = _normalize_asset_url(post["image_path"])
        posts.append(post)
    return posts


def save_growth_log_with_inspection(
    user_crop_id: int,
    log_date: str,
    image_path: str,
    memo: str,
    inspection: dict[str, Any] | None,
) -> int:
    """새 성장 일지와 AI 점검 결과를 DB에 함께 저장하고 생성된 log_id를 반환합니다."""
    clean_memo = memo.strip() or "오늘의 작물 상태를 기록했습니다."
    first_sentence = clean_memo.split(".")[0].strip()
    title = first_sentence[:22] + ("..." if len(first_sentence) > 22 else "")

    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO growth_logs (user_crop_id, log_date, title, image_path, memo)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_crop_id, log_date, title, image_path, clean_memo),
        )
        log_id = int(cur.lastrowid)

        if inspection is not None:
            cur.execute(
                """
                INSERT INTO ai_inspections (
                    growth_log_id, status, badge_label, headline, summary,
                    check_items_json, guidance, disclaimer, raw_response
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    inspection["status"],
                    inspection["badge_label"],
                    inspection["headline"],
                    inspection["summary"],
                    json.dumps(inspection.get("check_items", []), ensure_ascii=False),
                    inspection.get("guidance", ""),
                    inspection.get(
                        "disclaimer",
                        "참고용 결과이며 병해를 확정하지 않습니다",
                    ),
                    json.dumps(inspection, ensure_ascii=False),
                ),
            )

        conn.commit()
    return log_id


def get_messages_between(me_id: int, peer_id: int, crop_id: int) -> list[dict[str, Any]]:
    """나와 특정 재배자 사이의 1:1 대화 내역을 조회합니다."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, sender_id, receiver_id, content, created_at
            FROM community_messages
            WHERE crop_id = ?
              AND ((sender_id = ? AND receiver_id = ?)
                OR (sender_id = ? AND receiver_id = ?))
            ORDER BY id ASC
            """,
            (crop_id, me_id, peer_id, peer_id, me_id),
        ).fetchall()
    return [dict(r) for r in rows]


def insert_message(sender_id: int, receiver_id: int, crop_id: int, content: str) -> dict[str, Any]:
    """재배자와의 대화 메시지를 DB에 저장합니다."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO community_messages (sender_id, receiver_id, crop_id, content)
            VALUES (?, ?, ?, ?)
            """,
            (sender_id, receiver_id, crop_id, content.strip()),
        )
        msg_id = int(cur.lastrowid)
        conn.commit()
        row = conn.execute(
            "SELECT id, sender_id, receiver_id, content, created_at FROM community_messages WHERE id = ?",
            (msg_id,),
        ).fetchone()
    return dict(row)


def insert_community_post(user_id: int, crop_id: int, title: str, content: str) -> int:
    """새 커뮤니티 경험 공유 글을 DB에 저장합니다."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO community_posts (user_id, crop_id, title, content)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, crop_id, title.strip(), content.strip()),
        )
        post_id = int(cur.lastrowid)
        conn.commit()
    return post_id


def increment_post_like(post_id: int) -> int:
    """게시글 좋아요 수를 1 증가시키고 최신 개수를 반환합니다."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE community_posts SET likes_count = likes_count + 1 WHERE id = ?",
            (post_id,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT likes_count FROM community_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
    return int(row["likes_count"]) if row else 0


def insert_post_comment(post_id: int, user_id: int, content: str) -> dict[str, Any]:
    """게시글에 댓글을 추가합니다."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO community_comments (post_id, user_id, content) VALUES (?, ?, ?)",
            (post_id, user_id, content.strip()),
        )
        comment_id = int(cur.lastrowid)
        conn.commit()
        row = conn.execute(
            """
            SELECT cc.id, cc.content, cc.created_at, u.nickname AS author_nickname
            FROM community_comments cc
            JOIN users u ON cc.user_id = u.id
            WHERE cc.id = ?
            """,
            (comment_id,),
        ).fetchone()
    return dict(row)
