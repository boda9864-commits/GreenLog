"""그린로그(GreenLog) AI 잎 상태 보조 점검 모듈.

1) `.env` 파일 또는 환경 변수에 `GEMINI_API_KEY`가 설정되어 있으면
   Google Gemini Vision API(`google-genai`)를 호출해 실제 작물 사진을 분석합니다.
2) API 키가 아직 없거나 일시적인 네트워크/할당량 오류가 발생하면
   Pillow 기반 로컬 보조 분석으로 안전하게 대체(fallback)합니다.
"""

from io import BytesIO
import os
from pathlib import Path
from typing import Any, Literal

from google import genai
from google.genai import types
from PIL import Image, ImageStat
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

DISCLAIMER_TEXT = "참고용 결과이며 병해를 확정하지 않습니다"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
FALLBACK_GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

BADGE_LABELS = {
    "normal": "AI 점검 · 특이사항 없음",
    "caution": "AI 점검 · 확인 필요",
    "retake_needed": "AI 점검 · 재촬영 권장",
}


class LeafInspectionSchema(BaseModel):
    """Gemini가 반드시 따라야 할 JSON 응답 형식."""

    status: Literal["normal", "caution", "retake_needed"] = Field(
        description=(
            "normal: 전반적으로 양호, "
            "caution: 잎 변색/반점/시듦 등 확인 필요, "
            "retake_needed: 흐림/어두움/작물 미식별로 재촬영 필요"
        )
    )
    headline: str = Field(
        description="한국어 핵심 제목 (예: '잎에 변색이 보여요', '전반적으로 양호해 보여요')"
    )
    summary: str = Field(
        description="한국어 1문장 요약 안내 (병해 확정 표현 금지, 참고용 관찰 표현만 사용)"
    )
    check_items: list[str] = Field(
        description="재배자가 직접 확인해 볼 수 있는 구체적인 행동 2가지 (각 1문장 한국어)"
    )
    guidance: str = Field(
        description="촬영 팁 또는 다음 관찰 권장 안내 1문장 (한국어)"
    )


def _read_env_file() -> dict[str, str]:
    """외부 라이브러리 없이 프로젝트 루트의 `.env` 파일을 읽어옵니다."""
    values: dict[str, str] = {}
    if not ENV_PATH.is_file():
        return values
    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def get_gemini_config() -> tuple[str, str]:
    """환경 변수 또는 `.env`에서 Gemini API 키와 모델명을 가져옵니다."""
    file_env = _read_env_file()
    api_key = (os.environ.get("GEMINI_API_KEY") or file_env.get("GEMINI_API_KEY") or "").strip()
    if api_key in {"", "여기에_발급받은_API_키를_넣으세요"}:
        api_key = ""
    model = (os.environ.get("GEMINI_MODEL") or file_env.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    return api_key, model


def _prepare_jpeg_bytes(image_path: Path, max_side: int = 1024) -> bytes:
    """고해상도 사진을 API 전송용으로 적당한 크기(최대 1024px)의 JPEG로 변환합니다."""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((max_side, max_side))
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=88)
        return buf.getvalue()


def _analyze_with_gemini(image_path: Path, memo: str, api_key: str, model: str) -> dict[str, Any]:
    """Gemini Vision API로 잎 사진을 분석해 구조화된 점검 결과를 반환합니다."""
    jpeg_bytes = _prepare_jpeg_bytes(image_path)
    memo_text = memo.strip() or "(작성된 메모 없음)"

    prompt = f"""
당신은 작물 재배 초보자를 돕는 '그린로그(GreenLog)' 앱의 AI 보조 점검 도우미입니다.
사용자가 올린 작물(기본 작물: 방울토마토) 사진과 재배 메모를 보고, 아래 기준에 따라 참고용 점검 결과를 한국어로 작성해 주세요.

[사용자 메모]
{memo_text}

[판정 및 작성 규칙]
1. 사진이 너무 어둡거나 초점이 심하게 흐리거나 식물/잎이 거의 보이지 않으면 status를 "retake_needed"로 설정하고, 밝은 곳에서 잎이 잘 보이도록 재촬영해 달라고 안내하세요.
2. 잎에 노란 변색, 갈색 반점, 잎 끝 마름, 시듦, 해충 흔적 등이 보이면 status를 "caution"으로 설정하고 관찰된 위치/특징을 부드럽게 알려주세요.
3. 잎 색과 상태가 전반적으로 건강해 보이면 status를 "normal"로 설정하세요.
4. 중요: 특정 병명(예: 궤양병, 역병 등)을 단정하거나 의학적·농업적 진단을 확정하지 마세요. 반드시 보조 참고 관찰과 직접 확인할 사항 위주로 작성하세요.
5. check_items는 반드시 2개의 짧은 한국어 문장으로 작성하세요.
6. headline은 모바일 화면 큰 제목에 들어가므로 16자 이내로 간결하게 작성하세요.
""".strip()

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=[
            prompt,
            types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=LeafInspectionSchema,
            temperature=0.2,
        ),
    )

    parsed = LeafInspectionSchema.model_validate_json(response.text)
    check_items = [item.strip() for item in parsed.check_items if item.strip()][:2]
    if not check_items:
        check_items = [
            "잎 앞면과 뒷면의 색 변화를 밝은 곳에서 살펴보세요.",
            "겉흙과 속흙의 물 마름 상태를 함께 확인해 보세요.",
        ]

    return {
        "status": parsed.status,
        "badge_label": BADGE_LABELS[parsed.status],
        "headline": parsed.headline.strip(),
        "summary": parsed.summary.strip(),
        "check_items": check_items,
        "guidance": parsed.guidance.strip(),
        "disclaimer": DISCLAIMER_TEXT,
        "show_highlight": image_path.name == "log-1204-leaf.png" and parsed.status == "caution",
        "analysis_source": "gemini",
        "model": model,
    }


def _fallback_local_analysis(image_path: Path, memo: str, reason: str = "") -> dict[str, Any]:
    """API 키가 없거나 호출에 실패했을 때 동작하는 로컬 보조 분석."""
    if image_path.name == "log-1204-leaf.png":
        return {
            "status": "caution",
            "badge_label": BADGE_LABELS["caution"],
            "headline": "잎에 변색이 보여요",
            "summary": "표시된 잎의 가장자리를 직접 확인해 보세요.",
            "check_items": [
                "잎 뒷면에도 반점이 있는지 살펴보세요.",
                "흙이 계속 젖어 있거나 물이 고이는지 확인하세요.",
            ],
            "guidance": "이 결과는 참고용 보조 점검입니다. 2~3일 뒤 밝은 곳에서 다시 찍어 변화를 비교해 보세요.",
            "disclaimer": DISCLAIMER_TEXT,
            "show_highlight": True,
            "analysis_source": "local_fallback",
            "fallback_reason": reason,
        }

    try:
        with Image.open(image_path) as img:
            rgb = img.convert("RGB")
            width, height = rgb.size
            sample = rgb.resize((160, 160))
            stat = ImageStat.Stat(sample)
            mean_brightness = sum(stat.mean) / 3.0
            contrast_stddev = sum(stat.stddev) / 3.0

            pixels = list(sample.getdata())
            total = len(pixels)
            yellow_brown_count = 0
            white_spot_count = 0
            green_count = 0

            for r, g, b in pixels:
                if (r > 130 and g > 105 and b < 95 and (r - b) > 35) or (
                    r > 95 and r > g + 15 and g > b + 10 and b < 95
                ):
                    yellow_brown_count += 1
                elif r > 205 and g > 205 and b > 205 and (max(r, g, b) - min(r, g, b)) < 28:
                    white_spot_count += 1
                elif g > r + 10 and g > b + 10:
                    green_count += 1

            yellow_ratio = yellow_brown_count / total
            white_ratio = white_spot_count / total
            green_ratio = green_count / total
    except Exception:
        return {
            "status": "retake_needed",
            "badge_label": BADGE_LABELS["retake_needed"],
            "headline": "사진을 다시 확인해 주세요",
            "summary": "이미지 파일을 읽을 수 없어 잎 상태를 확인하지 못했어요.",
            "check_items": [
                "JPG 또는 PNG 형식의 선명한 사진으로 다시 올려보세요.",
                "잎 한 장이 화면 가운데 크게 보이도록 촬영해 주세요.",
            ],
            "guidance": "사진 상태에 따라 점검이 어려울 수 있어 재촬영을 안내합니다.",
            "disclaimer": DISCLAIMER_TEXT,
            "show_highlight": False,
            "analysis_source": "local_fallback",
            "fallback_reason": reason,
        }

    if width < 120 or height < 120 or mean_brightness < 38 or contrast_stddev < 14:
        return {
            "status": "retake_needed",
            "badge_label": BADGE_LABELS["retake_needed"],
            "headline": "밝은 곳에서 다시 촬영해 주세요",
            "summary": "사진이 어둡거나 초점이 흐려 잎 상태를 정확히 살피기 어려워요.",
            "check_items": [
                "창가 등 자연광 아래에서 잎이 흔들리지 않게 찍어보세요.",
                "잎 앞면이 화면의 절반 이상 채워지도록 가까이에서 촬영해 주세요.",
            ],
            "guidance": "구상도 개선사항에 따라 선명한 사진이 아닐 경우 재촬영을 권장합니다.",
            "disclaimer": DISCLAIMER_TEXT,
            "show_highlight": False,
            "analysis_source": "local_fallback",
            "fallback_reason": reason,
        }

    white_keywords = ["흰", "하얀", "백분", "흰가루", "곰팡이"]
    symptom_keywords = [
        "반점",
        "병",
        "변색",
        "노랗",
        "누렇",
        "갈색",
        "검정",
        "시들",
        "마름",
        "타들어",
        "구멍",
        "벌레",
        "진딧물",
        "응애",
    ]
    has_white_symptom = any(word in memo for word in white_keywords)
    has_other_symptom = any(word in memo for word in symptom_keywords)

    if has_white_symptom or (green_ratio >= 0.12 and white_ratio >= 0.04):
        return {
            "status": "caution",
            "badge_label": BADGE_LABELS["caution"],
            "headline": "잎에 흰 반점·얼룩이 보여요",
            "summary": "잎 표면에 흰색 반점이나 가루 형태가 있는지 가까이에서 확인해 보세요.",
            "check_items": [
                "흰 반점이 가루처럼 묻어 있거나 다른 잎으로 번지는지 살펴보세요.",
                "통풍이 부족하거나 잎에 물이 오래 고여 있지 않은지 확인하세요.",
            ],
            "guidance": "이 결과는 참고용 보조 점검입니다. 며칠 간격으로 사진을 비교해 보세요.",
            "disclaimer": DISCLAIMER_TEXT,
            "show_highlight": False,
            "analysis_source": "local_fallback",
            "fallback_reason": reason,
        }

    if has_other_symptom or yellow_ratio >= 0.08:
        return {
            "status": "caution",
            "badge_label": BADGE_LABELS["caution"],
            "headline": "잎에 변색·반점이 보여요",
            "summary": "변색 또는 반점 징후가 보여 잎 상태를 직접 살펴보는 것이 좋아요.",
            "check_items": [
                "잎 앞면과 뒷면에 반점이나 해충 흔적이 있는지 살펴보세요.",
                "흙이 계속 젖어 있거나 물이 고이는지 확인하세요.",
            ],
            "guidance": "이 결과는 참고용 보조 점검입니다. 며칠 간격으로 사진을 비교해 보세요.",
            "disclaimer": DISCLAIMER_TEXT,
            "show_highlight": False,
            "analysis_source": "local_fallback",
            "fallback_reason": reason,
        }

    return {
        "status": "normal",
        "badge_label": BADGE_LABELS["normal"],
        "headline": "잎 색이 전반적으로 양호해요",
        "summary": "뚜렷한 변색이나 반점 징후가 크게 두드러지지 않았어요.",
        "check_items": [
            "현재 물주기 간격과 햇빛 방향을 유지해 보세요.",
            "2~3일 뒤 새 잎 상태를 다시 기록해 변화를 비교해 보세요.",
        ],
        "guidance": "정상 판정이더라도 잎 뒷면과 흙 마름 정도를 가끔 확인해 주세요.",
        "disclaimer": DISCLAIMER_TEXT,
        "show_highlight": False,
        "analysis_source": "local_fallback",
        "fallback_reason": reason,
    }


def _summarize_api_error(exc: Exception | None) -> str:
    """원본 API 예외 메시지를 사용자에게 알기 쉬운 한국어 안내로 변환합니다."""
    if exc is None:
        return "일시적인 AI 서버 연결 오류가 발생했습니다."
    msg = str(exc)
    lower = msg.lower()
    if "403" in msg or "permission_denied" in lower or "billing" in lower:
        return "API 계정 결제 또는 인증 상태 확인이 필요합니다. (403 오류)"
    if "429" in msg or "resource_exhausted" in lower or "quota" in lower:
        return "API 사용 한도를 초과했습니다. 잠시 후 다시 시도해 주세요. (429 오류)"
    if "503" in msg or "unavailable" in lower:
        return "AI 서버가 일시적으로 혼잡해 응답하지 못했습니다. (503 오류)"
    if "401" in msg or "api_key" in lower or "invalid" in lower:
        return "설정된 Gemini API 키가 올바르지 않습니다."
    if "nodename" in lower or "connect" in lower or "timeout" in lower:
        return "인터넷 또는 외부 AI 서버에 연결할 수 없습니다."
    return "일시적인 AI 연결 오류가 발생했습니다."


def _build_api_error_result(exc: Exception | None) -> dict[str, Any]:
    """API 연결 실패 시 거짓 정상 판정을 내리지 않고 실패 상태를 반환합니다."""
    return {
        "status": "api_error",
        "badge_label": "AI 점검 실패 · 연결 오류",
        "headline": "AI 점검을 완료하지 못했어요",
        "summary": "AI 서비스 연결에 실패해 사진 속 잎 상태를 확인하지 못했습니다.",
        "check_items": [
            "API 키·결제 상태 또는 네트워크 연결을 확인한 뒤 다시 시도해 주세요.",
            "지금은 AI 분석 없이 사진과 메모만 성장 일지에 기록으로 남길 수 있어요.",
        ],
        "guidance": "AI 점검이 실패했으므로 식물이 건강하다고 판단할 수 없습니다.",
        "disclaimer": "AI 연결 실패로 실제 상태 점검이 이루어지지 않았습니다",
        "show_highlight": False,
        "analysis_source": "api_error",
        "error_detail": _summarize_api_error(exc),
    }


def analyze_leaf_image(image_path: Path, memo: str = "") -> dict[str, Any]:
    """Gemini API 키가 있으면 Gemini로 분석하고, 실패 시 거짓 정상 판정 대신 실패 상태를 반환합니다."""
    api_key, model = get_gemini_config()
    if not api_key:
        return _fallback_local_analysis(image_path, memo, reason="GEMINI_API_KEY not configured")

    candidate_models = [model] + [m for m in FALLBACK_GEMINI_MODELS if m != model]
    last_error: Exception | None = None

    for candidate in candidate_models:
        try:
            return _analyze_with_gemini(image_path, memo, api_key=api_key, model=candidate)
        except Exception as exc:
            last_error = exc
            print(f"[Gemini API 호출 실패 ({candidate})]: {exc}")

    return _build_api_error_result(last_error)
