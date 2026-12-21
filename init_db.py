"""그린로그(GreenLog) SQLite 데이터베이스 초기화 스크립트.

Figma UI(5개 화면 + 대화하기 모달)에 맞춘 8개 테이블과 샘플 데이터를 생성합니다.
"""

import json
from pathlib import Path
import sqlite3

from db import DATA_DIR, DEFAULT_CROPS, hash_password

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = DATA_DIR / "greenlog.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"
UPLOADS_DIR = DATA_DIR / "uploads"


def seed_sample_data(conn: sqlite3.Connection) -> None:
    """테이블이 비어 있을 때만 Figma 시연용 샘플 데이터를 넣습니다."""
    cur = conn.cursor()

    existing_users = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if existing_users > 0:
        print("이미 데이터가 있어 샘플 데이터 추가를 건너뛰었습니다.")
        return

    # 1. 샘플 사용자 (나 + 추천 재배자 2명, 기본 비밀번호: 1234, 이메일 인증 완료)
    demo_pw_hash = hash_password("1234")
    cur.execute(
        "INSERT INTO users (nickname, email, password_hash, email_verified, region, avatar_path) VALUES (?, ?, ?, 1, ?, ?)",
        ("김그린", "green@example.com", demo_pw_hash, "익산시", ""),
    )
    me_id = cur.lastrowid

    cur.execute(
        "INSERT INTO users (nickname, email, password_hash, email_verified, region, avatar_path) VALUES (?, ?, ?, 1, ?, ?)",
        ("베란다농부", "veranda@example.com", demo_pw_hash, "익산시", "static/assets/avatar-veranda.png"),
    )
    veranda_id = cur.lastrowid

    cur.execute(
        "INSERT INTO users (nickname, email, password_hash, email_verified, region, avatar_path) VALUES (?, ?, ?, 1, ?, ?)",
        ("초록집사", "chorok@example.com", demo_pw_hash, "익산시", "static/assets/avatar-chorok.png"),
    )
    chorok_id = cur.lastrowid

    # 2. 기본 지원 작물 등록 (방울토마토 + 상추/고추/바질/딸기)
    crop_id = 1
    for idx, (c_name, c_desc, c_guide) in enumerate(DEFAULT_CROPS):
        cur.execute(
            "INSERT INTO crops (name, description, care_guide) VALUES (?, ?, ?)",
            (c_name, c_desc, c_guide),
        )
        if idx == 0:
            crop_id = int(cur.lastrowid)

    # 3. 각 사용자가 키우는 방울토마토 (기준일 2026-12-04 기준 35일차/38일차/29일차)
    cur.execute(
        """
        INSERT INTO user_crops (user_id, crop_id, nickname, location, started_at, growth_stage, hero_image_path)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (me_id, crop_id, "방울토마토", "베란다", "2026-10-30", "생장기", "static/assets/home-hero.png"),
    )
    my_crop_id = cur.lastrowid

    cur.execute(
        """
        INSERT INTO user_crops (user_id, crop_id, nickname, location, started_at, growth_stage, hero_image_path)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (veranda_id, crop_id, "베란다 방울토마토", "베란다 재배", "2026-10-27", "생장기", ""),
    )

    cur.execute(
        """
        INSERT INTO user_crops (user_id, crop_id, nickname, location, started_at, growth_stage, hero_image_path)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (chorok_id, crop_id, "창가 방울토마토", "창가 재배", "2026-11-05", "개화기", ""),
    )

    # 4. 날짜별 성장 일지 샘플 3건 (Figma 04 성장 일지 기준)
    cur.execute(
        """
        INSERT INTO growth_logs (user_crop_id, log_date, title, image_path, memo)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            my_crop_id,
            "2026-11-28",
            "첫 꽃이 피었어요",
            "static/assets/log-1128-flower.png",
            "첫 꽃이 피었어요. 줄기를 지지대에 가볍게 묶었어요.",
        ),
    )

    cur.execute(
        """
        INSERT INTO growth_logs (user_crop_id, log_date, title, image_path, memo)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            my_crop_id,
            "2026-12-01",
            "곁순을 정리했어요",
            "static/assets/log-1201.png",
            "곁순을 정리했어요. 새 잎이 한 장 더 펼쳐졌어요.",
        ),
    )
    log_1201_id = cur.lastrowid

    cur.execute(
        """
        INSERT INTO growth_logs (user_crop_id, log_date, title, image_path, memo)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            my_crop_id,
            "2026-12-04",
            "아래쪽 잎 가장자리 변색",
            "static/assets/log-1204-leaf.png",
            "아래쪽 잎 가장자리가 노랗게 변했어요. 흙이 아직 촉촉해 물은 주지 않았어요.",
        ),
    )
    log_1204_id = cur.lastrowid

    # 5. AI 상태 점검 샘플 결과 (11월 28일은 미점검 상태로 비워둠)
    cur.executemany(
        """
        INSERT INTO ai_inspections (
            growth_log_id, status, badge_label, headline, summary, check_items_json, guidance
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                log_1201_id,
                "normal",
                "AI 점검 · 특이사항 없음",
                "전반적으로 양호해 보여요",
                "잎 색이 고르고 뚜렷한 변색이나 반점이 보이지 않습니다.",
                json.dumps(
                    [
                        "현재 물주기 간격과 햇빛 방향을 유지해 보세요.",
                        "2~3일 뒤 새 잎 상태를 다시 기록해 비교해 보세요.",
                    ],
                    ensure_ascii=False,
                ),
                "특이사항이 보이지 않아 참고용으로 기록되었습니다.",
            ),
            (
                log_1204_id,
                "caution",
                "AI 점검 · 확인 필요",
                "잎에 변색이 보여요",
                "표시된 잎의 가장자리를 직접 확인해 보세요.",
                json.dumps(
                    [
                        "잎 뒷면에도 반점이 있는지 살펴보세요.",
                        "흙이 계속 젖어 있거나 물이 고이는지 확인하세요.",
                    ],
                    ensure_ascii=False,
                ),
                "흐리거나 어두운 경우 밝은 곳에서 잎 앞·뒷면을 다시 촬영해 보세요.",
            ),
        ],
    )

    # 6. 커뮤니티 게시글 & 댓글 샘플 (Figma 05 커뮤니티 기준)
    cur.execute(
        """
        INSERT INTO community_posts (user_id, crop_id, growth_log_id, title, content, image_path, likes_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            chorok_id,
            crop_id,
            None,
            "첫 꽃이 피었어요!",
            "아침에 보니 노란 꽃이 두 송이 폈네요. 빛이 잘 드는 쪽으로 옮긴 뒤부터 부쩍 자랐어요.",
            "",
            12,
            "2026-12-04 10:15:00",
        ),
    )
    post1_id = cur.lastrowid

    cur.execute(
        """
        INSERT INTO community_posts (user_id, crop_id, growth_log_id, title, content, image_path, likes_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            veranda_id,
            crop_id,
            None,
            "물 주는 간격, 어떻게 잡으세요?",
            "겉흙은 마르는데 속흙은 아직 촉촉하네요. 다들 물 주기 전에 어떻게 확인하시나요?",
            "",
            8,
            "2026-12-04 07:10:00",
        ),
    )
    post2_id = cur.lastrowid

    cur.executemany(
        "INSERT INTO community_comments (post_id, user_id, content) VALUES (?, ?, ?)",
        [
            (post1_id, veranda_id, "축하드려요! 꽃이 피면 통풍도 같이 신경 써주면 좋아요."),
            (post1_id, me_id, "저도 며칠 전에 첫 꽃을 봤는데 정말 반갑더라고요!"),
            (post2_id, chorok_id, "저는 나무젓가락이나 손가락으로 2~3cm 정도 찔러보고 마른 뒤 줘요."),
        ],
    )

    # 7. 커뮤니티 1:1 대화 미리보기 샘플 (Figma 대화 미리보기 모달 기준)
    cur.executemany(
        """
        INSERT INTO community_messages (sender_id, receiver_id, crop_id, content, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (veranda_id, me_id, crop_id, "안녕하세요! 어디에서 토마토를 키우세요?", "2026-12-04 09:00:00"),
            (me_id, veranda_id, crop_id, "저도 베란다에서 키워요. 물 주기 전에 흙은 어떻게 확인하세요?", "2026-12-04 09:02:00"),
            (veranda_id, me_id, crop_id, "손가락으로 흙 안쪽도 살펴봐요. 아직 촉촉하면 하루 더 기다려요.", "2026-12-04 09:05:00"),
            (chorok_id, me_id, crop_id, "안녕하세요! 방울토마토 키운 지 얼마나 되셨어요?", "2026-12-04 11:00:00"),
            (me_id, chorok_id, crop_id, "저는 오늘이 35일차예요. 첫 꽃이 피었을 때 어떠셨어요?", "2026-12-04 11:03:00"),
            (chorok_id, me_id, crop_id, "너무 반가웠어요! 꽃이 핀 날짜를 일지에 적어뒀어요.", "2026-12-04 11:05:00"),
        ],
    )


def init_database(reset: bool = False, seed_demo: bool = True) -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    if reset and DB_PATH.exists():
        DB_PATH.unlink()

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(schema_sql)
        if seed_demo:
            seed_sample_data(conn)
        conn.commit()

    print(f"DB 초기화 완료: {DB_PATH}")


if __name__ == "__main__":
    import sys

    init_database(reset="--reset" in sys.argv)
