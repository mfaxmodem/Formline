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


def static_url(path: str) -> str:
    """Cache-busted asset URL so a rebuilt container is picked up immediately."""
    full = os.path.join(BASE_DIR, "static", path)
    try:
        version = int(os.path.getmtime(full))
    except OSError:
        version = 0
    return f"/static/{path}?v={version}"


templates.env.globals["static_url"] = static_url
