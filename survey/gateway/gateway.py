"""Isolated outbound gateway for the survey platform.

This process is the only internet-facing component that holds a credential.
It runs on a separate Docker network from the application and database, has
no database, no volumes and no application code, and exposes a very small
allow-listed API:

    POST /sms/otp            -> IPPanel pattern (OTP) message
    POST /outbound/webhook   -> forward an HMAC-signed webhook to allow-listed hosts
    GET  /health             -> liveness + provider configuration state

Callers authenticate with a shared token (X-Gateway-Token). The gateway never
accepts a URL for SMS, so it cannot be used as an open proxy. Destination
hosts for webhooks must be listed in WEBHOOK_ALLOWED_HOSTS.

Standard library only: no third-party packages to audit or keep patched.
"""

import hmac
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

TOKEN = os.getenv("GATEWAY_TOKEN", "")
IPPANEL_KEY = os.getenv("IPPANEL_API_KEY", "")
IPPANEL_BASE = os.getenv("IPPANEL_BASE_URL", "https://edge.ippanel.com/v1/api").rstrip("/")
IPPANEL_PATTERN = os.getenv("IPPANEL_PATTERN_CODE", "")
IPPANEL_SENDER = os.getenv("IPPANEL_SENDER", "")
IPPANEL_PARAM = os.getenv("IPPANEL_PARAM_NAME", "code") or "code"
DRY_RUN = os.getenv("SMS_DRY_RUN", "0") == "1"
SMS_PER_MINUTE = int(os.getenv("SMS_PER_MINUTE", "30") or 30)
WEBHOOK_HOSTS = [
    host.strip().lower()
    for host in (os.getenv("WEBHOOK_ALLOWED_HOSTS", "") or "").split(",")
    if host.strip()
]
MAX_BODY = 16 * 1024
UPSTREAM_TIMEOUT = 10

PHONE_RE = re.compile(r"^09\d{9}$")
CODE_RE = re.compile(r"^\d{4,8}$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SENDER_RE = re.compile(r"^\+?\d{5,15}$")
PARAM_KEY_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")

_lock = threading.Lock()
_recent_sends: deque = deque()


def log(message: str) -> None:
    print(f"[gateway] {message}", flush=True)


def mask_phone(phone: str) -> str:
    return f"{phone[:4]}***{phone[-3:]}" if len(phone) >= 7 else "***"


def to_e164(phone: str) -> str:
    """IPPanel Edge expects E.164 (+98912...); the app stores local 09..."""
    return "+98" + phone[1:] if phone.startswith("09") else phone


def rate_limited() -> bool:
    """Simple sliding-window limiter shared by all senders."""
    current = time.time()
    with _lock:
        while _recent_sends and current - _recent_sends[0] > 60:
            _recent_sends.popleft()
        if len(_recent_sends) >= SMS_PER_MINUTE:
            return True
        _recent_sends.append(current)
        return False


def host_allowed(host: str) -> bool:
    host = (host or "").lower().split(":")[0]
    for rule in WEBHOOK_HOSTS:
        if rule.startswith("*.") and host.endswith(rule[1:]):
            return True
        if host == rule:
            return True
    return False


def provider_message(raw: str) -> str:
    """Extract IPPanel's human message without dumping the whole response."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return (raw or "")[:150]
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    return str(meta.get("message") or data.get("message") or raw or "")[:200]


def send_pattern(phone: str, code: str, pattern: str, sender: str, param: str) -> tuple[bool, str]:
    """Send one IPPanel pattern message. Returns (ok, diagnostic)."""
    if DRY_RUN:
        log(f"DRY-RUN pattern sms to {mask_phone(phone)} param={param} otp={code}")
        return True, "dry_run"

    if not IPPANEL_KEY:
        return False, "provider_not_configured"

    pattern = pattern or IPPANEL_PATTERN
    sender = sender or IPPANEL_SENDER
    if not PATTERN_RE.match(pattern or ""):
        return False, "pattern_not_configured"
    if not SENDER_RE.match(sender or ""):
        return False, "sender_not_configured"

    payload = {
        "sending_type": "pattern",
        "from_number": sender,
        "code": pattern,
        "recipients": [to_e164(phone)],
        "params": {param: code},
    }
    request = urllib.request.Request(
        f"{IPPANEL_BASE}/send",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": IPPANEL_KEY,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
            raw = response.read(8192).decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read(2048).decode("utf-8", "replace")
        log(
            f"provider http error {exc.code} for {mask_phone(phone)}: "
            f"{provider_message(raw)[:120]}"
        )
        return False, f"provider_http_{exc.code}"
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        log(f"provider unreachable for {mask_phone(phone)}: {type(exc).__name__}")
        return False, "provider_unreachable"

    if status >= 300:
        log(f"provider status {status} for {mask_phone(phone)}")
        return False, f"provider_status_{status}"

    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    state = str(data.get("status") or data.get("state") or "").lower()
    if meta.get("status") is False or state in ("error", "failed", "failure"):
        message = str(meta.get("message") or data.get("message") or "provider_error")
        log(f"provider rejected message for {mask_phone(phone)}: {message[:120]}")
        return False, "provider_rejected"
    return True, "sent"


def forward_webhook(url: str, payload: dict, signature: str) -> tuple[bool, str]:
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "invalid_url"
    if not host_allowed(parsed.hostname):
        log(f"webhook blocked for host {parsed.hostname}")
        return False, "host_not_allowed"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-Signature": signature or ""},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            response.read(2048)
            return True, f"http_{response.status}"
    except urllib.error.HTTPError as exc:
        return False, f"http_{exc.code}"
    except Exception as exc:  # noqa: BLE001 - never crash the gateway on a webhook
        log(f"webhook failed: {type(exc).__name__}")
        return False, "unreachable"


class Handler(BaseHTTPRequestHandler):
    server_version = "survey-gateway/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # keep logs minimal and secret-free
        log(f"{self.address_string()} {fmt % args}")

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def authorized(self) -> bool:
        if not TOKEN:
            return False
        supplied = self.headers.get("X-Gateway-Token") or ""
        return hmac.compare_digest(supplied, TOKEN)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?")[0] != "/health":
            self.send_json(404, {"ok": False, "error": "not_found"})
            return
        self.send_json(
            200,
            {
                "status": "ok",
                "sms": bool(IPPANEL_KEY) or DRY_RUN,
                "sender": bool(IPPANEL_SENDER),
                "dry_run": DRY_RUN,
                "webhooks": bool(WEBHOOK_HOSTS),
                "token_set": bool(TOKEN),
            },
        )

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if not self.authorized():
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return
        data = self.read_json()
        if data is None:
            self.send_json(400, {"ok": False, "error": "bad_body"})
            return

        if path == "/sms/otp":
            self.handle_sms(data)
            return
        if path == "/outbound/webhook":
            url = str(data.get("url") or "")
            payload = data.get("payload")
            signature = str(data.get("signature") or "")
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "error": "bad_payload"})
                return
            ok, detail = forward_webhook(url, payload, signature)
            self.send_json(200 if ok else 502, {"ok": ok, "detail": detail})
            return

        self.send_json(404, {"ok": False, "error": "not_found"})

    def handle_sms(self, data: dict) -> None:
        if rate_limited():
            self.send_json(429, {"ok": False, "error": "rate_limited"})
            return

        phone = "".join(ch for ch in str(data.get("recipient") or "") if ch.isdigit())
        code = str(data.get("code") or "").strip()
        if not PHONE_RE.match(phone):
            self.send_json(400, {"ok": False, "error": "invalid_recipient"})
            return
        if not CODE_RE.match(code):
            self.send_json(400, {"ok": False, "error": "invalid_code"})
            return

        pattern = str(data.get("pattern_code") or "").strip()
        sender = str(data.get("sender") or "").strip()
        param = str(data.get("param_name") or "").strip() or IPPANEL_PARAM
        if pattern and not PATTERN_RE.match(pattern):
            self.send_json(400, {"ok": False, "error": "invalid_pattern"})
            return
        if sender and not SENDER_RE.match(sender):
            self.send_json(400, {"ok": False, "error": "invalid_sender"})
            return
        if not PARAM_KEY_RE.match(param):
            self.send_json(400, {"ok": False, "error": "invalid_param"})
            return

        ok, detail = send_pattern(phone, code, pattern, sender, param)
        if ok:
            log(f"otp sent to {mask_phone(phone)}")
            self.send_json(200, {"ok": True, "detail": detail})
        else:
            self.send_json(502, {"ok": False, "error": detail, "message": detail})


def main() -> None:
    if not TOKEN:
        log("WARNING: GATEWAY_TOKEN is empty; every request will be rejected")
    log(
        "starting on :8080 "
        f"(provider={'dry-run' if DRY_RUN else ('configured' if IPPANEL_KEY else 'missing')}, "
        f"webhook hosts={len(WEBHOOK_HOSTS)})"
    )
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
