"""Client for the isolated outbound gateway (SMS OTP + webhook forwarding).

The web container has no internet route; it can only reach the gateway on the
internal Docker network. The IPPanel API key lives in the gateway, never here.
"""

import hashlib
import hmac
import json
import os
import secrets
import urllib.error
import urllib.request

GATEWAY_URL = (os.getenv("GATEWAY_URL") or "").rstrip("/")
GATEWAY_TOKEN = os.getenv("GATEWAY_TOKEN") or ""
OTP_TTL = int(os.getenv("OTP_TTL_SECONDS") or 120)
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS") or 5)
OTP_COOLDOWN = int(os.getenv("OTP_COOLDOWN_SECONDS") or 60)
OTP_PER_HOUR = int(os.getenv("OTP_PER_HOUR") or 6)
OTP_PER_DAY = int(os.getenv("OTP_PER_DAY") or 10)
SECRET = os.getenv("SECRET_KEY", "dev-secret-change-me")

ERROR_LABELS = {
    "provider_not_configured": "کلید سرویس پیامک روی سرور تنظیم نشده است",
    "pattern_not_configured": "کد الگوی پیامک تنظیم نشده است",
    "sender_not_configured": "شمارهٔ فرستندهٔ پیامک تنظیم نشده است",
    "provider_unreachable": "ارتباط با سرویس پیامک برقرار نشد",
    "provider_rejected": "سرویس پیامک ارسال را نپذیرفت",
    "rate_limited": "تعداد درخواست‌ها زیاد است؛ کمی بعد تلاش کنید",
    "unauthorized": "کلید داخلی درگاه پیامک درست نیست",
    "timeout": "سرویس پیامک پاسخ نداد",
}


def gateway_ready() -> bool:
    return bool(GATEWAY_URL and GATEWAY_TOKEN)


def label(reason: str) -> str:
    if reason.startswith("provider_http_"):
        return f"سرویس پیامک خطای {reason.rsplit('_', 1)[-1]} برگرداند"
    return ERROR_LABELS.get(reason, "ارسال پیامک ناموفق بود")


def normalize_phone(raw: str) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if digits.startswith("0098"):
        digits = "0" + digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif digits.startswith("9") and len(digits) == 10:
        digits = "0" + digits
    return digits


def mask_phone(phone: str) -> str:
    phone = normalize_phone(phone)
    return f"{phone[:4]}***{phone[-3:]}" if len(phone) >= 7 else "***"


def new_otp() -> str:
    # Six digits without a leading zero: IPPanel patterns declare %code% as an
    # integer, and a leading zero would be dropped in the delivered message.
    return str(secrets.randbelow(900_000) + 100_000)


def hash_otp(scope: int | str, phone: str, code: str) -> str:
    message = f"{scope}:{phone}:{code}".encode("utf-8")
    return hmac.new(SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _post(path: str, payload: dict, timeout: int = 12) -> tuple[bool, dict]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{GATEWAY_URL}{path}",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Gateway-Token": GATEWAY_TOKEN},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(4096)
            return True, json.loads(raw or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read(2048) or b"{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("error", f"http_{exc.code}")
        return False, data
    except Exception as exc:  # noqa: BLE001 - network failures become user messages
        return False, {"error": type(exc).__name__.lower()}


def send_otp(
    phone: str, code: str, pattern_code: str = "", sender: str = "", param_name: str = ""
) -> tuple[bool, str]:
    if not gateway_ready():
        return False, "درگاه پیامک پیکربندی نشده است"
    ok, data = _post(
        "/sms/otp",
        {
            "recipient": phone,
            "code": code,
            "pattern_code": pattern_code,
            "sender": sender,
            "param_name": param_name,
        },
    )
    if ok and data.get("ok"):
        return True, ""
    return False, label(str(data.get("error") or "send_failed"))


def forward_webhook(url: str, payload: dict, signature: str) -> bool:
    if not gateway_ready():
        return False
    ok, _ = _post(
        "/outbound/webhook",
        {"url": url, "payload": payload, "signature": signature},
        timeout=8,
    )
    return ok
