"""그린로그(GreenLog) SQLite 데이터베이스 접근 및 회원 인증 함수 모음."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any, Iterator

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = (
    Path(os.environ["GREENLOG_DATA_DIR"]).resolve()
    if os.environ.get("GREENLOG_DATA_DIR", "").strip()
    else BASE_DIR
)
DB_PATH = DATA_DIR / "greenlog.db"
ENV_PATH = BASE_DIR / ".env"

_SERIAL_PK_TABLES = {
    "users",
    "crops",
    "user_crops",
    "growth_logs",
    "ai_inspections",
    "community_messages",
    "community_posts",
    "community_comments",
    "email_verifications",
}


def get_database_url() -> str:
    """환경 변수 또는 `.env`에서 PostgreSQL DATABASE_URL을 읽어옵니다."""
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url and ENV_PATH.is_file():
        for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("DATABASE_URL="):
                url = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres_enabled() -> bool:
    """외부 PostgreSQL DB 사용 여부를 반환합니다."""
    return bool(get_database_url())

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]
PBKDF2_ITERATIONS = 100_000

DEFAULT_CROPS = [
    (
        "방울토마토",
        "베란다와 텃밭에서 키우기 좋은 대표 가정용 작물입니다.",
        "햇빛을 충분히 주고 겉흙이 마르면 물을 주세요.",
    ),
    (
        "상추",
        "성장 속도가 빨라 초보자도 쉽게 수확할 수 있는 잎채소입니다.",
        "시원하고 통풍이 잘되는 곳에서 겉흙이 마르지 않게 관리하세요.",
    ),
    (
        "고추",
        "따뜻한 햇빛을 좋아하며 열매가 맺히는 과정을 관찰하기 좋은 작물입니다.",
        "물을 과하게 주지 말고 꽃이 필 때 가볍게 흔들어 수분을 도와주세요.",
    ),
    (
        "바질",
        "향긋한 잎을 수시로 수확할 수 있는 대표적인 실내 허브입니다.",
        "햇빛이 잘 드는 창가에 두고 윗순을 따주면 풍성하게 자랍니다.",
    ),
    (
        "딸기",
        "하얀 꽃과 붉은 열매를 함께 감상할 수 있는 화분 인기 작물입니다.",
        "물빠짐이 좋은 흙을 사용하고 꽃이 필 때 붓이나 손으로 수정해 주세요.",
    ),
]

DEFAULT_CARE_TIPS: dict[str, dict[str, Any]] = {
    "방울토마토": {
        "watering": {
            "title": "물 주기",
            "summary": "겉흙 2~3cm가 마르면 오전에 듬뿍 주기",
            "points": [
                "손가락 한 마디 깊이의 흙이 말랐을 때 화분 밑으로 물이 빠질 만큼 충분히 주세요.",
                "잎이나 꽃에 직접 물을 뿌리지 말고 흙 표면에만 천천히 부어 곰팡이병을 예방하세요.",
                "열매가 익기 시작할 때 물을 너무 많이 주면 열매가 갈라질 수 있어 간격을 조금 늘려주세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "깊이 25~30cm 이상 큰 화분 + 배수층 확보",
            "points": [
                "모종 화분에서 본잎이 5~6장 이상 자라 뿌리가 밑구멍에 보이면 지름·깊이 25cm 이상 화분으로 옮기세요.",
                "바닥에 난석·마사토를 3cm 깔고 원예용 상토와 펄라이트(또는 훈탄)를 8:2 비율로 섞으면 배수가 좋아집니다.",
                "옮겨심은 직후에는 물을 듬뿍 주고 2~3일간 직사광선을 피한 반그늘에서 뿌리 활착을 도와주세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "하루 6시간 햇빛 · 곁순 제거 · 지지대 고정",
            "points": [
                "원줄기와 잎 사이에서 나오는 작은 새순(곁순)을 일찍 따줘야 큰 줄기와 열매로 영양이 집중됩니다.",
                "키가 30cm를 넘기면 지지대를 세우고 줄기를 8자 모양으로 느슨하게 묶어 쓰러짐을 막아주세요.",
                "노란 꽃이 피면 손가락으로 꽃대를 살살 톡톡 건드려 주면 실내에서도 열매가 잘 맺힙니다.",
            ],
        },
    },
    "상추": {
        "watering": {
            "title": "물 주기",
            "summary": "겉흙이 마르기 전, 촉촉함 유지하기",
            "points": [
                "상추는 뿌리가 얕고 수분 요구량이 커서 겉흙이 마르기 시작할 때 바로 물을 주는 것이 좋습니다.",
                "여름이나 따뜻한 실내에서는 아침 또는 해 진 뒤 서늘할 때 물을 주세요.",
                "화분 받침에 물이 고여 있으면 뿌리가 썩으니 10분 뒤 남은 물은 꼭 버려주세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "폭이 넓은 플랜터 · 15~20cm 간격 유지",
            "points": [
                "깊이보다 가로 폭이 넓은 직사각형 플랜터(깊이 15~20cm)가 여러 포기를 키우기에 알맞습니다.",
                "모종끼리 최소 15cm 간격을 두고 심어야 잎이 겹쳐 무르는 현상을 줄일 수 있습니다.",
                "물빠짐이 좋은 일반 채소용 상토를 쓰고, 뿌리흙이 부서지지 않게 통째로 옮겨심으세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "선선한 15~22°C · 아래 잎부터 수확",
            "points": [
                "고온에 약하므로 25°C가 넘어가면 직사광선을 피하고 창문을 열어 통풍을 자주 시켜주세요.",
                "수확할 때는 가운데 새순을 남기고 바깥쪽 큰 잎부터 떼어내면 계속 새 잎이 올라옵니다.",
                "햇빛이 너무 부족하면 줄기만 길게 자라(웃자람) 잎이 얇아지므로 밝은 창가나 베란다에 두세요.",
            ],
        },
    },
    "고추": {
        "watering": {
            "title": "물 주기",
            "summary": "과습 주의! 흙이 충분히 마른 뒤 주기",
            "points": [
                "고추는 물에 오래 잠겨 있으면 역병과 뿌리 썩음이 생기기 쉬워 겉흙이 바짝 마른 뒤 듬뿍 주세요.",
                "잎이 살짝 처지기 시작하거나 화분 무게가 가벼워졌을 때가 물 줄 타이밍입니다.",
                "꽃이 피고 열매가 커지는 시기에는 수분 부족으로 꽃이 떨어질 수 있으니 주기를 일정하게 맞추세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "배수구 넓은 깊은 화분 + 지지대 필수",
            "points": [
                "뿌리가 깊고 넓게 뻗으므로 지름·깊이 28cm 이상의 넉넉한 화분으로 갈아주는 것이 좋습니다.",
                "배수가 잘되도록 마사토·펄라이트를 20% 이상 섞고, 화분갈이 시 미리 지지대를 같이 꽂아 뿌리 손상을 막으세요.",
                "본격적인 열매가 달리기 전(심은 지 3~4주 무렵)에 최종 화분으로 옮겨주면 가장 튼튼하게 자랍니다.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "첫 갈래 아래 곁순 제거 · 통풍과 수정",
            "points": [
                "줄기가 Y자로 처음 갈라지는 지점 아래의 곁순과 첫 꽃 1~2개는 따주면 이후 수확량이 늘어납니다.",
                "실내에서는 바람이 적어 꽃가루가 잘 날리지 않으니 꽃이 필 때 가지를 살짝 흔들어 수분을 도와주세요.",
                "통풍이 나쁘면 진딧물·총채벌레가 생기기 쉬우니 잎 뒷면을 수시로 살펴보세요.",
            ],
        },
    },
    "바질": {
        "watering": {
            "title": "물 주기",
            "summary": "오전에 흙 중심으로, 잎이 시들기 전에",
            "points": [
                "겉흙이 마르면 오전에 흙에만 물을 듬뿍 주되, 저녁 늦게 주면 과습으로 줄기가 무를 수 있습니다.",
                "바질은 물이 부족하면 잎이 바로 축 처지지만 회복이 빠르므로 너무 늦지 않게 보충해 주세요.",
                "잎에 물방울이 오래 맺히면 검은 반점이 생길 수 있어 잎에 물이 닿지 않게 주는 것이 좋습니다.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "모종 1포기당 15cm 이상 화분 권장",
            "points": [
                "마트나 화원에서 여러 포기가 함께 심겨 온 경우 포기별로 나누어 지름 15~20cm 화분에 심어야 잘 큽니다.",
                "배수가 빠른 허브용 상토(상토 7 : 펄라이트/마사토 3)를 사용하면 뿌리 호흡이 원활합니다.",
                "화분갈이 직후에는 시든 아래 잎 몇 장을 정리해 수분 증발을 줄여주세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "윗순 따기(적심)로 풍성하게 키우기",
            "points": [
                "줄기 끝 윗순을 마디 위에서 잘라주면 양옆에서 새 줄기가 2갈래로 나와 수북한 모양이 됩니다.",
                "하얀 꽃대가 올라오면 잎의 향과 맛이 옅어지고 생장이 멈추므로 꽃대는 보이는 대로 잘라주세요.",
                "추위에 매우 약한 열대 허브이므로 15°C 이하로 내려가면 실내 따뜻한 창가로 들여놓으세요.",
            ],
        },
    },
    "딸기": {
        "watering": {
            "title": "물 주기",
            "summary": "건조도 과습도 금물 · 관부 물 고임 주의",
            "points": [
                "겉흙이 마르면 화분 가장자리로 물을 주어 새순이 나오는 가운데(관부)에 물이 고여 썩지 않게 하세요.",
                "꽃이 피고 열매가 커질 때는 수분이 많이 필요하므로 흙이 바짝 마르지 않게 2~3일 간격으로 점검하세요.",
                "열매가 젖은 흙에 직접 닿으면 곰팡이가 피기 쉬우므로 짚이나 바크 등으로 받쳐주면 좋습니다.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "관부(새순 중심)가 흙에 묻히지 않게 심기",
            "points": [
                "가장 중요한 점은 줄기와 뿌리가 만나는 가운데 볼록한 부분(관부)이 흙에 파묻히지 않고 살짝 드러나게 심는 것입니다.",
                "열매가 화분 밖으로 늘어질 수 있도록 깊이 20cm 안팎의 화분에 배수력이 좋은 흙(마사토·펄라이트 혼합)을 쓰세요.",
                "묵은 갈색 잎은 화분갈이할 때 정리하고 새 뿌리가 다치지 않게 기존 흙을 살짝만 털어 옮기세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "붓으로 인공수정 · 런너(기어가는 줄기) 정리",
            "points": [
                "실내에서는 벌이 없어 흰 꽃이 피면 부드러운 붓이나 면봉으로 꽃 가운데를 둥글게 쓸어 수정해 주세요.",
                "열매를 크게 키우려면 길게 뻗어 나오는 줄기(런너)와 시든 잎, 지나치게 작은 꽃봉오리는 정리해 주세요.",
                "햇빛과 밤낮 온도 차가 있을수록 당도가 높아지므로 낮에는 햇빛이 잘 드는 베란다에 두세요.",
            ],
        },
    },
    "몬스테라": {
        "watering": {
            "title": "물 주기",
            "summary": "속흙까지 반 이상 마르면 듬뿍 주기",
            "points": [
                "나무젓가락을 흙 깊숙이 찔러 보아 마른 흙만 묻어 나올 때 물을 듬뿍 주세요(여름 주 1회, 겨울 2주 1회 전후).",
                "과습에 약하므로 물 준 뒤 화분 받침의 물은 반드시 비워주세요.",
                "공기가 건조하면 잎 끝이 탈 수 있어 가끔 잎 앞뒷면을 젖은 천으로 닦아주거나 가볍게 분무해 주세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "1~2년에 한 번, 통기성 좋은 굵은 배합토",
            "points": [
                "봄~초여름(4~6월)에 기존 화분보다 지름 3~5cm 큰 화분으로 옮겨심는 것이 안전합니다.",
                "상토와 펄라이트, 바크(나무껍질)를 섞어 물과 공기가 잘 통하는 흙을 만들어 주세요.",
                "갈색 공기뿌리(기근)는 자르지 말고 화분 안쪽으로 넣어주거나 수태봉에 기대어 자라게 하세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "밝은 간접광 · 잎 닦기로 광합성 돕기",
            "points": [
                "직사광선은 잎을 태울 수 있으므로 커튼을 거친 밝은 간접광이 드는 실내에 두세요.",
                "잎에 먼지가 쌓이면 광합성과 호흡이 떨어지므로 젖은 극세사 천으로 한 달에 1~2번 닦아주세요.",
                "찢어진 잎이 안 나온다면 빛이 부족하거나 아직 어린 개체일 수 있으니 조금 더 밝은 자리로 옮겨보세요.",
            ],
        },
    },
    "다육이": {
        "watering": {
            "title": "물 주기",
            "summary": "잎이 살짝 쭈글할 때 소량~보통으로",
            "points": [
                "흙이 완전히 바짝 마르고 아래쪽 잎이 탄력을 잃어 살짝 쭈글쭈글해질 때 물을 주세요(보통 2~4주 간격).",
                "장마철이나 한여름 고온다습기·한겨울 영하권에는 물을 거의 끊고 건조하게 관리해야 무르지 않습니다.",
                "물방울이 잎 사이에 고이면 햇빛에 타거나 썩을 수 있으니 흙 가장자리에만 주세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "마사토 60% 이상 · 분갈이 후 5일 뒤 물 주기",
            "points": [
                "물빠짐이 생명이므로 배양토 3~4 : 마사토(또는 펄라이트·산야초) 6~7 비율의 다육 전용 흙을 사용하세요.",
                "화분갈이할 때 상처 난 잔뿌리는 가볍게 정리하고, 심은 바로 직후에는 물을 주지 마세요.",
                "뿌리 상처가 아문 뒤(약 5~7일 후)부터 첫 물을 주어야 무름병을 막을 수 있습니다.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "강한 햇빛과 통풍이 색감과 모양의 핵심",
            "points": [
                "햇빛과 바람이 부족하면 줄기가 길쭉해지는 웃자람이 생기므로 가장 밝고 바람이 통하는 창가에 두세요.",
                "무른 잎이나 말라비틀어진 하엽은 떼어내어 통풍을 확보하고 깍지벌레 서식을 예방하세요.",
                "겨울철 실내에서는 창문 바로 옆 냉기(5°C 이하)를 피하되 해는 충분히 받게 배치하세요.",
            ],
        },
    },
    "로즈마리": {
        "watering": {
            "title": "물 주기",
            "summary": "속흙까지 말랐을 때 듬뿍, 과습 엄금",
            "points": [
                "지중해 허브라 습한 것을 싫어합니다. 겉흙뿐 아니라 화분 속 3~4cm까지 마른 뒤 시원하게 주세요.",
                "물 마름에 예민할 때는 아래 잎이 마르지만, 반대로 물을 너무 자주 주면 뿌리가 금방 상합니다.",
                "물 주기 후 통풍이 잘되는 곳에 두어 화분 흙이 빠르게 숨 쉴 수 있게 해주세요.",
            ],
        },
        "repotting": {
            "title": "화분갈이",
            "summary": "통풍 좋은 토분 + 굵은 모래/마사토 혼합",
            "points": [
                "수분이 잘 증발하는 토분(테라코타 화분)에 심으면 과습 실패 확률을 크게 낮출 수 있습니다.",
                "상토 6 : 펄라이트·마사토 4 정도로 매우 배수가 좋은 흙을 사용하세요.",
                "뿌리가 화분 안에 꽉 차면 봄이나 가을에 한 치수 큰 화분으로 옮겨주세요.",
            ],
        },
        "growing": {
            "title": "사육·재배 팁",
            "summary": "충분한 직사광선과 맞바람 통풍이 생명",
            "points": [
                "실내 허브 중에서도 빛과 바람을 가장 많이 필요로 하므로 햇빛 잘 드는 베란다·창가가 적합합니다.",
                "줄기가 목질화되기 전에 위쪽 새순을 주기적으로 잘라 요리용으로 쓰면 옆가지가 풍성해집니다.",
                "잎에 흰 가루(흰가루병)가 보이면 즉시 통풍을 늘리고 감염된 가지를 잘라내세요.",
            ],
        },
    },
}

CARE_TIP_ALIASES = {
    "다육": "다육이",
    "선인장": "다육이",
    "스투키": "다육이",
    "토마토": "방울토마토",
    "방울 토마토": "방울토마토",
    "체리토마토": "방울토마토",
}

DEFAULT_FALLBACK_TIPS: dict[str, Any] = {
    "watering": {
        "title": "물 주기",
        "summary": "겉흙 2~3cm가 마르면 화분 밑까지 듬뿍",
        "points": [
            "달력 날짜보다 손가락으로 겉흙 2~3cm를 만져보고 말랐을 때 주는 것이 가장 정확합니다.",
            "물은 화분 아래 배수구로 조금 흘러나올 정도로 넉넉히 주고, 받침에 고인 물은 10분 뒤 비워주세요.",
            "겨울철이나 장마철에는 증발량이 줄어드니 평소보다 물 주는 간격을 늘려 과습을 예방하세요.",
        ],
    },
    "repotting": {
        "title": "화분갈이",
        "summary": "배수구로 뿌리가 보이면 1~2치수 큰 화분으로",
        "points": [
            "화분 바닥 구멍으로 뿌리가 삐져나오거나 물을 주어도 흙이 잘 스며들지 않으면 분갈이 시기입니다.",
            "화분 바닥에 난석·마사토로 배수층을 깔고, 상토에 펄라이트를 20% 정도 섞으면 뿌리가 잘 숨 쉽니다.",
            "분갈이 후에는 반그늘에서 2~3일 적응시킨 뒤 원래의 밝은 자리로 옮겨주세요.",
        ],
    },
    "growing": {
        "title": "사육·재배 팁",
        "summary": "밝은 간접광·하루 1회 환기·잎 뒷면 관찰",
        "points": [
            "식물 대부분은 정체된 공기에서 병해충이 생기기 쉬우니 하루 1번 이상 창문을 열어 공기를 순환시켜 주세요.",
            "시들거나 누렇게 변한 아래쪽 잎은 가위로 정리해 병균 번식과 불필요한 영양 소모를 줄여주세요.",
            "잎 앞면뿐 아니라 뒷면의 작은 반점·거미줄·날벌레 유무를 주 1회 확인하면 초기 대처가 쉬워집니다.",
        ],
    },
}


DEFAULT_FAILURE_CASES: dict[str, list[dict[str, Any]]] = {
    "방울토마토": [
        {
            "rank": 3,
            "title": "꽃이 피고 그냥 떨어져요 (낙화)",
            "cause": "실내 통풍·수분 부족 또는 질소 비료 과다",
            "tip": "꽃이 피면 손가락으로 꽃대를 가볍게 톡톡 흔들어 인공수분을 도와주세요.",
        },
        {
            "rank": 2,
            "title": "열매 밑부분이 까맣게 썩어요 (배꼽썩음병)",
            "cause": "건조·과습 반복으로 칼슘 흡수가 막힘",
            "tip": "흙을 일정하게 촉촉히 유지하고 열매 맺힐 때 칼슘 영양제를 보충해 주세요.",
        },
        {
            "rank": 1,
            "title": "줄기만 길쭉하고 열매가 안 열려요 (웃자람·과습)",
            "cause": "햇빛 부족과 잦은 물주기로 뿌리가 약해짐",
            "tip": "하루 6시간 이상 햇빛을 보여주고 겉흙이 마른 뒤 물을 주세요.",
        },
    ],
    "상추": [
        {
            "rank": 3,
            "title": "잎 끝이 갈색으로 타들어가요 (팁번 현상)",
            "cause": "환기 부족과 급격한 수분 변화로 칼슘 이동이 멈춤",
            "tip": "통풍을 자주 시키고 한낮 직사광선과 급격한 건조를 피해 주세요.",
        },
        {
            "rank": 2,
            "title": "갑자기 키만 쑥 크고 잎이 써져요 (추대)",
            "cause": "높은 온도와 긴 낮 시간으로 꽃대가 올라옴",
            "tip": "25도 이상 고온을 피하고 서늘하고 바람이 잘 통하는 곳에 두세요.",
        },
        {
            "rank": 1,
            "title": "줄기 밑둥이 물러지며 쓰러져요 (과습·무름병)",
            "cause": "물빠짐 불량 또는 잎 사이 물 고임으로 뿌리 부패",
            "tip": "물은 잎이 아닌 흙에만 주고 배수 구멍과 마사토 배수를 확보하세요.",
        },
    ],
    "고추": [
        {
            "rank": 3,
            "title": "잎 뒷면에 진딧물·응애가 생겨 말려요",
            "cause": "건조하고 통풍이 안 되는 실내 환경",
            "tip": "잎 뒷면을 수시로 확인하고 분무·환기로 건조함을 줄여주세요.",
        },
        {
            "rank": 2,
            "title": "열매에 갈색 둥근 반점이 번져요 (탄저·배꼽썩음)",
            "cause": "물 튈 때 포자 전염 또는 수분 불균형",
            "tip": "잎에 물이 튀지 않게 흙에만 물을 주고 상한 열매는 바로 떼어내세요.",
        },
        {
            "rank": 1,
            "title": "꽃이 안 피거나 잎이 우수수 떨어져요 (과습·일조 부족)",
            "cause": "잦은 물주기로 뿌리 호흡 저하 및 햇빛 부족",
            "tip": "겉흙이 충분히 마른 뒤 물을 주고 하루 6시간 이상 햇빛을 확보하세요.",
        },
    ],
    "바질": [
        {
            "rank": 3,
            "title": "꽃대가 올라오며 잎이 작고 질겨져요",
            "cause": "개화기로 넘어가며 영양이 꽃으로 쏠림",
            "tip": "꽃대가 보이면 바로 순지르기(적심)로 잘라 새 곁순을 유도하세요.",
        },
        {
            "rank": 2,
            "title": "잎이 검게 변하며 축 처져요 (저온·냉해)",
            "cause": "10도 이하 찬 바람이나 에어컨 직풍 노출",
            "tip": "실내 18~25도를 유지하고 야간 창가 냉기를 피해 주세요.",
        },
        {
            "rank": 1,
            "title": "줄기 아래부터 검게 썩으며 시들어요 (과습)",
            "cause": "배수 불량과 잦은 물주기로 뿌리가 숨을 못 쉼",
            "tip": "겉흙이 바짝 마른 걸 확인한 뒤 물을 주고 화분 받침 물은 바로 비워주세요.",
        },
    ],
    "딸기": [
        {
            "rank": 3,
            "title": "꽃은 피는데 열매가 찌그러지거나 안 커요",
            "cause": "실내에 벌·바람이 없어 수정이 고르게 안 됨",
            "tip": "부드러운 붓이나 면봉으로 꽃 수술을 살살 문질러 인공수분해 주세요.",
        },
        {
            "rank": 2,
            "title": "열매와 잎에 회색 곰팡이가 피어요 (잿빛곰팡이병)",
            "cause": "과습·통풍 부족 환경에서 열매가 젖은 흙에 닿음",
            "tip": "열매 아래 짚·깔개를 두어 흙 접촉을 막고 자주 환기하세요.",
        },
        {
            "rank": 1,
            "title": "새잎이 검게 마르며 포기 전체가 시들어요 (과습·뿌리썩음)",
            "cause": "줄기 중심(관부)이 깊게 묻히거나 물이 고임",
            "tip": "관부가 흙 위로 살짝 나오게 심고 겉흙이 마른 뒤 물을 주세요.",
        },
    ],
}

DEFAULT_FALLBACK_FAILURES: list[dict[str, Any]] = [
    {
        "rank": 3,
        "title": "새잎이 작고 줄기가 가늘게 웃자라요",
        "cause": "햇빛 부족과 통풍 정체",
        "tip": "밝은 창가로 옮기고 하루 1~2회 창문을 열어 공기를 순환시켜 주세요.",
    },
    {
        "rank": 2,
        "title": "잎 끝이 갈색으로 마르거나 말려요",
        "cause": "실내 건조 또는 비료 과다",
        "tip": "물주기 간격을 일정하게 유지하고 영양제는 권장량의 절반만 주세요.",
    },
    {
        "rank": 1,
        "title": "잎이 누렇게 처지며 뿌리가 썩어요 (과습)",
        "cause": "겉흙이 마르기 전에 반복해서 물을 줌",
        "tip": "손가락 한 마디 깊이가 보송하게 마른 뒤 배수구로 물이 흐를 때까지 주세요.",
    },
]


CROP_GROWTH_MILESTONES: dict[str, list[tuple[int, str, str]]] = {
    "방울토마토": [
        (1, "0cm (씨앗 상태)", "파종·매립기"),
        (5, "0cm (수분 흡수)", "발아 대기기"),
        (10, "약 1~3cm", "발아·떡잎 출현기"),
        (20, "약 3~5cm", "떡잎 전개·초기 유묘기"),
        (35, "약 5~15cm", "본잎 생장기"),
        (60, "약 15~30cm+", "생장·개화 준비기"),
        (9999, "약 30~50cm+", "개화·결실기"),
    ],
    "상추": [
        (1, "0cm (씨앗 상태)", "파종·매립기"),
        (4, "0cm (수분 흡수)", "발아 대기기"),
        (7, "약 1~2cm", "발아·떡잎 출현기"),
        (14, "약 2~4cm", "떡잎 전개·초기 유묘기"),
        (25, "약 5~10cm", "본잎 생장기"),
        (35, "약 10~15cm", "수확 준비기"),
        (9999, "약 15~20cm+", "연속 수확기"),
    ],
    "고추": [
        (1, "0cm (씨앗 상태)", "파종·매립기"),
        (9, "0cm (수분 흡수)", "발아 대기기"),
        (14, "약 1~3cm", "발아·떡잎 출현기"),
        (28, "약 3~7cm", "떡잎 전개·초기 유묘기"),
        (50, "약 7~20cm", "본잎 생장기"),
        (75, "약 20~40cm+", "생장·개화 준비기"),
        (9999, "약 40~60cm+", "개화·결실기"),
    ],
    "바질": [
        (1, "0cm (씨앗 상태)", "파종·매립기"),
        (5, "0cm (점액질 형성)", "발아 대기기"),
        (10, "약 1~2cm", "발아·떡잎 출현기"),
        (20, "약 2~5cm", "떡잎 전개·초기 유묘기"),
        (35, "약 5~12cm", "본잎 생장기"),
        (50, "약 12~20cm", "생장·순지르기 시기"),
        (9999, "약 20~35cm+", "수확·풍성 생장기"),
    ],
    "딸기": [
        (1, "0cm (씨앗 상태)", "파종·배치기"),
        (14, "0cm (수분 흡수)", "발아 대기기"),
        (28, "약 0.5~1cm", "발아·떡잎 출현기"),
        (45, "약 1~3cm", "떡잎 전개·초기 유묘기"),
        (75, "약 3~7cm", "본잎 생장기"),
        (120, "약 7~15cm", "생장·화아분화 준비기"),
        (9999, "약 15~25cm+", "개화·결실기"),
    ],
}

DEFAULT_GROWTH_MILESTONES: list[tuple[int, str, str]] = [
    (5, "0cm (발아 준비 중)", "발아 대기 · 뿌리 내림 시기"),
    (14, "약 1~4cm", "새싹 출현 · 떡잎기"),
    (35, "약 6~15cm", "본격 생장 · 잎 수 증가기"),
    (60, "약 18~30cm", "줄기·가지 충실화 시기"),
    (9999, "약 30cm+", "성숙 · 안정 관리기"),
]


def get_expected_growth_for_day(crop_name: str, day_number: int) -> dict[str, str]:
    """작물명과 재배 일차에 해당하는 평균 성장 크기·생장 단계를 반환합니다."""
    clean_name = (crop_name or "").strip()
    resolved_key = clean_name if clean_name in CROP_GROWTH_MILESTONES else CARE_TIP_ALIASES.get(clean_name, "")
    if not resolved_key:
        for key in CROP_GROWTH_MILESTONES:
            if key in clean_name:
                resolved_key = key
                break
    milestones = CROP_GROWTH_MILESTONES.get(resolved_key, DEFAULT_GROWTH_MILESTONES)
    safe_day = max(1, int(day_number or 1))
    for max_day, height, stage in milestones:
        if safe_day <= max_day:
            return {"height": height, "stage": stage}
    _, height, stage = milestones[-1]
    return {"height": height, "stage": stage}


def get_crop_care_tips(crop_name: str, growth_stage: str = "") -> dict[str, Any]:
    """작물명과 현재 생장 단계에 맞는 물 주기·화분갈이·사육 팁을 반환합니다."""
    clean_name = (crop_name or "").strip()
    resolved_key = clean_name
    if resolved_key not in DEFAULT_CARE_TIPS:
        resolved_key = CARE_TIP_ALIASES.get(clean_name, "")
    if not resolved_key:
        for key in DEFAULT_CARE_TIPS:
            if key in clean_name:
                resolved_key = key
                break

    if resolved_key and resolved_key in DEFAULT_CARE_TIPS:
        base = DEFAULT_CARE_TIPS[resolved_key]
        failures = DEFAULT_FAILURE_CASES.get(resolved_key, DEFAULT_FALLBACK_FAILURES)
        is_fallback = False
    else:
        base = DEFAULT_FALLBACK_TIPS
        failures = DEFAULT_FALLBACK_FAILURES
        is_fallback = True

    stage_text = (growth_stage or "").strip()
    stage_note = ""
    if "모종" in stage_text:
        stage_note = "현재 '모종' 단계예요. 뿌리가 자리 잡을 때까지 강한 직사광선과 과습만 주의해 주세요."
    elif "개화" in stage_text or "꽃" in stage_text:
        stage_note = "현재 '개화기'예요. 물 부족이나 과습 시 꽃이 떨어질 수 있으니 일정한 수분과 통풍을 유지하세요."
    elif "수확" in stage_text or "열매" in stage_text:
        stage_note = "현재 '수확·결실' 단계예요. 묵은 잎을 정리해 통풍을 확보하고 규칙적으로 수확해 주세요."
    elif stage_text:
        stage_note = f"현재 '{stage_text}' 단계예요. 일조량과 겉흙 마름 상태를 보며 변화를 일지로 기록해 보세요."

    return {
        "crop_name": clean_name or "내 식물",
        "is_custom_fallback": is_fallback,
        "stage_note": stage_note,
        "watering": base["watering"],
        "repotting": base["repotting"],
        "growing": base["growing"],
        "failures": failures,
    }


def _translate_sql_for_postgres(sql: str) -> tuple[str, bool]:
    """SQLite 스타일 쿼리를 PostgreSQL(psycopg) 호환 SQL로 변환합니다."""
    pg_sql = sql.replace("?", "%s")
    upper = pg_sql.lstrip().upper()
    if upper.startswith("INSERT OR IGNORE INTO CROPS"):
        pg_sql = re.sub(
            r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+",
            "INSERT INTO ",
            pg_sql,
            flags=re.IGNORECASE,
        )
        pg_sql = pg_sql.rstrip().rstrip(";") + " ON CONFLICT (name) DO NOTHING"
        return pg_sql, False
    if upper.startswith("INSERT OR IGNORE INTO"):
        pg_sql = re.sub(
            r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+",
            "INSERT INTO ",
            pg_sql,
            flags=re.IGNORECASE,
        )
        pg_sql = pg_sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        return pg_sql, False

    m = re.match(r"^\s*INSERT\s+INTO\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", pg_sql, flags=re.IGNORECASE)
    if (
        m
        and m.group(1).lower() in _SERIAL_PK_TABLES
        and "RETURNING" not in upper
        and "ON CONFLICT" not in upper
    ):
        pg_sql = pg_sql.rstrip().rstrip(";") + " RETURNING id"
        return pg_sql, True
    return pg_sql, False


class _PgCursorWrapper:
    """psycopg 커서를 sqlite3.Cursor와 동일한 인터페이스로 감쌉니다."""

    def __init__(self, cur: Any) -> None:
        self._cur = cur
        self.lastrowid: int | None = None
        self.rowcount: int = 0

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> "_PgCursorWrapper":
        pg_sql, returns_id = _translate_sql_for_postgres(sql)
        self._cur.execute(pg_sql, params)
        self.rowcount = self._cur.rowcount
        if returns_id:
            row = self._cur.fetchone()
            self.lastrowid = int(row["id"]) if row and "id" in row else None
        else:
            self.lastrowid = None
        return self

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> "_PgCursorWrapper":
        pg_sql, _ = _translate_sql_for_postgres(sql)
        if pg_sql.endswith(" RETURNING id"):
            pg_sql = pg_sql[: -len(" RETURNING id")]
        self._cur.executemany(pg_sql, seq)
        self.rowcount = self._cur.rowcount
        return self

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()


class _PgConnWrapper:
    """psycopg 연결을 sqlite3.Connection과 동일한 인터페이스로 감쌉니다."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def cursor(self) -> _PgCursorWrapper:
        return _PgCursorWrapper(self._conn.cursor(row_factory=dict_row))

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _PgCursorWrapper:
        cur = self.cursor()
        return cur.execute(sql, params)

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> _PgCursorWrapper:
        cur = self.cursor()
        return cur.executemany(sql, seq)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def get_conn() -> Iterator[Any]:
    """DATABASE_URL이 있으면 PostgreSQL, 없으면 로컬 SQLite 연결을 엽니다."""
    db_url = get_database_url()
    if db_url:
        if psycopg is None:
            raise RuntimeError("psycopg 패키지가 설치되어 있지 않습니다.")
        raw_conn = psycopg.connect(db_url, row_factory=dict_row)
        conn = _PgConnWrapper(raw_conn)
        try:
            yield conn
        finally:
            conn.close()
        return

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
    """기존 DB 데이터를 유지한 채 회원가입/로그인/관리용 컬럼과 테이블을 보강합니다."""
    use_pg = is_postgres_enabled()
    if not use_pg and not DB_PATH.exists():
        return
    with get_conn() as conn:
        if use_pg:
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified INTEGER NOT NULL DEFAULT 1")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_public INTEGER NOT NULL DEFAULT 1")
            conn.execute("ALTER TABLE growth_logs ADD COLUMN IF NOT EXISTS watered INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE growth_logs ADD COLUMN IF NOT EXISTS watering_amount TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE growth_logs ADD COLUMN IF NOT EXISTS care_tags TEXT NOT NULL DEFAULT '[]'")
            conn.execute("ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS board_key TEXT NOT NULL DEFAULT 'custom'")
            conn.execute("ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS price INTEGER")
            conn.execute("ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS market_status TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS uploaded_files (
                    filename TEXT PRIMARY KEY,
                    content_type TEXT NOT NULL DEFAULT 'image/jpeg',
                    data BYTEA NOT NULL,
                    created_at TEXT NOT NULL DEFAULT TO_CHAR(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')
                )
                """
            )
            for crop_name, desc, guide in DEFAULT_CROPS:
                conn.execute(
                    "INSERT OR IGNORE INTO crops (name, description, care_guide) VALUES (?, ?, ?)",
                    (crop_name, desc, guide),
                )
            conn.commit()
            return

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
        if "bio" not in cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN bio TEXT NOT NULL DEFAULT ''"
            )
        if "is_public" not in cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_public INTEGER NOT NULL DEFAULT 1"
            )

        post_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(community_posts)").fetchall()
        }
        if "board_key" not in post_cols:
            conn.execute(
                "ALTER TABLE community_posts ADD COLUMN board_key TEXT NOT NULL DEFAULT 'custom'"
            )
        if "price" not in post_cols:
            conn.execute(
                "ALTER TABLE community_posts ADD COLUMN price INTEGER"
            )
        if "market_status" not in post_cols:
            conn.execute(
                "ALTER TABLE community_posts ADD COLUMN market_status TEXT NOT NULL DEFAULT ''"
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

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS post_likes (
                post_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                PRIMARY KEY (post_id, user_id),
                FOREIGN KEY (post_id) REFERENCES community_posts(id) ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )

        # 기본 지원 작물 목록 보강 (기존 작물은 유지)
        for crop_name, desc, guide in DEFAULT_CROPS:
            conn.execute(
                "INSERT OR IGNORE INTO crops (name, description, care_guide) VALUES (?, ?, ?)",
                (crop_name, desc, guide),
            )

        log_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(growth_logs)").fetchall()
        }
        if "watered" not in log_cols:
            conn.execute(
                "ALTER TABLE growth_logs ADD COLUMN watered INTEGER NOT NULL DEFAULT 0"
            )
        if "watering_amount" not in log_cols:
            conn.execute(
                "ALTER TABLE growth_logs ADD COLUMN watering_amount TEXT NOT NULL DEFAULT ''"
            )
        if "care_tags" not in log_cols:
            conn.execute(
                "ALTER TABLE growth_logs ADD COLUMN care_tags TEXT NOT NULL DEFAULT '[]'"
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


def ensure_demo_user() -> dict[str, Any]:
    """체험 계정(김그린 / green@example.com)이 없으면 생성하고 기본 작물·일지를 채워 반환합니다."""
    existing = authenticate_user("green@example.com", "1234")
    if existing is not None:
        return existing

    if not user_exists_by_email("green@example.com"):
        user_id = create_user(
            nickname="김그린",
            email="green@example.com",
            password="1234",
            region="익산시",
            email_verified=1,
        )
        update_user_profile(
            user_id=user_id,
            nickname="김그린",
            region="익산시",
            bio="베란다에서 방울토마토를 키우고 있어요!",
            is_public=True,
        )
        started = (date.today() - timedelta(days=24)).isoformat()
        uc_id = add_user_crop(
            user_id=user_id,
            crop_name="방울토마토",
            nickname="방울토마토",
            location="베란다",
            started_at=started,
            growth_stage="본잎 생장기",
        )
        save_growth_log_with_inspection(
            user_crop_id=uc_id,
            log_date=(date.today() - timedelta(days=14)).isoformat(),
            image_path="",
            memo="떡잎이 예쁘게 올라왔어요.",
            inspection=None,
            watered=True,
            watering_amount="조금",
        )
        save_growth_log_with_inspection(
            user_crop_id=uc_id,
            log_date=date.today().isoformat(),
            image_path="",
            memo="본잎이 무럭무럭 자라고 있어요!",
            inspection=None,
            watered=True,
            watering_amount="적당히",
        )
    else:
        update_user_password("green@example.com", "1234")

    user = authenticate_user("green@example.com", "1234")
    assert user is not None
    return user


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


def format_today_label() -> str:
    """오늘 날짜를 '12월 17일 목요일' 형식으로 반환합니다."""
    today = date.today()
    return f"{today.month}월 {today.day}일 {WEEKDAY_KO[today.weekday()]}요일"


def compute_days_elapsed(started_at: str, target_date: str | None = None) -> int:
    """심은 날짜부터 오늘(또는 특정 날짜)까지의 일차를 계산합니다."""
    try:
        start = datetime.strptime(started_at, "%Y-%m-%d").date()
        end = (
            datetime.strptime(target_date, "%Y-%m-%d").date()
            if target_date
            else date.today()
        )
    except ValueError:
        return 1
    return max(1, (end - start).days)


def _format_relative_time(created_at: str) -> str:
    """게시글 작성 시각을 현재 시각 기준으로 읽기 쉽게 변환합니다."""
    try:
        dt = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
        diff_seconds = int((datetime.now() - dt).total_seconds())
        if diff_seconds < 60:
            return "방금 전"
        diff_minutes = diff_seconds // 60
        if diff_minutes < 60:
            return f"{diff_minutes}분 전"
        diff_hours = diff_minutes // 60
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


COMMUNITY_BOARDS: list[dict[str, str]] = [
    {
        "key": "foliage",
        "label": "관엽·열대식물",
        "badge": "메인",
        "eyebrow": "메인 커뮤니티",
        "title": "관엽·열대식물 모임",
        "description": "몬스테라, 필로덴드론, 고무나무 등 실내 관엽식물 이야기를 나눠보세요.",
    },
    {
        "key": "custom",
        "label": "맞춤 게시판",
        "badge": "자동매칭",
        "eyebrow": "내 식물 자동매칭",
        "title": "함께 키우는 맞춤 모임",
        "description": "내가 키우는 식물과 같은 작물을 기르는 재배자들과 경험을 나눠요.",
    },
    {
        "key": "succulent",
        "label": "다육·선인장",
        "badge": "",
        "eyebrow": "건조·햇빛 관리",
        "title": "다육·선인장 모임",
        "description": "물주기 간격, 잎꽂이, 통풍 관리 노하우를 공유해요.",
    },
    {
        "key": "herb_garden",
        "label": "허브·베란다 텃밭",
        "badge": "",
        "eyebrow": "수확의 즐거움",
        "title": "허브·베란다 텃밭 모임",
        "description": "바질, 로즈마리, 상추, 방울토마토 등 텃밭 재배 이야기를 나눠요.",
    },
    {
        "key": "market",
        "label": "장터 게시판",
        "badge": "",
        "eyebrow": "식물·용품 나눔",
        "title": "그린로그 장터 게시판",
        "description": "모종, 삽수, 화분, 원예용품 나눔과 거래 이야기를 올려보세요.",
    },
]
COMMUNITY_BOARD_KEYS = {b["key"] for b in COMMUNITY_BOARDS}
DEFAULT_COMMUNITY_BOARD = "foliage"


def normalize_board_key(board_key: str | None) -> str:
    clean = (board_key or "").strip().lower()
    return clean if clean in COMMUNITY_BOARD_KEYS else DEFAULT_COMMUNITY_BOARD


def get_app_bootstrap(
    user_id: int | None = None,
    active_crop_id: int | None = None,
    board_key: str | None = None,
) -> dict[str, Any]:
    """로그인 여부에 따라 초기 화면 데이터를 반환합니다."""
    today_iso = date.today().isoformat()
    today_label = format_today_label()
    active_board = normalize_board_key(board_key)
    if user_id is None:
        return {
            "authenticated": False,
            "me": None,
            "today_iso": today_iso,
            "today_label": today_label,
            "my_crop": None,
            "my_crops": [],
            "available_crops": [],
            "logs": [],
            "latest_inspected_log": None,
            "growers": [],
            "posts": [],
            "community_boards": COMMUNITY_BOARDS,
            "active_board": active_board,
        }

    with get_conn() as conn:
        me_row = conn.execute(
            "SELECT id, nickname, email, region, avatar_path, bio, is_public FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if me_row is None:
            return get_app_bootstrap(None)
        me = dict(me_row)
        me["avatar_url"] = _normalize_asset_url(me.get("avatar_path"))
        me["bio"] = me.get("bio") or ""
        me["is_public"] = bool(me.get("is_public", 1))

        crop_rows = conn.execute(
            """
            SELECT uc.id, uc.user_id, uc.crop_id, uc.nickname, uc.location,
                   uc.started_at, uc.growth_stage, uc.hero_image_path,
                   c.name AS crop_name
            FROM user_crops uc
            JOIN crops c ON uc.crop_id = c.id
            WHERE uc.user_id = ?
            ORDER BY uc.id ASC
            """,
            (me["id"],),
        ).fetchall()

        my_crops: list[dict[str, Any]] = []
        for row in crop_rows:
            item = dict(row)
            item["days_elapsed"] = compute_days_elapsed(item["started_at"])
            item["started_at_label"] = format_short_month_day(item["started_at"])
            item["hero_image_url"] = _normalize_asset_url(
                item["hero_image_path"] or ""
            )
            item["care_tips"] = get_crop_care_tips(
                item["crop_name"], item.get("growth_stage", "")
            )
            item["expected_growth"] = get_expected_growth_for_day(
                item["crop_name"], item["days_elapsed"]
            )
            my_crops.append(item)

        my_crop = None
        if active_crop_id is not None:
            my_crop = next((c for c in my_crops if c["id"] == active_crop_id), None)
        if my_crop is None and my_crops:
            my_crop = my_crops[0]

        available_crops = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, description, care_guide FROM crops ORDER BY id ASC"
            ).fetchall()
        ]

        if my_crop is not None:
            logs = list_growth_logs(conn, my_crop["id"], my_crop["started_at"], my_crop["crop_name"])
            latest_inspected = next(
                (log for log in logs if log["inspection"] is not None),
                None,
            )
            growers = list_recommended_growers(conn, me["id"], my_crop["crop_id"])
        else:
            logs = []
            latest_inspected = None
            growers = []

        if active_board == "custom":
            posts = (
                list_community_posts(conn, my_crop["crop_id"], me["id"], board_key="custom")
                if my_crop is not None
                else []
            )
        else:
            posts = list_community_posts(conn, None, me["id"], board_key=active_board)

    return {
        "authenticated": True,
        "me": me,
        "today_iso": today_iso,
        "today_label": today_label,
        "my_crop": my_crop,
        "my_crops": my_crops,
        "available_crops": available_crops,
        "logs": logs,
        "latest_inspected_log": latest_inspected,
        "growers": growers,
        "posts": posts,
        "community_boards": COMMUNITY_BOARDS,
        "active_board": active_board,
    }


def add_user_crop(
    user_id: int,
    crop_name: str,
    nickname: str = "",
    location: str = "베란다",
    started_at: str | None = None,
    growth_stage: str = "모종",
    hero_image_path: str = "",
) -> int:
    """사용자의 내 작물 목록에 새 식물을 추가합니다 (목록에 없는 식물도 자동 등록)."""
    clean_crop = crop_name.strip()
    if not clean_crop:
        raise ValueError("식물 이름을 입력해 주세요.")
    clean_nickname = nickname.strip() or clean_crop
    clean_location = location.strip() or "베란다"
    clean_started = (started_at or "").strip() or date.today().isoformat()
    clean_stage = growth_stage.strip() or "모종"
    clean_hero = hero_image_path.strip()

    with get_conn() as conn:
        cur = conn.cursor()
        crop_row = cur.execute(
            "SELECT id FROM crops WHERE lower(name) = lower(?) LIMIT 1",
            (clean_crop,),
        ).fetchone()
        if crop_row is None:
            cur.execute(
                "INSERT INTO crops (name, description, care_guide) VALUES (?, ?, ?)",
                (
                    clean_crop,
                    f"사용자가 직접 등록한 {clean_crop} 작물입니다.",
                    "햇빛, 물주기, 잎의 변화를 꾸준히 기록해 보세요.",
                ),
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
                clean_nickname,
                clean_location,
                clean_started,
                clean_stage,
                clean_hero,
            ),
        )
        new_id = int(cur.lastrowid)
        conn.commit()
    return new_id


def update_user_crop(
    user_id: int,
    user_crop_id: int,
    nickname: str,
    location: str,
    started_at: str,
    growth_stage: str,
    hero_image_path: str | None = None,
) -> bool:
    """내 작물 정보(애칭, 위치, 심은 날짜, 생장 단계, 대표 사진)를 수정합니다."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, hero_image_path FROM user_crops WHERE id = ? AND user_id = ?",
            (user_crop_id, user_id),
        ).fetchone()
        if row is None:
            return False
        next_hero = hero_image_path if hero_image_path else row["hero_image_path"]
        conn.execute(
            """
            UPDATE user_crops
            SET nickname = ?, location = ?, started_at = ?, growth_stage = ?, hero_image_path = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                nickname.strip() or "내 식물",
                location.strip() or "베란다",
                started_at.strip() or date.today().isoformat(),
                growth_stage.strip() or "생장기",
                next_hero,
                user_crop_id,
                user_id,
            ),
        )
        conn.commit()
    return True


def delete_user_crop(user_id: int, user_crop_id: int) -> tuple[bool, str]:
    """내 작물을 삭제합니다."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM user_crops WHERE id = ? AND user_id = ?",
            (user_crop_id, user_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return False, "삭제할 식물을 찾을 수 없습니다."
    return True, "ok"


def user_owns_crop(user_id: int, user_crop_id: int) -> bool:
    """해당 작물 ID가 현재 로그인한 사용자의 소유인지 확인합니다."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_crops WHERE id = ? AND user_id = ?",
            (user_crop_id, user_id),
        ).fetchone()
    return row is not None


def _normalize_care_tags(raw: str | list[str] | None) -> list[str]:
    """관리 태그 문자열(JSON/쉼표구분) 또는 리스트를 중복 없는 문자열 목록으로 정리합니다."""
    if raw is None:
        return []
    items: list[Any]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                items = parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                items = [part.strip() for part in text.split(",")]
        else:
            items = [part.strip() for part in text.split(",")]
    else:
        return []

    seen: set[str] = set()
    cleaned: list[str] = []
    for item in items:
        label = str(item or "").strip()
        if label and label not in seen:
            seen.add(label)
            cleaned.append(label)
    return cleaned


def list_growth_logs(
    conn: sqlite3.Connection, user_crop_id: int, started_at: str, crop_name: str = ""
) -> list[dict[str, Any]]:
    """성장 일지와 연결된 AI 점검 결과를 최신 날짜순으로 반환합니다."""
    rows = conn.execute(
        """
        SELECT gl.id, gl.user_crop_id, gl.log_date, gl.title, gl.image_path, gl.memo, gl.created_at,
               gl.watered, gl.watering_amount, gl.care_tags,
               ai.id AS ai_id, ai.status AS ai_status, ai.badge_label AS ai_badge_label,
               ai.headline AS ai_headline, ai.summary AS ai_summary,
               ai.check_items_json AS ai_check_items_json,
               ai.guidance AS ai_guidance, ai.disclaimer AS ai_disclaimer,
               ai.raw_response AS ai_raw_response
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
            try:
                raw_data = json.loads(item.get("ai_raw_response") or "{}")
                if not isinstance(raw_data, dict):
                    raw_data = {}
            except json.JSONDecodeError:
                raw_data = {}
            inspection = {
                "id": item["ai_id"],
                "status": item["ai_status"],
                "badge_label": item["ai_badge_label"],
                "headline": item["ai_headline"],
                "summary": item["ai_summary"],
                "suspected_conditions": raw_data.get("suspected_conditions", []),
                "cause_and_environment": raw_data.get("cause_and_environment", ""),
                "check_items": check_items,
                "action_guide": raw_data.get("action_guide", []),
                "guidance": item["ai_guidance"],
                "disclaimer": item["ai_disclaimer"],
                "analysis_source": raw_data.get("analysis_source", ""),
            }

        day_num = compute_days_elapsed(started_at, item["log_date"])
        result.append(
            {
                "id": item["id"],
                "user_crop_id": item["user_crop_id"],
                "log_date": item["log_date"],
                "date_label": format_korean_date(item["log_date"]),
                "short_date_label": format_short_month_day(item["log_date"]),
                "day_number": day_num,
                "expected_growth": get_expected_growth_for_day(crop_name, day_num),
                "title": item["title"] or (item["memo"][:18] + ("..." if len(item["memo"]) > 18 else "")),
                "image_path": item["image_path"],
                "image_url": _normalize_asset_url(item["image_path"]),
                "memo": item["memo"],
                "watered": bool(item.get("watered")),
                "watering_amount": item.get("watering_amount") or "",
                "care_tags": _normalize_care_tags(item.get("care_tags")),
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
        SELECT u.id AS user_id, u.nickname, u.avatar_path, u.bio, u.is_public,
               uc.location, uc.started_at
        FROM user_crops uc
        JOIN users u ON uc.user_id = u.id
        WHERE uc.crop_id = ? AND u.id != ?
        ORDER BY uc.id ASC
        """,
        (crop_id, my_user_id),
    ).fetchall()

    growers = []
    seen_user_ids: set[int] = set()
    for row in rows:
        item = dict(row)
        uid = int(item["user_id"])
        if uid in seen_user_ids:
            continue
        seen_user_ids.add(uid)
        item["days_elapsed"] = compute_days_elapsed(item["started_at"])
        item["avatar_url"] = _normalize_asset_url(item["avatar_path"])
        growers.append(item)
    return growers


def list_community_posts(
    conn: sqlite3.Connection,
    crop_id: int | None,
    viewer_user_id: int | None = None,
    board_key: str = "custom",
) -> list[dict[str, Any]]:
    """커뮤니티 경험 공유 게시글과 댓글을 조회합니다."""
    clean_board = normalize_board_key(board_key)
    if clean_board == "custom" and crop_id is not None:
        post_rows = conn.execute(
            """
            SELECT cp.id, cp.user_id, cp.crop_id, cp.board_key, cp.price, cp.market_status,
                   cp.growth_log_id, cp.title, cp.content, cp.image_path, cp.likes_count, cp.created_at,
                   u.nickname AS author_nickname
            FROM community_posts cp
            JOIN users u ON cp.user_id = u.id
            WHERE cp.board_key = ? AND cp.crop_id = ?
            ORDER BY cp.created_at DESC, cp.id DESC
            """,
            ("custom", crop_id),
        ).fetchall()
    else:
        post_rows = conn.execute(
            """
            SELECT cp.id, cp.user_id, cp.crop_id, cp.board_key, cp.price, cp.market_status,
                   cp.growth_log_id, cp.title, cp.content, cp.image_path, cp.likes_count, cp.created_at,
                   u.nickname AS author_nickname
            FROM community_posts cp
            JOIN users u ON cp.user_id = u.id
            WHERE cp.board_key = ?
            ORDER BY cp.created_at DESC, cp.id DESC
            """,
            (clean_board,),
        ).fetchall()

    liked_post_ids: set[int] = set()
    if viewer_user_id is not None:
        liked_rows = conn.execute(
            "SELECT post_id FROM post_likes WHERE user_id = ?",
            (viewer_user_id,),
        ).fetchall()
        liked_post_ids = {int(r["post_id"]) for r in liked_rows}

    posts: list[dict[str, Any]] = []
    for row in post_rows:
        post = dict(row)
        comment_rows = conn.execute(
            """
            SELECT cc.id, cc.user_id, cc.content, cc.created_at, u.nickname AS author_nickname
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
        post["liked_by_me"] = int(post["id"]) in liked_post_ids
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
    watered: bool = False,
    watering_amount: str = "",
    care_tags: list[str] | None = None,
) -> int:
    """새 성장 일지와 물 주기·관리 태그·AI 점검 결과를 DB에 함께 저장하고 생성된 log_id를 반환합니다."""
    clean_amount = watering_amount.strip() if watered else ""
    clean_tags = _normalize_care_tags(care_tags)
    clean_memo = memo.strip()
    if not clean_memo:
        summary_parts: list[str] = []
        if watered:
            summary_parts.append(f"물을 주었어요({clean_amount})" if clean_amount else "물을 주었어요")
        if clean_tags:
            summary_parts.append(f"{', '.join(clean_tags)} 관리를 했어요")
        clean_memo = " · ".join(summary_parts) + "." if summary_parts else "오늘의 작물 상태를 기록했습니다."
    first_sentence = clean_memo.split(".")[0].strip()
    title = first_sentence[:22] + ("..." if len(first_sentence) > 22 else "")

    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO growth_logs (user_crop_id, log_date, title, image_path, memo, watered, watering_amount, care_tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_crop_id,
                log_date,
                title,
                image_path,
                clean_memo,
                1 if watered else 0,
                clean_amount,
                json.dumps(clean_tags, ensure_ascii=False),
            ),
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


def update_growth_log(
    user_id: int,
    log_id: int,
    log_date: str,
    memo: str,
    watered: bool | None = None,
    watering_amount: str | None = None,
    care_tags: list[str] | None = None,
) -> bool:
    """본인 소유 성장 일지의 날짜와 메모, 물 주기·관리 태그 기록을 수정합니다."""
    clean_memo = memo.strip() or "오늘의 작물 상태를 기록했습니다."
    first_sentence = clean_memo.split(".")[0].strip()
    title = first_sentence[:22] + ("..." if len(first_sentence) > 22 else "")

    with get_conn() as conn:
        owner = conn.execute(
            """
            SELECT gl.id, gl.watered, gl.watering_amount, gl.care_tags
            FROM growth_logs gl
            JOIN user_crops uc ON gl.user_crop_id = uc.id
            WHERE gl.id = ? AND uc.user_id = ?
            """,
            (log_id, user_id),
        ).fetchone()
        if owner is None:
            return False

        next_watered = int(owner["watered"]) if watered is None else (1 if watered else 0)
        if next_watered:
            next_amount = (
                (owner["watering_amount"] or "")
                if watering_amount is None
                else watering_amount.strip()
            )
        else:
            next_amount = ""
        next_tags_json = (
            owner["care_tags"] or "[]"
            if care_tags is None
            else json.dumps(_normalize_care_tags(care_tags), ensure_ascii=False)
        )

        conn.execute(
            """
            UPDATE growth_logs
            SET log_date = ?, title = ?, memo = ?, watered = ?, watering_amount = ?, care_tags = ?
            WHERE id = ?
            """,
            (log_date, title, clean_memo, next_watered, next_amount, next_tags_json, log_id),
        )
        conn.commit()
    return True


def delete_growth_log(user_id: int, log_id: int) -> bool:
    """본인 소유 성장 일지를 삭제하고, 더 이상 쓰이지 않는 업로드 사진을 정리합니다."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT gl.id, gl.image_path
            FROM growth_logs gl
            JOIN user_crops uc ON gl.user_crop_id = uc.id
            WHERE gl.id = ? AND uc.user_id = ?
            """,
            (log_id, user_id),
        ).fetchone()
        if row is None:
            return False

        image_path = row["image_path"] or ""
        conn.execute("DELETE FROM growth_logs WHERE id = ?", (log_id,))
        conn.commit()

        if image_path.startswith("uploads/"):
            used_in_logs = conn.execute(
                "SELECT COUNT(*) FROM growth_logs WHERE image_path = ?",
                (image_path,),
            ).fetchone()[0]
            used_in_crops = conn.execute(
                "SELECT COUNT(*) FROM user_crops WHERE hero_image_path = ?",
                (image_path,),
            ).fetchone()[0]
            used_in_posts = conn.execute(
                "SELECT COUNT(*) FROM community_posts WHERE image_path = ?",
                (image_path,),
            ).fetchone()[0]
            if used_in_logs == 0 and used_in_crops == 0 and used_in_posts == 0:
                fname = Path(image_path).name
                target = DATA_DIR / "uploads" / fname
                if target.is_file():
                    target.unlink(missing_ok=True)
                if is_postgres_enabled():
                    conn.execute("DELETE FROM uploaded_files WHERE filename = ?", (fname,))
                    conn.commit()
    return True


def save_uploaded_file_blob(filename: str, content_type: str, data: bytes) -> None:
    """외부 PostgreSQL 사용 시 업로드 이미지를 DB에도 영구 저장합니다."""
    if not is_postgres_enabled():
        return
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO uploaded_files (filename, content_type, data)
            VALUES (?, ?, ?)
            ON CONFLICT (filename) DO UPDATE SET content_type = EXCLUDED.content_type, data = EXCLUDED.data
            """,
            (filename, content_type or "image/jpeg", data),
        )
        conn.commit()


def get_uploaded_file_blob(filename: str) -> tuple[bytes, str] | None:
    """외부 PostgreSQL의 uploaded_files 테이블에서 이미지를 조회합니다."""
    if not is_postgres_enabled():
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT data, content_type FROM uploaded_files WHERE filename = ?",
            (filename,),
        ).fetchone()
        if row is None:
            return None
        return bytes(row["data"]), str(row["content_type"] or "image/jpeg")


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


def insert_community_post(
    user_id: int,
    crop_id: int | None,
    title: str,
    content: str,
    growth_log_id: int | None = None,
    image_path: str = "",
    board_key: str = "foliage",
    price: int | None = None,
    market_status: str = "",
) -> int:
    """새 커뮤니티 경험 공유 글을 DB에 저장합니다 (게시판·가격·성장 일지·사진 연동 지원)."""
    clean_board = normalize_board_key(board_key)
    clean_image = (image_path or "").strip()
    clean_status = (market_status or "").strip() if clean_board == "market" else ""
    clean_price: int | None = None
    if clean_board == "market":
        if clean_status not in ("판매중", "나눔", "가격 협의", "거래완료"):
            clean_status = "판매중"
        if clean_status == "나눔":
            clean_price = 0
        elif clean_status == "가격 협의":
            clean_price = None
        elif price is not None and price >= 0:
            clean_price = int(price)

    verified_log_id: int | None = None
    with get_conn() as conn:
        resolved_crop_id = crop_id
        if resolved_crop_id is None:
            first_crop = conn.execute("SELECT id FROM crops ORDER BY id ASC LIMIT 1").fetchone()
            resolved_crop_id = int(first_crop["id"]) if first_crop else 1

        if growth_log_id is not None:
            row = conn.execute(
                """
                SELECT gl.id, gl.image_path
                FROM growth_logs gl
                JOIN user_crops uc ON gl.user_crop_id = uc.id
                WHERE gl.id = ? AND uc.user_id = ?
                """,
                (growth_log_id, user_id),
            ).fetchone()
            if row is not None:
                verified_log_id = int(row["id"])
                if not clean_image:
                    clean_image = row["image_path"] or ""

        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO community_posts (user_id, crop_id, board_key, price, market_status, growth_log_id, title, content, image_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, resolved_crop_id, clean_board, clean_price, clean_status, verified_log_id, title.strip(), content.strip(), clean_image),
        )
        post_id = int(cur.lastrowid)
        conn.commit()
    return post_id


def toggle_market_post_status(user_id: int, post_id: int) -> str | None:
    """장터 게시글 작성자가 판매중 ↔ 거래완료 상태를 전환합니다."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, board_key, market_status FROM community_posts WHERE id = ? AND user_id = ?",
            (post_id, user_id),
        ).fetchone()
        if row is None or row["board_key"] != "market":
            return None
        next_status = "판매중" if row["market_status"] == "거래완료" else "거래완료"
        conn.execute(
            "UPDATE community_posts SET market_status = ? WHERE id = ? AND user_id = ?",
            (next_status, post_id, user_id),
        )
        conn.commit()
    return next_status


def toggle_post_like(post_id: int, user_id: int) -> dict[str, Any] | None:
    """사용자당 1회만 좋아요를 허용하며, 다시 누르면 좋아요를 취소합니다."""
    with get_conn() as conn:
        post_row = conn.execute(
            "SELECT id, likes_count FROM community_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if post_row is None:
            return None

        existing = conn.execute(
            "SELECT 1 FROM post_likes WHERE post_id = ? AND user_id = ?",
            (post_id, user_id),
        ).fetchone()

        if existing is None:
            conn.execute(
                "INSERT INTO post_likes (post_id, user_id) VALUES (?, ?)",
                (post_id, user_id),
            )
            conn.execute(
                "UPDATE community_posts SET likes_count = likes_count + 1 WHERE id = ?",
                (post_id,),
            )
            liked = True
        else:
            conn.execute(
                "DELETE FROM post_likes WHERE post_id = ? AND user_id = ?",
                (post_id, user_id),
            )
            conn.execute(
                "UPDATE community_posts SET likes_count = CASE WHEN likes_count > 0 THEN likes_count - 1 ELSE 0 END WHERE id = ?",
                (post_id,),
            )
            liked = False

        conn.commit()
        updated = conn.execute(
            "SELECT likes_count FROM community_posts WHERE id = ?",
            (post_id,),
        ).fetchone()
    return {
        "liked": liked,
        "likes_count": int(updated["likes_count"]) if updated else 0,
    }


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
            SELECT cc.id, cc.user_id, cc.content, cc.created_at, u.nickname AS author_nickname
            FROM community_comments cc
            JOIN users u ON cc.user_id = u.id
            WHERE cc.id = ?
            """,
            (comment_id,),
        ).fetchone()
    return dict(row)


def delete_post_comment(user_id: int, comment_id: int) -> bool:
    """본인이 작성한 커뮤니티 댓글을 삭제합니다."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM community_comments WHERE id = ? AND user_id = ?",
            (comment_id, user_id),
        )
        conn.commit()
    return cur.rowcount > 0


def delete_community_post(user_id: int, post_id: int) -> bool:
    """본인이 작성한 커뮤니티 게시글을 삭제합니다."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM community_posts WHERE id = ? AND user_id = ?",
            (post_id, user_id),
        )
        conn.commit()
    return cur.rowcount > 0


def update_user_profile(
    user_id: int,
    nickname: str,
    region: str,
    bio: str,
    is_public: bool,
    avatar_path: str | None = None,
) -> bool:
    """사용자의 프로필 정보(닉네임, 지역, 자기소개, 일지 공개 여부, 프로필 사진)를 수정합니다."""
    clean_nickname = nickname.strip()
    if not clean_nickname:
        raise ValueError("닉네임을 입력해 주세요.")
    clean_region = region.strip()
    clean_bio = bio.strip()
    public_flag = 1 if is_public else 0

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, avatar_path FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return False
        next_avatar = avatar_path if avatar_path is not None else (row["avatar_path"] or "")
        conn.execute(
            """
            UPDATE users
            SET nickname = ?, region = ?, bio = ?, is_public = ?, avatar_path = ?
            WHERE id = ?
            """,
            (clean_nickname, clean_region, clean_bio, public_flag, next_avatar, user_id),
        )
        conn.commit()
    return True


def get_user_public_profile(target_user_id: int, viewer_user_id: int) -> dict[str, Any] | None:
    """다른 사용자(또는 본인)의 프로필, 작물, 공개 설정에 따른 성장 일지를 조회합니다."""
    with get_conn() as conn:
        user_row = conn.execute(
            "SELECT id, nickname, region, avatar_path, bio, is_public FROM users WHERE id = ?",
            (target_user_id,),
        ).fetchone()
        if user_row is None:
            return None

        u = dict(user_row)
        is_me = int(u["id"]) == int(viewer_user_id)
        is_public = bool(u.get("is_public", 1))
        journal_hidden = not is_public and not is_me

        crop_rows = conn.execute(
            """
            SELECT uc.id, uc.nickname, uc.location, uc.started_at, uc.growth_stage,
                   uc.hero_image_path, c.name AS crop_name
            FROM user_crops uc
            JOIN crops c ON uc.crop_id = c.id
            WHERE uc.user_id = ?
            ORDER BY uc.id ASC
            """,
            (target_user_id,),
        ).fetchall()

        crops: list[dict[str, Any]] = []
        for crow in crop_rows:
            citem = dict(crow)
            crops.append(
                {
                    "id": citem["id"],
                    "crop_name": citem["crop_name"],
                    "nickname": citem["nickname"],
                    "location": citem["location"],
                    "growth_stage": citem["growth_stage"],
                    "days_elapsed": compute_days_elapsed(citem["started_at"]),
                    "hero_image_url": _normalize_asset_url(citem.get("hero_image_path")),
                }
            )

        logs: list[dict[str, Any]] = []
        if not journal_hidden:
            log_rows = conn.execute(
                """
                SELECT gl.id, gl.user_crop_id, gl.log_date, gl.title, gl.image_path,
                       gl.memo, gl.watered, gl.watering_amount, gl.care_tags,
                       uc.nickname AS crop_nickname, uc.started_at, c.name AS crop_name
                FROM growth_logs gl
                JOIN user_crops uc ON gl.user_crop_id = uc.id
                JOIN crops c ON uc.crop_id = c.id
                WHERE uc.user_id = ?
                ORDER BY gl.log_date DESC, gl.id DESC
                LIMIT 200
                """,
                (target_user_id,),
            ).fetchall()
            for lrow in log_rows:
                litem = dict(lrow)
                logs.append(
                    {
                        "id": litem["id"],
                        "user_crop_id": litem["user_crop_id"],
                        "crop_name": litem["crop_name"],
                        "crop_nickname": litem["crop_nickname"],
                        "log_date": litem["log_date"],
                        "date_label": format_korean_date(litem["log_date"]),
                        "short_date_label": format_short_month_day(litem["log_date"]),
                        "day_number": compute_days_elapsed(litem["started_at"], litem["log_date"]),
                        "title": litem["title"] or (litem["memo"][:18] + ("..." if len(litem["memo"]) > 18 else "")),
                        "image_url": _normalize_asset_url(litem.get("image_path")),
                        "memo": litem["memo"],
                        "watered": bool(litem.get("watered")),
                        "watering_amount": litem.get("watering_amount") or "",
                        "care_tags": _normalize_care_tags(litem.get("care_tags")),
                    }
                )

        market_rows = conn.execute(
            """
            SELECT id, title, content, price, market_status, image_path, created_at
            FROM community_posts
            WHERE user_id = ? AND board_key = 'market'
            ORDER BY created_at DESC, id DESC
            LIMIT 50
            """,
            (target_user_id,),
        ).fetchall()
        market_posts: list[dict[str, Any]] = []
        for mrow in market_rows:
            mitem = dict(mrow)
            mitem["image_url"] = _normalize_asset_url(mitem.get("image_path"))
            mitem["time_label"] = _format_relative_time(mitem["created_at"])
            market_posts.append(mitem)

    return {
        "user": {
            "id": int(u["id"]),
            "nickname": u["nickname"],
            "region": u.get("region") or "",
            "bio": u.get("bio") or "",
            "avatar_url": _normalize_asset_url(u.get("avatar_path")),
            "is_public": is_public,
            "is_me": is_me,
        },
        "journal_hidden": journal_hidden,
        "crops": crops,
        "logs": logs,
        "market_posts": market_posts,
    }
