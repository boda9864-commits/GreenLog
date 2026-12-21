-- 그린로그(GreenLog) 데이터베이스 스키마 (SQLite)
-- Figma 5개 화면(홈 · 기록 등록 · AI 점검 · 성장 일지 · 커뮤니티)에 맞춘 테이블 설계
PRAGMA foreign_keys = ON;

-- 1. 사용자 (회원 및 추천 재배자 정보)
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nickname TEXT NOT NULL,                      -- 화면 표시 닉네임 (예: 김그린, 베란다농부, 초록집사)
    email TEXT UNIQUE NOT NULL,                  -- 로그인용 이메일
    password_hash TEXT NOT NULL DEFAULT '',      -- PBKDF2-SHA256 비밀번호 해시
    email_verified INTEGER NOT NULL DEFAULT 0,   -- 이메일 인증 여부 (0: 미인증, 1: 인증완료)
    region TEXT DEFAULT '',                      -- 선택: 지역(예: 익산시)
    avatar_path TEXT NOT NULL DEFAULT '',        -- 프로필 사진 경로
    bio TEXT NOT NULL DEFAULT '',                -- 자기소개
    is_public INTEGER NOT NULL DEFAULT 1,        -- 일지 공개 여부 (1: 공개, 0: 비공개)
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 1-1. 로그인 세션 (현재 로그인된 사용자 토큰 보관)
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 1-2. 이메일 인증번호 (회원가입 메일 인증 & 비밀번호 재설정 공용)
CREATE TABLE IF NOT EXISTS email_verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('signup', 'reset_password')),
    code TEXT NOT NULL,                          -- 6자리 인증번호
    expires_at TEXT NOT NULL,                    -- 만료 시각 (YYYY-MM-DD HH:MM:SS)
    used INTEGER NOT NULL DEFAULT 0,             -- 사용 여부 (0: 미사용, 1: 사용완료)
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 2. 작물 마스터 (MVP는 '방울토마토' 1종으로 시작, 추후 작물 확장 가능)
CREATE TABLE IF NOT EXISTS crops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,                   -- 예: '방울토마토'
    description TEXT NOT NULL DEFAULT '',
    care_guide TEXT NOT NULL DEFAULT ''
);

-- 3. 내가 키우는 작물 (홈 화면 '내 작물 카드' & 같은 작물 재배자 매칭)
CREATE TABLE IF NOT EXISTS user_crops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    crop_id INTEGER NOT NULL,
    nickname TEXT NOT NULL,                      -- 예: '방울토마토'
    location TEXT NOT NULL DEFAULT '베란다',      -- 재배 위치 (예: '베란다', '창가')
    started_at TEXT NOT NULL,                    -- 심은 날짜 (YYYY-MM-DD)
    growth_stage TEXT NOT NULL DEFAULT '생장기',  -- 예: '모종', '생장기', '개화기'
    hero_image_path TEXT NOT NULL DEFAULT '',    -- 홈 화면 대표 사진 경로
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (crop_id) REFERENCES crops(id) ON DELETE RESTRICT
);

-- 4. 성장 일지 (기록 등록 & 날짜별 성장 일지 타임라인)
CREATE TABLE IF NOT EXISTS growth_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_crop_id INTEGER NOT NULL,
    log_date TEXT NOT NULL,                      -- 기록 날짜 (YYYY-MM-DD)
    title TEXT NOT NULL DEFAULT '',              -- 홈 최근 기록 요약 제목
    image_path TEXT NOT NULL DEFAULT '',         -- 저장된 사진 파일 경로
    memo TEXT NOT NULL DEFAULT '',               -- 재배 메모
    watered INTEGER NOT NULL DEFAULT 0,          -- 물 주기 여부 (0: 안 줌, 1: 줌)
    watering_amount TEXT NOT NULL DEFAULT '',    -- 물 준 양 (예: 조금, 적당히, 흠뻑)
    care_tags TEXT NOT NULL DEFAULT '[]',        -- 기타 관리 태그 JSON (예: ["영양제", "순따기"])
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_crop_id) REFERENCES user_crops(id) ON DELETE CASCADE
);

-- 5. AI 잎 상태 보조 점검 결과 (체크리스트, 재촬영 안내, 참고용 고지 포함)
CREATE TABLE IF NOT EXISTS ai_inspections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    growth_log_id INTEGER NOT NULL UNIQUE,       -- 일지 1건당 AI 점검 최대 1건 (없으면 '점검하지 않음')
    status TEXT NOT NULL CHECK (status IN ('normal', 'caution', 'retake_needed')),
    badge_label TEXT NOT NULL,                   -- 예: 'AI 점검 · 확인 필요', 'AI 점검 · 특이사항 없음'
    headline TEXT NOT NULL,                      -- 예: '잎에 변색이 보여요'
    summary TEXT NOT NULL,                       -- 부제목/안내 (예: '표시된 잎의 가장자리를 직접 확인해 보세요.')
    check_items_json TEXT NOT NULL DEFAULT '[]', -- 확인할 사항 목록 (JSON 배열)
    guidance TEXT NOT NULL DEFAULT '',           -- 추가 촬영/관리 안내
    disclaimer TEXT NOT NULL DEFAULT '참고용 결과이며 병해를 확정하지 않습니다',
    raw_response TEXT DEFAULT '',                -- Vision AI API 원본 응답 보관용
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (growth_log_id) REFERENCES growth_logs(id) ON DELETE CASCADE
);

-- 6. 커뮤니티 게시글 (경험 공유 피드)
CREATE TABLE IF NOT EXISTS community_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    crop_id INTEGER NOT NULL,
    board_key TEXT NOT NULL DEFAULT 'custom',    -- 게시판 구분 (foliage, custom, succulent, herb_garden, market)
    price INTEGER,                               -- 장터 게시판 판매 가격 (원, NULL이면 미지정)
    market_status TEXT NOT NULL DEFAULT '',      -- 장터 거래 상태 ('판매중', '나눔', '가격 협의', '거래완료')
    growth_log_id INTEGER,                       -- 선택: 내 성장 일지를 공유할 때 연결
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    image_path TEXT NOT NULL DEFAULT '',
    likes_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (crop_id) REFERENCES crops(id) ON DELETE CASCADE,
    FOREIGN KEY (growth_log_id) REFERENCES growth_logs(id) ON DELETE SET NULL
);

-- 7. 커뮤니티 댓글
CREATE TABLE IF NOT EXISTS community_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (post_id) REFERENCES community_posts(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 7-1. 게시글 좋아요 기록 (사용자당 1회 제한 및 취소 토글)
CREATE TABLE IF NOT EXISTS post_likes (
    post_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (post_id, user_id),
    FOREIGN KEY (post_id) REFERENCES community_posts(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 8. 같은 작물 재배자 1:1 대화 메시지 (커뮤니티 '대화하기' 기능)
CREATE TABLE IF NOT EXISTS community_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id INTEGER NOT NULL,
    receiver_id INTEGER NOT NULL,
    crop_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (sender_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (receiver_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (crop_id) REFERENCES crops(id) ON DELETE CASCADE
);
