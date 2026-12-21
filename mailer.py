"""그린로그(GreenLog) 이메일 인증번호 발송 모듈.

- `.env`에 SMTP 설정(`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`)이 있으면 실제 이메일을 발송합니다.
- SMTP 설정이 비어 있으면 로컬 시연 모드로 동작해 콘솔 출력 및 화면 미리보기용 코드를 반환합니다.
"""

from email.message import EmailMessage
import json
import os
from pathlib import Path
import smtplib
from typing import Any
import urllib.error
import urllib.request

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
RESEND_API_URL = "https://api.resend.com/emails"


def _read_env_file() -> dict[str, str]:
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


def get_smtp_config() -> dict[str, str]:
    """환경 변수 또는 `.env`에서 SMTP 설정을 읽어옵니다."""
    file_env = _read_env_file()

    def pick(name: str, default: str = "") -> str:
        return (os.environ.get(name) or file_env.get(name) or default).strip()

    user = pick("SMTP_USER")
    return {
        "host": pick("SMTP_HOST"),
        "port": pick("SMTP_PORT", "587"),
        "user": user,
        "password": pick("SMTP_PASSWORD"),
        "sender": pick("SMTP_FROM") or user,
        "resend_api_key": pick("RESEND_API_KEY"),
        "resend_from": pick("RESEND_FROM") or "GreenLog <onboarding@resend.dev>",
    }


def _build_email_html(action_label: str, code: str) -> str:
    return f"""\
<!DOCTYPE html>
<html lang="ko">
<body style="margin:0;padding:24px;background:#f9fbf7;font-family:-apple-system,BlinkMacSystemFont,'Noto Sans KR',sans-serif;color:#192d22;">
  <div style="max-width:440px;margin:0 auto;background:#ffffff;border:1px solid #dfe9de;border-radius:16px;padding:24px;">
    <p style="margin:0 0 8px;font-size:13px;font-weight:700;color:#227432;">그린로그 (GreenLog)</p>
    <h2 style="margin:0 0 12px;font-size:20px;color:#192d22;">{action_label} 인증번호 안내</h2>
    <p style="margin:0 0 18px;font-size:14px;line-height:1.6;color:#506457;">
      아래 6자리 인증번호를 앱 화면에 입력해 주세요. 인증번호는 <strong>10분</strong> 동안 유효합니다.
    </p>
    <div style="background:#e9f4e7;border-radius:12px;padding:16px;text-align:center;font-size:28px;font-weight:700;letter-spacing:6px;color:#16492b;">
      {code}
    </div>
    <p style="margin:18px 0 0;font-size:12px;color:#64776b;">
      본인이 요청하지 않은 메일이라면 무시하셔도 됩니다.
    </p>
  </div>
</body>
</html>"""


def _build_email_message(to_email: str, sender: str, code: str, purpose: str) -> EmailMessage:
    is_signup = purpose == "signup"
    subject = (
        "[그린로그] 회원가입 이메일 인증번호 안내"
        if is_signup
        else "[그린로그] 비밀번호 재설정 인증번호 안내"
    )
    action_label = "회원가입" if is_signup else "비밀번호 재설정"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(
        f"안녕하세요, 그린로그(GreenLog)입니다.\n\n"
        f"{action_label}을(를) 위한 6자리 인증번호는 [{code}] 입니다.\n"
        f"인증번호는 10분 동안 유효합니다.\n"
    )
    html_body = _build_email_html(action_label, code)
    msg.add_alternative(html_body, subtype="html")
    return msg


def _send_via_resend(to_email: str, code: str, purpose: str, api_key: str, sender: str) -> None:
    is_signup = purpose == "signup"
    subject = (
        "[그린로그] 회원가입 이메일 인증번호 안내"
        if is_signup
        else "[그린로그] 비밀번호 재설정 인증번호 안내"
    )
    action_label = "회원가입" if is_signup else "비밀번호 재설정"
    payload = {
        "from": sender,
        "to": [to_email],
        "subject": subject,
        "html": _build_email_html(action_label, code),
    }
    req = urllib.request.Request(
        RESEND_API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "GreenLog/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Resend HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")
        raise RuntimeError(f"인증 메일(Resend) 발송 실패: HTTP {exc.code} {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"인증 메일(Resend) 연결 오류: {exc}") from exc


def send_verification_email(to_email: str, code: str, purpose: str) -> dict[str, Any]:
    """회원가입/비밀번호 재설정용 6자리 인증번호를 발송합니다."""
    cfg = get_smtp_config()
    if cfg["resend_api_key"]:
        _send_via_resend(
            to_email=to_email,
            code=code,
            purpose=purpose,
            api_key=cfg["resend_api_key"],
            sender=cfg["resend_from"],
        )
        return {"delivery_mode": "resend", "preview_code": None}

    if cfg["host"] and cfg["user"] and cfg["password"]:
        msg = _build_email_message(
            to_email=to_email,
            sender=cfg["sender"],
            code=code,
            purpose=purpose,
        )
        port = int(cfg["port"] or "587")
        try:
            if port == 465:
                with smtplib.SMTP_SSL(cfg["host"], port, timeout=8) as server:
                    server.login(cfg["user"], cfg["password"])
                    server.send_message(msg)
            else:
                with smtplib.SMTP(cfg["host"], port, timeout=8) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(cfg["user"], cfg["password"])
                    server.send_message(msg)
            return {"delivery_mode": "smtp", "preview_code": None}
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError(
                "이메일 서버(SMTP) 로그인에 실패했습니다. 이메일 주소와 앱 비밀번호를 확인해 주세요."
            ) from exc
        except (TimeoutError, OSError) as exc:
            raise RuntimeError(
                "메일 서버(SMTP) 연결 시간이 초과되었습니다. Render 무료 서버에서는 465/587 포트가 차단될 수 있으니, "
                "RESEND_API_KEY(HTTPS 메일 API)를 설정하거나 SMTP 환경 변수를 비워 화면 인증번호 모드를 사용해 주세요."
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"인증 메일 발송 중 오류가 발생했습니다: {exc}"
            ) from exc

    action_label = "회원가입" if purpose == "signup" else "비밀번호 재설정"
    print(f"[그린로그 인증 메일 시연] 수신: {to_email} | 용도: {action_label} | 인증번호: {code}")
    return {"delivery_mode": "local_preview", "preview_code": code}
