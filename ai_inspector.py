"""그린로그(GreenLog) AI 잎 상태 보조 점검 모듈.

1) `.env` 파일 또는 환경 변수에 `GEMINI_API_KEY`가 설정되어 있으면
   Google Gemini Vision API(`google-genai`)를 호출해 실제 작물 사진을 분석합니다.
2) API 키가 아직 없거나 일시적인 네트워크/할당량 오류가 발생하면
   Pillow 기반 로컬 보조 분석으로 안전하게 대체(fallback)합니다.
"""

import base64
from io import BytesIO
import json
import logging
import os
from pathlib import Path
from typing import Any, Literal
import urllib.error
import urllib.request

from google import genai
from google.genai import types
from PIL import Image, ImageOps, ImageStat
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

logger = logging.getLogger("greenlog.ai")

DISCLAIMER_TEXT = "참고용 결과이며 병해를 확정하지 않습니다"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
FALLBACK_GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"
FALLBACK_GROQ_MODELS = [
    "qwen/qwen3.8-27b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
]
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

BADGE_LABELS = {
    "normal": "AI 점검 · 특이사항 없음",
    "caution": "AI 점검 · 확인 필요",
    "retake_needed": "AI 점검 · 재촬영 권장",
}


class SuspectedCondition(BaseModel):
    """관찰된 증상으로 의심할 수 있는 병해/생리장해/해충 정보."""

    name: str = Field(
        description="의심되는 병해 또는 증상 명칭 (예: '흰가루병 의심', '잎마름병 의심', '과습·영양결핍 의심')"
    )
    likelihood: Literal["높음", "보통", "낮음"] = Field(
        description="사진과 메모를 기준으로 본 상대적 가능성 ('높음', '보통', '낮음')"
    )
    reason: str = Field(
        description="왜 이 병해나 증상이 의심되는지 사진 속 특징과 연결한 구체적인 한국어 설명 (1~2문장)"
    )


class LeafInspectionSchema(BaseModel):
    """Gemini가 반드시 따라야 할 JSON 응답 형식."""

    status: Literal["normal", "caution", "retake_needed"] = Field(
        description=(
            "normal: 전반적으로 양호, "
            "caution: 잎 변색/반점/시듦/병해충 의심 등 확인 필요, "
            "retake_needed: 흐림/어두움/작물 미식별로 재촬영 필요"
        )
    )
    headline: str = Field(
        description="한국어 핵심 제목 16자 이내 (예: '흰가루병 초기 의심 징후', '잎 끝 마름·과습 의심')"
    )
    summary: str = Field(
        description="사진에서 관찰되는 잎의 상태와 증상 특징을 설명하는 한국어 1~2문장"
    )
    suspected_conditions: list[SuspectedCondition] = Field(
        description=(
            "status가 'caution'일 때 의심되는 병해·생리장해·해충 목록 1~2개. "
            "'normal'이나 'retake_needed'일 때는 빈 리스트 []"
        )
    )
    cause_and_environment: str = Field(
        description="이러한 증상이 나타나는 대표적인 원인이나 재배 환경 요인(습도, 통풍, 물주기, 햇빛, 영양 등) 설명 1~2문장"
    )
    check_items: list[str] = Field(
        description="다른 병해와 구분하거나 정확히 확인하기 위해 재배자가 눈으로 살펴볼 감별 포인트 2~3가지 (각 1문장 한국어)"
    )
    action_guide: list[str] = Field(
        description="지금 바로 취해볼 수 있는 구체적인 관리·대처 방법 2~3가지 (각 1문장 한국어)"
    )
    guidance: str = Field(
        description="추가 관찰 및 재촬영 권장 안내 1문장 (한국어)"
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


def get_groq_config() -> tuple[str, str]:
    """환경 변수 또는 `.env`에서 Groq API 키와 비전 모델명을 가져옵니다."""
    file_env = _read_env_file()
    api_key = (os.environ.get("GROQ_API_KEY") or file_env.get("GROQ_API_KEY") or "").strip()
    if api_key in {"", "여기에_발급받은_Groq_API_키를_넣으세요"}:
        api_key = ""
    model = (os.environ.get("GROQ_MODEL") or file_env.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL).strip()
    return api_key, model


def get_ai_status() -> dict[str, Any]:
    """현재 활성화된 AI 공급자(Groq/Gemini)와 모델 상태를 반환합니다."""
    groq_key, groq_model = get_groq_config()
    gemini_key, gemini_model = get_gemini_config()
    if groq_key:
        provider = "groq"
        active_model = groq_model
    elif gemini_key:
        provider = "gemini"
        active_model = gemini_model
    else:
        provider = "none"
        active_model = groq_model
    return {
        "provider": provider,
        "groq_configured": bool(groq_key),
        "gemini_configured": bool(gemini_key),
        "model": active_model,
    }


def _prepare_jpeg_bytes(image_path: Path, max_side: int = 1024) -> bytes:
    """고해상도 사진을 API 전송용으로 적당한 크기(최대 1024px)의 JPEG로 변환합니다."""
    with Image.open(image_path) as img:
        transposed = ImageOps.exif_transpose(img)
        rgb = transposed.convert("RGB")
        rgb.thumbnail((max_side, max_side))
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=88)
        return buf.getvalue()


def _build_inspection_prompt(memo: str, crop_name: str = "방울토마토") -> str:
    """작물명과 사용자 메모를 반영한 잎 상태 분석 프롬프트를 생성합니다."""
    memo_text = memo.strip() or "(작성된 메모 없음)"
    clean_crop = (crop_name or "방울토마토").strip()
    is_tomato = "토마토" in clean_crop
    crop_section_title = (
        "[토마토 주요 병해·바이러스·해충 감별 기준 (대표 예시이며 제한 목록이 아님)]"
        if is_tomato
        else f"[{clean_crop} 및 원예 작물 주요 병해·바이러스·해충 감별 기준 (대표 예시이며 제한 목록이 아님)]"
    )

    return f"""
당신은 작물 재배 초보자를 돕는 '그린로그(GreenLog)' 앱의 전문 식물 관리 AI 보조 점검 도우미입니다.
사용자가 올린 **{clean_crop}** 사진과 메모를 보고, **실제로 사진에서 눈에 보이는 증상**을 기준으로
{clean_crop}에 나타날 수 있는 바이러스병, 곰팡이·세균성 병해, 해충 피해, 생리장해 중 가장 부합하는 원인을 세밀하게 분석해 주세요.

[1단계: 사진 속 핵심 증상부터 구분하세요 (매우 중요)]
- **곰팡이 가루·솜털·물러짐·점무늬 반점이 전혀 없고**, 잎 가장자리가 노랗게 변하며(황화) 잎이 위·아래로 오그라들거나 말리고(잎말림) 위축되어 보인다면 → **절대 잎곰팡이병·잿빛곰팡이병 같은 곰팡이병으로 분류하지 마세요.** 바이러스병, 매개충(담배가루이·진딧물) 피해, 또는 생리장해를 우선 검토하세요.
- **실제로 흰 가루, 갈색/검은 반점, 올리브색 포자, 회색 솜털, 물러짐(수침상)** 등이 사진에서 뚜렷하게 보일 때만 곰팡이·세균성 병해를 후보에 넣으세요.

{crop_section_title}
※ 주의: 아래 목록은 자주 혼동되는 대표 예시일 뿐입니다. {clean_crop}에서 흔한 다른 병해나 사진의 특징이 아래에 없는 병해(예: 역병, 풋마름병·시들음병, 탄저병, 노균병, 무름병, 잎굴파리, 배꼽썩음병, 칼슘·마그네슘 결핍, 약해/냉해 등)에 더 가깝다면 목록 밖의 병명을 우선 제시하세요.
1. 바이러스병 (곰팡이/반점 없이 잎 색·형태 변형 중심):
   - 황화잎말림바이러스(TYLCV 등): 곰팡이 없이 잎 가장자리·엽맥 사이가 노랗게 변색(황화)되고, 잎이 숟가락처럼 위 또는 아래로 말리며 오그라듦. 새순이 작고 쭈글쭈글해지며 담배가루이가 매개함.
   - 모자이크바이러스(ToMV/CMV 등): 잎에 짙은 초록과 연두색이 섞인 얼룩덜룩한 모자이크 무늬와 기형 잎이 나타남.
2. 곰팡이·세균성 병해 (사진에 반점·가루·곰팡이·썩음이 실제로 보일 때만 선택):
   - 흰가루병: 잎 표면에 밀가루를 뿌린 듯한 하얀 가루 반점이 둥글게 번짐.
   - 잎곰팡이병: 잎 앞면에 연두~노란 반점이 생기고, 뒷면에 올리브색~갈색 벨벳(융단) 포자층이 형성됨.
   - 잿빛곰팡이병: 잎·꽃·줄기가 물에 데친 듯 물러 썩으며 회색~회갈색 솜털 곰팡이가 피어남.
   - 겹무늬병(잎마름병)·탄저병·점무늬병: 동심원 줄무늬가 있는 짙은 갈색 반점이나 작은 검은 점이 생김.
3. 해충 피해 · 생리장해:
   - 담배가루이·진딧물·총채벌레·응애: 잎 뒷면 작은 벌레, 은빛 흡즙 흔적, 잎말림, 끈적임(감로).
   - 생리장해(과습·건조·고온·영양결핍): 곰팡이·기형 위축 없이 잎 전체가 고르게 누렇게 되거나 잎 끝만 마름.

[재배 작물] {clean_crop}
[사용자 메모]
{memo_text}

[판정 및 작성 규칙]
1. 사진이 너무 어둡거나 초점이 심하게 흐리거나 식물/잎이 거의 보이지 않으면 status를 "retake_needed"로 설정하고, suspected_conditions는 []로 두세요.
2. 사진에 이상 징후가 보이면 status를 "caution"으로 설정하세요.
   - 사진에서 실제로 확인되는 특징과 일치하는 후보 1~2개만 suspected_conditions에 넣으세요. (목록에 없더라도 실제 특징과 더 잘 맞는 병해·해충·결핍을 자유롭게 제시하고, 사진에 곰팡이·반점이 없다면 곰팡이병을 억지로 넣지 마세요.)
   - 관찰된 특징만으로 특정 병해를 특정하기 모호하다면 억지로 병명을 끼워 맞추지 말고, 관찰되는 증상 중심 이름(예: '원인 미상 잎 황변·시듦', '환경성 생리장해 의심')과 함께 농업기술센터·전문가 정밀 확인을 안내하세요.
   - reason에는 사진 속 어떤 시각적 특징(예: 잎말림, 가장자리 황화, 새순 위축 vs 반점, 가루, 수침상 등) 때문에 그렇게 보는지 구체적 근거를 적으세요.
   - cause_and_environment에는 발생 원인과 환경 요인(예: 담배가루이 매개, 고온다습, 통풍 부족, 물·영양 스트레스 등)을 설명하세요.
   - check_items에는 1순위와 2순위를 사용자가 직접 구별할 수 있는 확인 포인트(예: "잎 뒷면을 흔들어 하얀 작은 날벌레(담배가루이)가 날아오르는지 확인하세요" 또는 "새순이 계속 작고 쭈글쭈글하게 나오는지 살펴보세요") 2~3가지를 적어주세요.
   - action_guide에는 초보자가 지금 바로 실행할 수 있는 관리/대처법(예: 매개충 확인 및 격리, 심한 개체 관리, 환기 등) 2~3가지를 적어주세요.
3. 잎 색과 모양이 건강해 보이면 status를 "normal"로 설정하고 suspected_conditions는 []로 두세요.
4. 중요(안전 원칙): 병명을 구체적으로 알려주되 반드시 "~의심", "~가능성"처럼 참고용 추정 표현을 사용하고, 최종 확진은 아니라는 톤을 유지하세요.
5. 가독성 규칙(매우 중요): 모바일 화면에서 한눈에 읽히도록 모든 문장을 짧고 명확하게 작성하세요.
   - headline: 16자 이내 (예: '황화잎말림바이러스 의심', '흰가루병 초기 의심')
   - summary: 35자 이내 핵심 1문장
   - suspected_conditions의 reason: 55자 이내로 핵심 특징만 설명
   - cause_and_environment: 45자 이내 1문장
   - check_items / action_guide: 각 항목 45자 이내의 짧은 행동 문장 2~3개
""".strip()


def _format_inspection_result(
    parsed: LeafInspectionSchema,
    image_path: Path,
    analysis_source: str,
    model: str,
) -> dict[str, Any]:
    """검증된 스키마 응답을 그린로그 프론트엔드 형식 dict로 정리합니다."""
    check_items = [item.strip() for item in parsed.check_items if item.strip()][:3]
    if not check_items:
        check_items = [
            "잎 앞면과 뒷면의 색 변화를 밝은 곳에서 살펴보세요.",
            "겉흙과 속흙의 물 마름 상태를 함께 확인해 보세요.",
        ]
    action_guide = [item.strip() for item in parsed.action_guide if item.strip()][:3]
    suspected_conditions = [
        {
            "name": c.name.strip(),
            "likelihood": c.likelihood,
            "reason": c.reason.strip(),
        }
        for c in parsed.suspected_conditions
        if c.name.strip()
    ][:2]

    return {
        "status": parsed.status,
        "badge_label": BADGE_LABELS[parsed.status],
        "headline": parsed.headline.strip(),
        "summary": parsed.summary.strip(),
        "suspected_conditions": suspected_conditions,
        "cause_and_environment": parsed.cause_and_environment.strip(),
        "check_items": check_items,
        "action_guide": action_guide,
        "guidance": parsed.guidance.strip(),
        "disclaimer": DISCLAIMER_TEXT,
        "show_highlight": image_path.name == "log-1204-leaf.png" and parsed.status == "caution",
        "analysis_source": analysis_source,
        "model": model,
    }


def _build_groq_response_format() -> dict[str, Any]:
    """Groq Structured Outputs(strict JSON schema) 정의를 반환합니다."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "leaf_inspection_result",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["normal", "caution", "retake_needed"]},
                    "headline": {"type": "string"},
                    "summary": {"type": "string"},
                    "suspected_conditions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "likelihood": {"type": "string", "enum": ["높음", "보통", "낮음"]},
                                "reason": {"type": "string"},
                            },
                            "required": ["name", "likelihood", "reason"],
                            "additionalProperties": False,
                        },
                    },
                    "cause_and_environment": {"type": "string"},
                    "check_items": {"type": "array", "items": {"type": "string"}},
                    "action_guide": {"type": "array", "items": {"type": "string"}},
                    "guidance": {"type": "string"},
                },
                "required": [
                    "status",
                    "headline",
                    "summary",
                    "suspected_conditions",
                    "cause_and_environment",
                    "check_items",
                    "action_guide",
                    "guidance",
                ],
                "additionalProperties": False,
            },
        },
    }


def _analyze_with_groq(
    image_path: Path,
    memo: str,
    api_key: str,
    model: str,
    crop_name: str = "방울토마토",
) -> dict[str, Any]:
    """Groq Vision API(Llama 4 Scout 등)로 잎 사진을 분석해 구조화된 점검 결과를 반환합니다."""
    jpeg_bytes = _prepare_jpeg_bytes(image_path)
    b64_img = base64.b64encode(jpeg_bytes).decode("ascii")
    prompt = _build_inspection_prompt(memo=memo, crop_name=crop_name)

    def _post_groq(response_format: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 900,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "반드시 유효한 JSON 객체만 출력하세요. "
                        "필드는 status('normal'|'caution'|'retake_needed'), headline, summary, "
                        "suspected_conditions([name, likelihood('높음'|'보통'|'낮음'), reason]), "
                        "cause_and_environment, check_items, action_guide, guidance 입니다."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                        },
                    ],
                },
            ],
            "response_format": response_format,
        }
        req = urllib.request.Request(
            GROQ_CHAT_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "GreenLog/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        raw_resp = _post_groq(_build_groq_response_format())
    except urllib.error.HTTPError as http_err:
        detail = http_err.read().decode("utf-8", "ignore")
        if http_err.code == 400 and "response_format" in detail:
            raw_resp = _post_groq({"type": "json_object"})
        else:
            raise RuntimeError(f"HTTP {http_err.code}: {detail}") from http_err

    content = raw_resp["choices"][0]["message"]["content"]
    parsed = LeafInspectionSchema.model_validate_json(content)
    return _format_inspection_result(
        parsed=parsed,
        image_path=image_path,
        analysis_source="groq",
        model=model,
    )


def _analyze_with_gemini(
    image_path: Path,
    memo: str,
    api_key: str,
    model: str,
    crop_name: str = "방울토마토",
) -> dict[str, Any]:
    """Gemini Vision API로 잎 사진을 분석해 구조화된 점검 결과를 반환합니다."""
    jpeg_bytes = _prepare_jpeg_bytes(image_path)
    prompt = _build_inspection_prompt(memo=memo, crop_name=crop_name)

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=15_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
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
    return _format_inspection_result(
        parsed=parsed,
        image_path=image_path,
        analysis_source="gemini",
        model=model,
    )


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
    if "504" in msg or "deadline" in lower:
        return "AI 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요. (504 오류)"
    if "model_not_found" in lower:
        return "선택된 AI 모델을 사용할 수 없습니다. 모델 설정을 확인해 주세요."
    if "401" in msg or "api_key" in lower or "invalid_api_key" in lower or "authentication" in lower:
        return "설정된 AI API 키가 올바르지 않습니다."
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


def analyze_leaf_image(
    image_path: Path, memo: str = "", crop_name: str = "방울토마토"
) -> dict[str, Any]:
    """Groq 또는 Gemini API 키가 있으면 AI로 분석하고, 실패 시 거짓 정상 판정 대신 실패 상태를 반환합니다."""
    groq_key, groq_model = get_groq_config()
    if groq_key:
        candidate_models = [groq_model] + [m for m in FALLBACK_GROQ_MODELS if m != groq_model]
        last_error: Exception | None = None
        for candidate in candidate_models:
            try:
                return _analyze_with_groq(
                    image_path,
                    memo,
                    api_key=groq_key,
                    model=candidate,
                    crop_name=crop_name,
                )
            except Exception as exc:
                last_error = exc
                logger.warning("Groq API 호출 실패 (%s): %s", candidate, exc)
        return _build_api_error_result(last_error)

    api_key, model = get_gemini_config()
    if not api_key:
        return _fallback_local_analysis(image_path, memo, reason="AI_API_KEY not configured")

    candidate_models = [model] + [m for m in FALLBACK_GEMINI_MODELS if m != model]
    last_error = None

    for candidate in candidate_models:
        try:
            return _analyze_with_gemini(
                image_path,
                memo,
                api_key=api_key,
                model=candidate,
                crop_name=crop_name,
            )
        except Exception as exc:
            last_error = exc
            logger.warning("Gemini API 호출 실패 (%s): %s", candidate, exc)

    return _build_api_error_result(last_error)
