# 그린로그 (GreenLog)

작물 재배 초보자를 위한 **날짜별 성장 일지 + AI 잎 상태 보조 점검 + 같은 작물 재배자 커뮤니티** MVP 웹 애플리케이션입니다.

---

## 주요 기능

- **회원가입 / 로그인 / 비밀번호 찾기**: 이메일 6자리 인증번호 확인(Naver/Gmail SMTP 연동 및 로컬 시연 모드 지원), PBKDF2-SHA256 비밀번호 해시, DB 세션 기반 인증
- **홈 (`오늘의 재배 노트`)**: 내 작물(방울토마토) 재배 일수 및 최근 일지 요약
- **기록 등록 & AI 보조 점검**: 사진 업로드 + 메모 저장, Google Gemini Vision API(`google-genai`) 연동(API 연결 실패 시 거짓 정상 판정 없이 연결 오류 안내 및 점검 없이 저장 지원)
- **성장 일지 (`작은 변화의 기록`)**: 날짜순 타임라인과 점검 상태 배지 확인
- **커뮤니티 (`함께 키우는 토마토`)**: 같은 작물 재배자 매칭, 1:1 대화, 경험 공유 글/좋아요/댓글

---

## 프로젝트 구성

- `app.py` — FastAPI 웹 서버 및 REST API
- `db.py` — SQLite(`greenlog.db`) 조회·저장·인증 함수 모음
- `ai_inspector.py` — Google Gemini Vision API 연동 잎 상태 보조 점검 모듈
- `mailer.py` — SMTP 이메일 인증번호 발송 모듈
- `templates/index.html` & `static/styles.css` — Figma 디자인 기반 모바일 웹 UI
- `static/assets/` — 아이콘(SVG) 및 시연 사진(PNG) 에셋
- `schema.sql` & `init_db.py` — 10개 테이블 스키마 및 샘플 데이터 초기화 스크립트
- `.env.example` — Gemini API 키 및 SMTP 메일 설정 예시 파일

---

## 처음 실행하는 방법 (팀원용)

1. **가상환경 생성 및 패키지 설치**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

2. **환경 변수 파일(`.env`) 생성**

```bash
cp .env.example .env
```
`.env` 파일을 열어 `GEMINI_API_KEY`와 선택적으로 `SMTP_*` 값을 입력합니다. *(미설정 시에도 로그인/일지/커뮤니티 및 시연용 인증번호 확인이 동작합니다.)*

3. **DB 초기화 (`greenlog.db` 생성)**

```bash
.venv/bin/python init_db.py
```

4. **웹 서버 실행**

```bash
.venv/bin/uvicorn app:app --reload --port 8000
```

브라우저에서 `http://127.0.0.1:8000` 접속 *(체험 계정: `green@example.com` / 비밀번호: `1234`)*
