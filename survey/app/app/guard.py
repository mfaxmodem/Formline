"""Request-level defenses: trusted client IP, security headers, rate limits.

Kept free of project imports so both the admin panel and the public router can
use it without circular imports.
"""

import os
import threading
import time
from urllib.parse import urlparse

BASE_URL = (os.getenv("BASE_URL", "") or "").rstrip("/")
PUBLIC_NETLOC = urlparse(BASE_URL).netloc.lower()
# Cookies carry the Secure flag only when the site is actually served over TLS,
# otherwise the browser would drop them on a plain-http deployment.
COOKIE_SECURE = BASE_URL.startswith("https://")

# Only honour forwarding headers when a reverse proxy in front of the app
# rewrites them. The edge nginx sets X-Forwarded-For to the real client address
# and discards whatever the client sent, so this cannot be spoofed.
TRUST_PROXY_HEADERS = (os.getenv("TRUST_PROXY_HEADERS", "0") or "").strip() == "1"

# Paths that are meant to be embedded in other sites (public forms and shared
# result links). Everything else refuses to be framed, which blocks clickjacking
# of the admin panel.
FRAMEABLE_PREFIXES = ("/f/", "/s/", "/static/")

BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "media-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; "
        "form-action 'self'; "
        "base-uri 'self'; "
        "object-src 'none'"
    ),
}

FRAME_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": BASE_HEADERS["Content-Security-Policy"]
    + "; frame-ancestors 'none'",
}


def client_ip(request) -> str:
    """Client address, from the proxy only when it is trusted to provide it."""
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def is_frameable(path: str) -> bool:
    return path.startswith(FRAMEABLE_PREFIXES)


def security_headers(path: str) -> dict:
    headers = dict(BASE_HEADERS)
    if is_frameable(path):
        headers["Content-Security-Policy"] = BASE_HEADERS["Content-Security-Policy"] + (
            "; frame-ancestors *"
        )
    else:
        headers["X-Frame-Options"] = "DENY"
        headers["Content-Security-Policy"] = FRAME_HEADERS["Content-Security-Policy"]
    return headers


def same_origin(request) -> bool:
    """Reject state-changing requests that a browser marks as cross-site.

    The session cookie is SameSite=Lax, so this is defense in depth for clients
    that do send one (older browsers, same-site subdomains). Requests without an
    Origin/Referer (curl, the API, form posts from our own pages in old
    browsers) are allowed, matching how SameSite=Lax behaves.
    """
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        return True
    source = urlparse(origin).netloc.lower()
    if not source:
        return True
    host = (request.headers.get("host") or "").lower()
    return source in (host, PUBLIC_NETLOC)


class RateLimiter:
    """Small in-process sliding-window counter (one uvicorn worker per container)."""

    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            entries = [stamp for stamp in self._hits.get(key, []) if stamp > cutoff]
            if len(entries) >= self.limit:
                self._hits[key] = entries
                return False
            entries.append(now)
            self._hits[key] = entries
            if len(self._hits) > 5000:  # keep memory bounded
                for stale in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
                    self._hits.pop(stale, None)
            return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


# Password and TOTP sign-in attempts, per client address and per account.
LOGIN_LIMITER = RateLimiter(limit=8, window_seconds=600)
TOTP_LIMITER = RateLimiter(limit=6, window_seconds=600)
