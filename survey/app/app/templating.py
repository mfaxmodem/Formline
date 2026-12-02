import os
from datetime import datetime

import jdatetime
from fastapi.templating import Jinja2Templates

from .helpers import rich_text

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa_num(value):
    if value is None:
        return ""
    return str(value).translate(FA_DIGITS)


def jdate(value, fmt="%Y/%m/%d %H:%M"):
    if not value:
        return ""
    try:
        if getattr(value, "tzinfo", None) is not None:
            value = value.replace(tzinfo=None)
        return jdatetime.datetime.fromgregorian(datetime=value).strftime(fmt)
    except Exception:
        return str(value)


def fa_dt(value, fmt="%Y/%m/%d %H:%M"):
    """Jalali text for an ISO datetime string (or a datetime object)."""
    if not value:
        return ""
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            value = datetime.fromisoformat(text)
        except ValueError:
            return text
    if getattr(value, "tzinfo", None) is not None:
        value = value.replace(tzinfo=None)
    try:
        return jdatetime.datetime.fromgregorian(datetime=value).strftime(fmt)
    except (ValueError, TypeError):
        return str(value)


templates.env.filters["fa"] = fa_num
templates.env.filters["jdate"] = jdate
templates.env.filters["fa_dt"] = fa_dt
templates.env.filters["rich"] = rich_text


UPLOAD_DIR = os.path.join(os.getenv("DATA_DIR", "/data"), "uploads")
MEDIA_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".mp4",
    ".m4v",
    ".webm",
    ".ogv",
    ".mov",
)


def media_present(url: str) -> bool:
    """True when an attached image or video still exists on disk.

    The public form renders the Persian fallback straight from the template for
    a deleted file, so no broken icon is requested at all.
    """
    path = (url or "").strip()
    if not path.startswith("/media/"):
        return bool(path)
    parts = path[len("/media/") :].split("/")
    if len(parts) != 2:
        return False
    form_id, name = parts
    safe = os.path.basename(name)
    if safe != name or os.path.splitext(safe)[1].lower() not in MEDIA_EXTENSIONS:
        return False
    return os.path.isfile(os.path.join(UPLOAD_DIR, "media", form_id, safe))


def static_url(path: str) -> str:
    """Cache-busted asset URL so a rebuilt container is picked up immediately."""
    full = os.path.join(BASE_DIR, "static", path)
    try:
        version = int(os.path.getmtime(full))
    except OSError:
        version = 0
    return f"/static/{path}?v={version}"


templates.env.globals["static_url"] = static_url
templates.env.globals["media_present"] = media_present
