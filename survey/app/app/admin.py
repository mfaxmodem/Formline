import csv
import hmac
import io
import os
import re
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from . import guard, sms
from .database import get_db
from .helpers import (
    LOGIC_OPS,
    NEEDS_OPTIONS,
    PATTERN_LABELS,
    TYPE_LABELS,
    aggregate,
    answer_text,
    is_visible,
    logic_rules,
    max_score,
    merge_options,
    national_digits,
    parse_lines,
    valid_national_code,
)
from .models import (
    AccessCode,
    ApiToken,
    Comment,
    Form as FormModel,
    LoginCode,
    Question,
    Response,
    ShareLink,
    Tag,
    User,
    Visit,
)
from .security import (
    AuthRequired,
    new_code,
    new_token,
    new_totp_secret,
    otpauth_uri,
    hash_password,
    verify_password,
    verify_totp,
)

router = APIRouter()
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")
DATA_DIR = os.getenv("DATA_DIR", "/data")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mov": "video/quicktime",
}
IMAGE_TYPES = dict(MEDIA_TYPES)
MEDIA_MAX_BYTES = 6 * 1024 * 1024
VIDEO_MAX_BYTES = 40 * 1024 * 1024
TEHRAN = ZoneInfo("Asia/Tehran")
# "sms" (default): every panel user signs in with an SMS code. Password login
# stays available only from the server itself as a break-glass for operators.
LOGIN_MODE = os.getenv("LOGIN_MODE", "sms").strip().lower()


# ------------------------------------------------------------------ helpers


def current_user(request: Request, db: Session) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if user is None or not user.is_active:
        return None
    return user


def require_user(request: Request, db: Session) -> User:
    user = current_user(request, db)
    if user is None:
        raise AuthRequired()
    return user


def require_editor(request: Request, db: Session) -> User:
    user = require_user(request, db)
    if user.role == "viewer":
        raise HTTPException(status_code=403, detail="دسترسی ویرایش ندارید")
    return user


def require_admin(request: Request, db: Session) -> User:
    user = require_user(request, db)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="فقط مدیر سیستم")
    return user


def can_edit(user: User, form: FormModel) -> bool:
    if user.role == "admin":
        return True
    return user.role == "designer" and form.owner_id in (None, user.id)


def get_form_or_404(db: Session, form_id: int) -> FormModel:
    form = db.get(FormModel, form_id)
    if form is None:
        raise HTTPException(status_code=404, detail="پرسش‌نامه یافت نشد")
    return form


def can_view(user: User, form: FormModel) -> bool:
    """Admins and viewers see every form; designers only their own."""
    if user.role in ("admin", "viewer"):
        return True
    return form.owner_id in (None, user.id)


def visible_form(db: Session, user: User, form_id: int) -> FormModel:
    form = get_form_or_404(db, form_id)
    if not can_view(user, form):
        raise HTTPException(status_code=403, detail="این پرسش‌نامه در اختیار شما نیست")
    return form


def editable_form(db: Session, user: User, form_id: int) -> FormModel:
    form = get_form_or_404(db, form_id)
    if not can_edit(user, form):
        raise HTTPException(status_code=403, detail="این پرسش‌نامه در اختیار شما نیست")
    return form


def new_slug(db: Session) -> str:
    while True:
        slug = new_token(5).replace("-", "w").replace("_", "x")[:7]
        if not db.query(FormModel).filter(FormModel.slug == slug).first():
            return slug


def parse_dt(value: str | None) -> str:
    """Accept datetime-local input and store an ISO string with Tehran offset."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).replace(tzinfo=TEHRAN).isoformat()
    except ValueError:
        return ""


def bool_of(value) -> bool:
    return str(value or "").lower() in ("1", "true", "on", "yes")


def int_of(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def apply_settings(form: FormModel, data: dict) -> None:
    settings = dict(form.settings or {})
    settings["thanks"] = (data.get("thanks") or "").strip() or settings.get("thanks", "")
    settings["redirect_url"] = (data.get("redirect_url") or "").strip()
    settings["capacity"] = int_of(data.get("capacity"), 0)
    settings["one_per_person"] = bool_of(data.get("one_per_person"))
    settings["access_codes"] = bool_of(data.get("access_codes"))
    settings["otp"] = bool_of(data.get("otp"))
    settings["otp_pattern"] = (data.get("otp_pattern") or "").strip()
    settings["otp_sender"] = (data.get("otp_sender") or "").strip()
    settings["otp_param"] = (data.get("otp_param") or "").strip()
    settings["national_gate"] = bool_of(data.get("national_gate"))
    national_ids: list[str] = []
    for chunk in re.split(r"[\s,;،]+", str(data.get("national_ids") or "")):
        code = national_digits(chunk)
        if valid_national_code(code) and code not in national_ids:
            national_ids.append(code)
    settings["national_ids"] = national_ids[:20000]
    settings["captcha"] = bool_of(data.get("captcha"))
    settings["one_per_page"] = bool_of(data.get("one_per_page"))
    settings["start_at"] = parse_dt(data.get("start_at"))
    settings["end_at"] = parse_dt(data.get("end_at"))
    settings["shuffle_questions"] = bool_of(data.get("shuffle_questions"))
    settings["shuffle_options"] = bool_of(data.get("shuffle_options"))
    settings["duration_minutes"] = int_of(data.get("duration_minutes"), 0)
    settings["theme_color"] = (data.get("theme_color") or "#0f766e").strip()
    settings["font_family"] = (data.get("font_family") or "system").strip()
    settings["font_size"] = int_of(data.get("font_size"), 15)
    settings["logo_text"] = (data.get("logo_text") or "").strip()
    settings["exam_mode"] = bool_of(data.get("exam_mode"))
    settings["show_score"] = bool_of(data.get("show_score"))
    settings["webhook_url"] = (data.get("webhook_url") or "").strip()

    quota_qid = int_of(data.get("quota_qid"), 0)
    quotas: dict[str, int] = {}
    if quota_qid:
        prefix = f"quota_{quota_qid}_"
        for key, value in data.items():
            if not key.startswith(prefix):
                continue
            option_id = key[len(prefix) :]
            limit = int_of(value, 0)
            if option_id and limit > 0:
                quotas[option_id] = limit
    settings["quota_qid"] = quota_qid
    settings["quotas"] = quotas
    form.settings = settings


# --------------------------------------------------------------------- auth


@router.get("/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        return RedirectResponse("/", status_code=303)
    if not password_login_allowed(request):
        return RedirectResponse("/login/sms", status_code=303)
    return templates_response(request, "login.html", {"error": None})


def templates_response(request: Request, name: str, context: dict, status_code: int = 200):
    from .templating import templates

    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status_code
    )


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    if not password_login_allowed(request):
        return RedirectResponse("/login/sms", status_code=303)
    client = guard.client_ip(request) or "unknown"
    limit_keys = [f"ip:{client}", f"user:{username.strip().lower()}"]
    if not all(guard.LOGIN_LIMITER.allow(key) for key in limit_keys):
        return templates_response(
            request,
            "login.html",
            {"error": "تلاش‌های ورود بیش از حد مجاز بود؛ چند دقیقه بعد دوباره امتحان کنید."},
            429,
        )
    user = db.query(User).filter(User.username == username.strip()).first()
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        return templates_response(
            request, "login.html", {"error": "نام کاربری یا رمز عبور درست نیست."}, 400
        )
    for key in limit_keys:
        guard.LOGIN_LIMITER.reset(key)
    if user.totp_secret:
        request.session["pending_uid"] = user.id
        return RedirectResponse("/login/2fa", status_code=303)
    request.session["uid"] = user.id
    return RedirectResponse("/", status_code=303)


@router.get("/login/2fa")
def login_2fa_page(request: Request, db: Session = Depends(get_db)):
    if not request.session.get("pending_uid"):
        return RedirectResponse("/login", status_code=303)
    return templates_response(request, "login_2fa.html", {"error": None})


@router.post("/login/2fa")
def login_2fa_submit(
    request: Request, code: str = Form(""), db: Session = Depends(get_db)
):
    uid = request.session.get("pending_uid")
    user = db.get(User, uid) if uid else None
    if user is None:
        return RedirectResponse("/login", status_code=303)
    limit_key = f"totp:{user.id}"
    if not guard.TOTP_LIMITER.allow(limit_key):
        return templates_response(
            request,
            "login_2fa.html",
            {"error": "تلاش‌های بیش از حد مجاز؛ چند دقیقه بعد دوباره امتحان کنید."},
            429,
        )
    if not verify_totp(user.totp_secret or "", code):
        return templates_response(
            request, "login_2fa.html", {"error": "کد دو مرحله‌ای درست نیست."}, 400
        )
    guard.TOTP_LIMITER.reset(limit_key)
    request.session.pop("pending_uid", None)
    request.session["uid"] = user.id
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --------------------------------------------------------------- sms login


def request_ip(request: Request) -> str:
    """Client address, taken from a forwarding header only behind a trusted proxy."""
    return guard.client_ip(request)


def password_login_allowed(request: Request) -> bool:
    """SMS is the only login for network users; localhost is the break-glass."""
    if LOGIN_MODE != "sms":
        return True
    return request_ip(request) in ("127.0.0.1", "::1")


def login_sms_context(request: Request, error: str | None = None) -> dict:
    info = request.session.get("login_sms")
    phone = str(info.get("phone") or "") if isinstance(info, dict) else ""
    left = 0
    if phone and isinstance(info, dict) and info.get("at"):
        try:
            sent_at = datetime.fromisoformat(str(info["at"]))
            if sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=TEHRAN)
            left = max(int(sms.OTP_TTL - (datetime.now(TEHRAN) - sent_at).total_seconds()), 0)
        except ValueError:
            left = 0
    return {
        "error": error,
        "phone": sms.mask_phone(phone) if phone else "",
        "left": left,
        "sms_ready": sms.gateway_ready(),
        "password_login": password_login_allowed(request),
    }


@router.get("/login/sms")
def login_sms_page(request: Request):
    return templates_response(request, "login_sms.html", login_sms_context(request))


@router.post("/login/sms")
def login_sms_send(
    request: Request, phone: str = Form(""), db: Session = Depends(get_db)
):
    def fail(message: str, status_code: int = 400):
        request.session.pop("login_sms", None)
        return templates_response(
            request, "login_sms.html", login_sms_context(request, message), status_code
        )

    normalized = sms.normalize_phone(phone)
    if not re.match(r"^09\d{9}$", normalized):
        return fail("شمارهٔ موبایل باید ۱۱ رقم و با 09 شروع شود.")
    if not sms.gateway_ready():
        return fail("سرویس پیامک پیکربندی نشده است؛ با رمز عبور وارد شوید.", 503)

    current = datetime.now(TEHRAN)
    latest = (
        db.query(LoginCode)
        .filter(LoginCode.phone == normalized, LoginCode.sent_ok.is_(True))
        .order_by(LoginCode.id.desc())
        .first()
    )
    if latest and latest.sent_at:
        sent_at = latest.sent_at
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=TEHRAN)
        waited = (current - sent_at).total_seconds()
        if waited < sms.OTP_COOLDOWN:
            return fail(
                "کد قبلی به‌تازگی ارسال شده است؛ "
                f"{int(sms.OTP_COOLDOWN - waited) + 1} ثانیه دیگر تلاش کنید."
            )

    ip = request_ip(request)
    hourly = (
        db.query(func.count(LoginCode.id))
        .filter(
            LoginCode.ip == ip,
            LoginCode.sent_at >= current - timedelta(hours=1),
        )
        .scalar()
        or 0
    )
    if hourly >= sms.OTP_PER_HOUR:
        return fail("تعداد درخواست‌ها از این دستگاه زیاد است؛ یک ساعت دیگر تلاش کنید.", 429)

    daily = (
        db.query(func.count(LoginCode.id))
        .filter(
            LoginCode.phone == normalized,
            LoginCode.sent_at >= current - timedelta(days=1),
        )
        .scalar()
        or 0
    )
    if daily >= sms.OTP_PER_DAY:
        return fail(
            "برای این شماره در ۲۴ ساعت گذشته کد زیادی فرستاده شده است؛ بعداً تلاش کنید.",
            429,
        )

    user = (
        db.query(User)
        .filter(User.phone == normalized, User.is_active.is_(True))
        .first()
    )
    code = sms.new_otp()
    record = LoginCode(
        user_id=user.id if user else None,
        phone=normalized,
        code_hash=sms.hash_otp("login", normalized, code),
        expires_at=current + timedelta(seconds=sms.OTP_TTL),
        sent_at=current,
        ip=ip,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    if user is not None:
        ok, _ = sms.send_otp(normalized, code)
        record.sent_ok = ok
        if not ok:
            record.used_at = current
        db.commit()
        if not ok:
            return fail("ارسال پیامک انجام نشد؛ با رمز عبور وارد شوید.", 502)

    request.session["login_sms"] = {"phone": normalized, "at": current.isoformat()}
    return RedirectResponse("/login/sms", status_code=303)


@router.post("/login/sms/verify")
def login_sms_verify(
    request: Request, code: str = Form(""), db: Session = Depends(get_db)
):
    info = request.session.get("login_sms")
    if not isinstance(info, dict) or not info.get("phone"):
        return RedirectResponse("/login/sms", status_code=303)
    phone = str(info["phone"])
    current = datetime.now(TEHRAN)

    def fail(message: str):
        return templates_response(
            request, "login_sms.html", login_sms_context(request, message), 400
        )

    record = (
        db.query(LoginCode)
        .filter(
            LoginCode.phone == phone,
            LoginCode.used_at.is_(None),
            LoginCode.sent_ok.is_(True),
        )
        .order_by(LoginCode.id.desc())
        .first()
    )
    if record is None:
        return fail("کد فعالی برای این شماره نیست؛ دوباره درخواست کنید.")
    expires = record.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=TEHRAN)
    if expires <= current:
        record.used_at = current
        db.commit()
        return fail("زمان این کد به پایان رسیده است؛ کد تازه بگیرید.")
    if int(record.attempts or 0) >= sms.OTP_MAX_ATTEMPTS:
        record.used_at = current
        db.commit()
        return fail("تعداد تلاش‌های ناموفق زیاد بود؛ کد تازه بگیرید.")

    record.attempts = int(record.attempts or 0) + 1
    cleaned = re.sub(r"\D", "", code or "")
    if not cleaned or not hmac.compare_digest(
        sms.hash_otp("login", phone, cleaned), record.code_hash
    ):
        if record.attempts >= sms.OTP_MAX_ATTEMPTS:
            record.used_at = current
        db.commit()
        return fail("کد واردشده درست نیست.")

    record.used_at = current
    db.commit()
    user = db.get(User, record.user_id) if record.user_id else None
    if user is None or not user.is_active:
        request.session.pop("login_sms", None)
        return fail("این شماره به حساب فعالی متصل نیست.")

    request.session.pop("login_sms", None)
    if user.totp_secret:
        request.session["pending_uid"] = user.id
        return RedirectResponse("/login/2fa", status_code=303)
    request.session["uid"] = user.id
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------- dashboard


@router.get("/")
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    query = db.query(FormModel)
    if user.role == "designer":
        query = query.filter(
            (FormModel.owner_id == user.id) | (FormModel.owner_id.is_(None))
        )
    forms = query.order_by(FormModel.created_at.desc()).all()
    counts = dict(
        db.query(Response.form_id, func.count(Response.id))
        .group_by(Response.form_id)
        .all()
    )
    totals = {
        "forms": len(forms),
        "published": sum(1 for form in forms if form.status == "published"),
        "responses": sum(counts.values()),
        "questions": sum(len(form.questions) for form in forms),
    }
    return templates_response(
        request,
        "dashboard.html",
        {
            "user": user,
            "forms": forms,
            "counts": counts,
            "totals": totals,
            "base_url": BASE_URL,
            "can_edit": user.role in ("admin", "designer"),
            "is_admin": user.role == "admin",
        },
    )


def report_data(db: Session, user) -> tuple[list[dict], dict]:
    """Per-form participation numbers for the reports page and its exports."""
    query = db.query(FormModel)
    if user.role == "designer":
        query = query.filter(
            (FormModel.owner_id == user.id) | (FormModel.owner_id.is_(None))
        )
    forms = query.order_by(FormModel.created_at.desc()).all()

    counts = dict(
        db.query(Response.form_id, func.count(Response.id))
        .group_by(Response.form_id)
        .all()
    )
    visits = dict(
        db.query(Visit.form_id, func.count(Visit.id)).group_by(Visit.form_id).all()
    )
    last = dict(
        db.query(Response.form_id, func.max(Response.submitted_at))
        .group_by(Response.form_id)
        .all()
    )
    start = datetime.now(TEHRAN).replace(hour=0, minute=0, second=0, microsecond=0)
    today = dict(
        db.query(Response.form_id, func.count(Response.id))
        .filter(Response.submitted_at >= start)
        .group_by(Response.form_id)
        .all()
    )

    rows = []
    for form in forms:
        answers = counts.get(form.id, 0)
        seen = visits.get(form.id, 0)
        capacity = int(form.get_setting("capacity") or 0)
        rows.append(
            {
                "form": form,
                "questions": len([q for q in form.questions if q.qtype != "section"]),
                "responses": answers,
                "today": today.get(form.id, 0),
                "visits": seen,
                "completion": round(answers * 100 / seen, 1) if seen else 0,
                "last": last.get(form.id),
                "capacity": capacity,
                "fill": round(min(answers * 100 / capacity, 100), 1) if capacity else 0,
            }
        )

    totals = {
        "forms": len(rows),
        "published": sum(1 for row in rows if row["form"].status == "published"),
        "responses": sum(row["responses"] for row in rows),
        "today": sum(row["today"] for row in rows),
        "average": round(sum(row["responses"] for row in rows) / len(rows), 1)
        if rows
        else 0,
    }
    return rows, totals


@router.get("/reports")
def reports(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    rows, totals = report_data(db, user)
    top = max((row["responses"] for row in rows), default=0)
    chart = [
        {
            **row,
            "bar_pct": round(row["responses"] * 100 / top, 1) if top else 0,
            "share": round(row["responses"] * 100 / totals["responses"], 1)
            if totals["responses"]
            else 0,
        }
        for row in sorted(rows, key=lambda item: item["responses"], reverse=True)
    ]
    return templates_response(
        request,
        "reports.html",
        {
            "user": user,
            "rows": rows,
            "chart": chart,
            "totals": totals,
            "base_url": BASE_URL,
        },
    )


def report_columns(row: dict) -> list:
    import jdatetime

    form = row["form"]
    last = row["last"]
    if last is not None:
        last = jdatetime.datetime.fromgregorian(datetime=last.replace(tzinfo=None)).strftime(
            "%Y/%m/%d %H:%M"
        )
    status = {"published": "منتشرشده", "closed": "بسته"}.get(form.status, "پیش‌نویس")
    return [
        form.title,
        f"/f/{form.slug}",
        status,
        row["questions"],
        row["responses"],
        row["today"],
        row["visits"],
        row["completion"],
        row["capacity"] or "بی‌نهایت",
        last or "",
    ]


REPORT_HEADERS = [
    "پرسش‌نامه",
    "لینک",
    "وضعیت",
    "تعداد سؤال",
    "پاسخ‌ها",
    "امروز",
    "بازدید",
    "نرخ پاسخ‌دهی (٪)",
    "ظرفیت",
    "آخرین پاسخ",
]


@router.get("/reports.csv")
def reports_csv(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    rows, _ = report_data(db, user)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(REPORT_HEADERS)
    for row in rows:
        writer.writerow(report_columns(row))
    payload = "\ufeff" + buffer.getvalue()
    stamp = datetime.now(TEHRAN).strftime("%Y%m%d")
    return StreamingResponse(
        io.BytesIO(payload.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="survey-report-{stamp}.csv"'
        },
    )


@router.get("/reports.xlsx")
def reports_xlsx(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    from openpyxl import Workbook

    rows, _ = report_data(db, user)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "report"
    sheet.append(REPORT_HEADERS)
    for row in rows:
        sheet.append(report_columns(row))
    sheet.freeze_panes = "A2"
    widths = [34, 16, 12, 12, 10, 10, 10, 14, 10, 18]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    stamp = datetime.now(TEHRAN).strftime("%Y%m%d")
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="survey-report-{stamp}.xlsx"'
        },
    )


@router.post("/forms")
def create_form(
    request: Request,
    title: str = Form("پرسش‌نامه بدون عنوان"),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    form = FormModel(
        title=title.strip() or "پرسش‌نامه بدون عنوان",
        slug=new_slug(db),
        status="draft",
        description="",
        owner_id=user.id,
        settings={
            "thanks": "از اینکه وقت گذاشتید سپاسگزاریم.",
            "one_per_person": True,
        },
    )
    db.add(form)
    db.commit()
    db.refresh(form)
    return RedirectResponse(f"/forms/{form.id}", status_code=303)


@router.post("/forms/{form_id}/delete")
def delete_form(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    db.delete(form)
    db.commit()
    return RedirectResponse("/", status_code=303)


# ------------------------------------------------------------------ builder


@router.get("/forms/{form_id}")
def builder(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    return templates_response(
        request,
        "builder.html",
        {
            "user": user,
            "form": form,
            "types": TYPE_LABELS,
            "patterns": PATTERN_LABELS,
            "needs_options": NEEDS_OPTIONS,
            "logic_map": {q.id: logic_rules(q.logic) for q in form.questions},
            "quota_qid": int_of(form.get_setting("quota_qid"), 0),
            "quotas": form.get_setting("quotas") or {},
            "base_url": BASE_URL,
            "saved": request.query_params.get("saved") == "1",
            "readonly": not can_edit(user, form),
            "is_admin": user.role == "admin",
        },
    )


@router.post("/forms/{form_id}/meta")
async def update_meta(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    data = dict(await request.form())

    title = (data.get("title") or "").strip()
    if title:
        form.title = title
    form.description = (data.get("description") or "").strip()

    slug = (data.get("slug") or "").strip()
    if slug and slug != form.slug:
        clash = db.query(FormModel).filter(
            FormModel.slug == slug, FormModel.id != form.id
        ).first()
        if clash:
            return RedirectResponse(f"/forms/{form.id}?saved=0&slug_taken=1", status_code=303)
        form.slug = slug

    status = data.get("status") or form.status
    if status in ("draft", "published", "closed"):
        form.status = status

    apply_settings(form, data)
    form.updated_at = datetime.now(TEHRAN)
    db.commit()
    return RedirectResponse(f"/forms/{form.id}?saved=1", status_code=303)


def save_question_media(form_id: int, upload: UploadFile) -> str:
    """Store an uploaded image or video and return its public URL."""
    extension = os.path.splitext(upload.filename or "")[1].lower()
    if extension in IMAGE_TYPES:
        limit, too_big = MEDIA_MAX_BYTES, "حجم تصویر بیشتر از ۶ مگابایت است"
    elif extension in VIDEO_TYPES:
        limit, too_big = VIDEO_MAX_BYTES, "حجم ویدیو بیشتر از ۴۰ مگابایت است"
    else:
        raise HTTPException(
            status_code=400,
            detail="فقط تصویر PNG، JPG، WebP، GIF یا ویدیو MP4، WebM، OGG، MOV مجاز است",
        )
    folder = os.path.join(UPLOAD_DIR, "media", str(form_id))
    os.makedirs(folder, exist_ok=True)
    name = f"{secrets.token_hex(12)}{extension}"
    path = os.path.join(folder, name)
    size = 0
    with open(path, "wb") as handle:
        while True:
            chunk = upload.file.read(64 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                handle.close()
                os.remove(path)
                raise HTTPException(status_code=400, detail=too_big)
            handle.write(chunk)
    if size == 0:
        os.remove(path)
        raise HTTPException(status_code=400, detail="فایل رسانه خالی است")
    return f"/media/{form_id}/{name}"


def delete_media_file(url: str) -> None:
    """Remove the stored file behind a /media/... URL (best effort)."""
    if not url or not url.startswith("/media/"):
        return
    parts = url.strip("/").split("/")
    if len(parts) != 3 or not parts[1].isdigit() or os.path.basename(parts[2]) != parts[2]:
        return
    try:
        os.remove(os.path.join(UPLOAD_DIR, "media", parts[1], parts[2]))
    except OSError:
        pass


def attach_option_media(form_id: int, options: list[dict], uploads: list[UploadFile] | None) -> list[dict]:
    """Map uploaded images to options by their order in the options box."""
    for index, upload in enumerate(uploads or []):
        if index >= len(options):
            break
        if upload is None or not upload.filename:
            continue
        options[index]["media"] = save_question_media(form_id, upload)
    return options


@router.post("/forms/{form_id}/cover")
def upload_cover(
    form_id: int,
    request: Request,
    cover_file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    if cover_file is not None and cover_file.filename:
        form.set_setting("cover", save_question_media(form.id, cover_file))
        db.commit()
    return RedirectResponse(f"/forms/{form.id}?saved=1", status_code=303)


@router.post("/forms/{form_id}/cover/delete")
def delete_cover(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    form.set_setting("cover", "")
    db.commit()
    return RedirectResponse(f"/forms/{form.id}?saved=1", status_code=303)


@router.post("/forms/{form_id}/copy")
def copy_form(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    clone = FormModel(
        owner_id=form.owner_id,
        slug=secrets.token_urlsafe(6).replace("-", "").replace("_", ""),
        title=f"{form.title} (کپی)",
        description=form.description,
        status="draft",
        settings=dict(form.settings or {}),
    )
    db.add(clone)
    db.flush()
    for question in form.questions:
        db.add(
            Question(
                form_id=clone.id,
                position=question.position,
                qtype=question.qtype,
                title=question.title,
                help_text=question.help_text,
                required=question.required,
                options=list(question.options or []),
                logic=dict(question.logic or {}),
                config=dict(question.config or {}),
            )
        )
    db.commit()
    return RedirectResponse(f"/forms/{clone.id}?saved=1", status_code=303)


@router.post("/forms/{form_id}/questions")
def add_question(
    form_id: int,
    request: Request,
    qtype: str = Form("short_text"),
    title: str = Form(...),
    help_text: str = Form(""),
    required: str | None = Form(None),
    options: str = Form(""),
    rows: str = Form(""),
    cols: str = Form(""),
    pattern: str = Form(""),
    position: str = Form(""),
    media_file: UploadFile | None = File(None),
    option_media: list[UploadFile] | None = File(None),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    last = (
        db.query(func.max(Question.position))
        .filter(Question.form_id == form.id)
        .scalar()
        or 0
    )
    config: dict = {}
    if qtype == "matrix":
        config["rows"] = parse_lines(rows)
        config["cols"] = parse_lines(cols) or ["کم", "متوسط", "زیاد"]
    if qtype in ("slider", "scale"):
        config.update({"min": 0, "max": 10, "step": 1})
    if pattern in PATTERN_LABELS:
        config["pattern"] = pattern
    if media_file is not None and media_file.filename:
        config["media"] = save_question_media(form.id, media_file)
    option_list = merge_options(options, []) if qtype in NEEDS_OPTIONS else []
    if option_list:
        attach_option_media(form.id, option_list, option_media)
    question = Question(
        form_id=form.id,
        position=last + 1,
        qtype=qtype if qtype in TYPE_LABELS else "short_text",
        title=title.strip() or "سؤال بدون عنوان",
        help_text=help_text.strip(),
        required=bool(required),
        options=option_list,
        logic={},
        config=config,
    )
    db.add(question)
    db.commit()
    # A question dropped between two cards is created at the end, then moved
    # into the place the designer dropped it.
    if position.strip().isdigit():
        siblings = (
            db.query(Question)
            .filter(Question.form_id == form.id)
            .order_by(Question.position)
            .all()
        )
        current = next((i for i, item in enumerate(siblings) if item.id == question.id), None)
        target = max(0, min(int(position) - 1, len(siblings) - 1))
        if current is not None and current != target:
            siblings.insert(target, siblings.pop(current))
            for index, item in enumerate(siblings, start=1):
                item.position = index
            db.commit()
    # Land on the question that was just dropped in, instead of the top of the page.
    return RedirectResponse(
        f"/forms/{form.id}?new={question.id}#q{question.id}", status_code=303
    )


@router.post("/questions/{question_id}/update")
def update_question(
    question_id: int,
    request: Request,
    title: str = Form(...),
    help_text: str = Form(""),
    required: str | None = Form(None),
    options: str = Form(""),
    rows: str = Form(""),
    cols: str = Form(""),
    pattern: str = Form(""),
    min_value: str = Form(""),
    max_value: str = Form(""),
    step: str = Form(""),
    accept: str = Form(""),
    max_mb: str = Form(""),
    correct: str = Form(""),
    score: str = Form(""),
    media_file: UploadFile | None = File(None),
    option_media: list[UploadFile] | None = File(None),
    option_media_remove: list[str] | None = Form(None),
    media_remove: str = Form(""),
    logic_match: str = Form("all"),
    logic_qid1: str = Form(""),
    logic_op1: str = Form("answered"),
    logic_value1: str = Form(""),
    logic_qid2: str = Form(""),
    logic_op2: str = Form("answered"),
    logic_value2: str = Form(""),
    logic_qid3: str = Form(""),
    logic_op3: str = Form("answered"),
    logic_value3: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="سؤال یافت نشد")
    form = editable_form(db, user, question.form_id)

    question.title = title.strip() or question.title
    question.help_text = help_text.strip()
    question.required = bool(required)

    if question.qtype in NEEDS_OPTIONS:
        merged = attach_option_media(
            form.id, merge_options(options, question.options), option_media
        )
        dropped = {str(item) for item in (option_media_remove or [])}
        if dropped:
            for option in merged:
                if str(option.get("id")) in dropped:
                    delete_media_file(option.pop("media", ""))
        question.options = merged

    config = dict(question.config or {})
    if question.qtype == "matrix":
        config["rows"] = parse_lines(rows)
        config["cols"] = parse_lines(cols)
    if question.qtype in ("slider", "scale"):
        config["min"] = int_of(min_value, 0)
        config["max"] = int_of(max_value, 10)
        config["step"] = int_of(step, 1) or 1
    if question.qtype in ("short_text", "long_text", "email", "number"):
        config["pattern"] = pattern if pattern in PATTERN_LABELS else ""
    if question.qtype == "file":
        config["accept"] = accept.strip() or "image/*,application/pdf"
        config["max_mb"] = int_of(max_mb, 5) or 5
    if media_file is not None and media_file.filename:
        delete_media_file(config.get("media", ""))
        config["media"] = save_question_media(form.id, media_file)
    elif media_remove:
        delete_media_file(config.get("media", ""))
        config["media"] = ""
    config["correct"] = correct.strip() if correct in {o["id"] for o in question.options or []} else ""
    config["score"] = int_of(score, 1) or 1
    question.config = config

    rules = []
    for qid, op, value in (
        (logic_qid1, logic_op1, logic_value1),
        (logic_qid2, logic_op2, logic_value2),
        (logic_qid3, logic_op3, logic_value3),
    ):
        try:
            parent_id = int(qid)
        except (TypeError, ValueError):
            continue
        if parent_id == question.id:
            continue
        rules.append(
            {
                "qid": parent_id,
                "op": op if op in LOGIC_OPS else "answered",
                "value": (value or "").strip(),
            }
        )
    question.logic = (
        {
            "match": "any" if logic_match == "any" else "all",
            "rules": rules,
        }
        if rules
        else {}
    )

    db.commit()
    # Return to the same card, still open, so editing keeps its place.
    return RedirectResponse(
        f"/forms/{question.form_id}?saved=1#q{question_id}", status_code=303
    )


@router.post("/questions/{question_id}/delete")
def delete_question(question_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="سؤال یافت نشد")
    editable_form(db, user, question.form_id)
    form_id = question.form_id
    db.delete(question)
    db.commit()
    return RedirectResponse(f"/forms/{form_id}", status_code=303)


@router.post("/questions/{question_id}/move")
def move_question(
    question_id: int,
    request: Request,
    direction: str = Form("up"),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=404, detail="سؤال یافت نشد")
    editable_form(db, user, question.form_id)
    siblings = (
        db.query(Question)
        .filter(Question.form_id == question.form_id)
        .order_by(Question.position)
        .all()
    )
    index = next((i for i, q in enumerate(siblings) if q.id == question.id), -1)
    target = index - 1 if direction == "up" else index + 1
    if 0 <= index < len(siblings) and 0 <= target < len(siblings):
        siblings[index], siblings[target] = siblings[target], siblings[index]
        for position, item in enumerate(siblings, start=1):
            item.position = position
        db.commit()
    return RedirectResponse(f"/forms/{question.form_id}", status_code=303)


@router.post("/forms/{form_id}/questions/reorder")
def reorder_questions(
    form_id: int,
    request: Request,
    order: str = Form(""),
    db: Session = Depends(get_db),
):
    """Persist the order produced by dragging cards in the builder."""
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    wanted = [int(part) for part in re.split(r"[,\s]+", order.strip()) if part.isdigit()]
    siblings = (
        db.query(Question)
        .filter(Question.form_id == form.id)
        .order_by(Question.position)
        .all()
    )
    by_id = {item.id: item for item in siblings}
    if len(wanted) != len(siblings) or set(wanted) != set(by_id):
        raise HTTPException(status_code=400, detail="ترتیب سؤال‌ها معتبر نیست")
    for index, question_id in enumerate(wanted, start=1):
        by_id[question_id].position = index
    db.commit()
    return RedirectResponse(f"/forms/{form.id}?saved=1#qList", status_code=303)


@router.post("/forms/{form_id}/import")
async def import_questions(
    form_id: int,
    request: Request,
    file: UploadFile,
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    raw = await file.read()
    rows: list[list[str]] = []
    name = (file.filename or "").lower()

    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        sheet = workbook.active
        for row in sheet.iter_rows(values_only=True):
            rows.append([str(cell) if cell is not None else "" for cell in row])
    else:
        text = raw.decode("utf-8-sig", errors="ignore")
        for line in text.splitlines():
            rows.append([cell.strip() for cell in line.split(",")])

    last = (
        db.query(func.max(Question.position))
        .filter(Question.form_id == form.id)
        .scalar()
        or 0
    )
    type_by_label = {label: key for key, label in TYPE_LABELS.items()}
    created = 0
    for row in rows:
        if not row or not (row[0] or "").strip():
            continue
        if (row[0] or "").strip() in ("متن سؤال", "سوال", "question", "Question"):
            continue
        title = row[0].strip()
        qtype = type_by_label.get((row[1] if len(row) > 1 else "").strip(), "short_text")
        options_text = "\n".join(
            part.strip() for part in (row[2] if len(row) > 2 else "").split("|") if part.strip()
        )
        last += 1
        db.add(
            Question(
                form_id=form.id,
                position=last,
                qtype=qtype,
                title=title,
                options=merge_options(options_text, []) if qtype in NEEDS_OPTIONS else [],
                logic={},
                config={},
            )
        )
        created += 1
    db.commit()
    return RedirectResponse(f"/forms/{form.id}?saved=1", status_code=303)


# -------------------------------------------------------------- access codes


@router.get("/forms/{form_id}/codes")
def codes_page(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    codes = (
        db.query(AccessCode)
        .filter(AccessCode.form_id == form.id)
        .order_by(AccessCode.id.desc())
        .all()
    )
    return templates_response(
        request,
        "codes.html",
        {"user": user, "form": form, "codes": codes, "base_url": BASE_URL},
    )


@router.post("/forms/{form_id}/codes")
def generate_codes(
    form_id: int,
    request: Request,
    count: str = Form("20"),
    label: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    total = min(max(int_of(count, 20), 1), 500)
    for _ in range(total):
        code = new_code()
        while (
            db.query(AccessCode)
            .filter(AccessCode.form_id == form.id, AccessCode.code == code)
            .first()
        ):
            code = new_code()
        db.add(AccessCode(form_id=form.id, code=code, label=label.strip()))
    form.set_setting("access_codes", True)
    db.commit()
    return RedirectResponse(f"/forms/{form.id}/codes", status_code=303)


@router.post("/codes/{code_id}/delete")
def delete_code(code_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    code = db.get(AccessCode, code_id)
    if code is None:
        raise HTTPException(status_code=404, detail="کد یافت نشد")
    editable_form(db, user, code.form_id)
    form_id = code.form_id
    db.delete(code)
    db.commit()
    return RedirectResponse(f"/forms/{form_id}/codes", status_code=303)


@router.get("/forms/{form_id}/codes.csv")
def export_codes(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    codes = db.query(AccessCode).filter(AccessCode.form_id == form.id).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["code", "label", "used", "used_ip", "link"])
    for code in codes:
        writer.writerow(
            [
                code.code,
                code.label,
                code.used_at.strftime("%Y-%m-%d %H:%M") if code.used_at else "",
                code.used_ip,
                f"{BASE_URL}/f/{form.slug}?code={code.code}",
            ]
        )
    payload = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        io.BytesIO(payload.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="codes-{form.id}.csv"'},
    )


# ------------------------------------------------------------ share / embed


@router.get("/forms/{form_id}/embed")
def embed_page(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    public_url = f"{BASE_URL}/f/{form.slug}"
    return templates_response(
        request,
        "embed.html",
        {"user": user, "form": form, "public_url": public_url},
    )


@router.get("/forms/{form_id}/qr.png")
def qr_png(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    import qrcode

    image = qrcode.make(f"{BASE_URL}/f/{form.slug}")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="image/png")


@router.post("/forms/{form_id}/shares")
def create_share(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    db.add(ShareLink(form_id=form.id, token=new_token(16), role="viewer"))
    db.commit()
    return RedirectResponse(f"/forms/{form.id}/results", status_code=303)


@router.post("/shares/{share_id}/delete")
def delete_share(share_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    share = db.get(ShareLink, share_id)
    if share is None:
        raise HTTPException(status_code=404, detail="لینک یافت نشد")
    editable_form(db, user, share.form_id)
    form_id = share.form_id
    db.delete(share)
    db.commit()
    return RedirectResponse(f"/forms/{form_id}/results", status_code=303)


# -------------------------------------------------------------- api tokens


@router.get("/forms/{form_id}/api")
def api_page(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    tokens = db.query(ApiToken).filter(ApiToken.form_id == form.id).all()
    return templates_response(
        request,
        "api.html",
        {"user": user, "form": form, "tokens": tokens, "base_url": BASE_URL},
    )


@router.post("/forms/{form_id}/api")
def create_token(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    form = editable_form(db, user, form_id)
    db.add(ApiToken(form_id=form.id, name=f"token-{form.id}", token=new_token(24)))
    db.commit()
    return RedirectResponse(f"/forms/{form.id}/api", status_code=303)


@router.post("/tokens/{token_id}/delete")
def delete_token(token_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_editor(request, db)
    token = db.get(ApiToken, token_id)
    if token is None:
        raise HTTPException(status_code=404, detail="توکن یافت نشد")
    editable_form(db, user, token.form_id)
    form_id = token.form_id or 0
    db.delete(token)
    db.commit()
    return RedirectResponse(f"/forms/{form_id}/api", status_code=303)


# --------------------------------------------------------------- users/2fa


@router.get("/users")
def users_page(request: Request, db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    users = db.query(User).order_by(User.id).all()
    return templates_response(
        request, "users.html", {"user": admin, "users": users, "is_admin": True}
    )


@router.post("/users")
def create_user(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("designer"),
    phone: str = Form(""),
    db: Session = Depends(get_db),
):
    require_admin(request, db)
    username = username.strip()
    if not username or len(password) < 6:
        raise HTTPException(status_code=400, detail="نام کاربری یا رمز کوتاه است")
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=400, detail="این نام کاربری تکراری است")
    mobile = sms.normalize_phone(phone)
    if not re.match(r"^09\d{9}$", mobile):
        raise HTTPException(status_code=400, detail="شمارهٔ موبایل معتبر الزامی است")
    if db.query(User).filter(User.phone == mobile).first():
        raise HTTPException(status_code=400, detail="این شماره به کاربر دیگری وصل است")
    db.add(
        User(
            username=username,
            password_hash=hash_password(password),
            role=role if role in ("admin", "designer", "viewer") else "designer",
            phone=mobile,
        )
    )
    db.commit()
    return RedirectResponse("/users", status_code=303)


@router.post("/users/{user_id}/update")
def update_user(
    user_id: int,
    request: Request,
    role: str = Form("designer"),
    password: str = Form(""),
    phone: str = Form(""),
    is_active: str = Form(""),
    db: Session = Depends(get_db),
):
    admin = require_admin(request, db)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="کاربر یافت نشد")
    target.role = role if role in ("admin", "designer", "viewer") else target.role
    if password.strip():
        target.password_hash = hash_password(password.strip())
    mobile = sms.normalize_phone(phone)
    if mobile:
        if not re.match(r"^09\d{9}$", mobile):
            raise HTTPException(status_code=400, detail="شمارهٔ موبایل معتبر نیست")
        taken = (
            db.query(User)
            .filter(User.phone == mobile, User.id != target.id)
            .first()
        )
        if taken is not None:
            raise HTTPException(status_code=400, detail="این شماره به کاربر دیگری وصل است")
        target.phone = mobile
    if target.id != admin.id:
        target.is_active = bool_of(is_active)
    db.commit()
    return RedirectResponse("/users", status_code=303)


@router.post("/users/{user_id}/delete")
def delete_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="حساب خودتان را نمی‌توانید حذف کنید")
    target = db.get(User, user_id)
    if target:
        db.delete(target)
        db.commit()
    return RedirectResponse("/users", status_code=303)


@router.get("/account")
def account_page(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    pending = request.session.get("totp_secret")
    return templates_response(
        request,
        "account.html",
        {
            "user": user,
            "pending_secret": pending,
            "otpauth": otpauth_uri(pending, user.username) if pending else "",
            "message": request.query_params.get("ok"),
        },
    )


@router.post("/account/2fa/start")
def totp_start(request: Request, db: Session = Depends(get_db)):
    require_user(request, db)
    request.session["totp_secret"] = new_totp_secret()
    return RedirectResponse("/account", status_code=303)


@router.post("/account/2fa/enable")
def totp_enable(
    request: Request, code: str = Form(""), db: Session = Depends(get_db)
):
    user = require_user(request, db)
    secret = request.session.get("totp_secret")
    if not secret or not verify_totp(secret, code):
        return RedirectResponse("/account?ok=bad", status_code=303)
    user.totp_secret = secret
    request.session.pop("totp_secret", None)
    db.commit()
    return RedirectResponse("/account?ok=2fa", status_code=303)


@router.post("/account/2fa/disable")
def totp_disable(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    user.totp_secret = None
    db.commit()
    return RedirectResponse("/account?ok=off", status_code=303)


@router.post("/account/password")
def change_password(
    request: Request,
    current: str = Form(""),
    new_password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if not verify_password(current, user.password_hash) or len(new_password) < 6:
        return RedirectResponse("/account?ok=passfail", status_code=303)
    user.password_hash = hash_password(new_password)
    db.commit()
    return RedirectResponse("/account?ok=pass", status_code=303)


@router.post("/account/phone")
def change_phone(
    request: Request, phone: str = Form(""), db: Session = Depends(get_db)
):
    user = require_user(request, db)
    normalized = sms.normalize_phone(phone)
    if not re.match(r"^09\d{9}$", normalized):
        return RedirectResponse("/account?ok=phonefail", status_code=303)
    if normalized:
        taken = (
            db.query(User)
            .filter(User.phone == normalized, User.id != user.id)
            .first()
        )
        if taken is not None:
            return RedirectResponse("/account?ok=phonetaken", status_code=303)
    user.phone = normalized or None
    db.commit()
    return RedirectResponse("/account?ok=phone", status_code=303)


@router.get("/account/qr.png")
def account_qr(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    secret = request.session.get("totp_secret") or user.totp_secret
    if not secret:
        raise HTTPException(status_code=404)
    import qrcode

    image = qrcode.make(otpauth_uri(secret, user.username))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="image/png")


# ----------------------------------------------------------------- results


def load_responses(
    db: Session, form: FormModel, date_from: str, date_to: str, search: str
) -> list[Response]:
    responses = (
        db.query(Response)
        .filter(Response.form_id == form.id)
        .order_by(Response.submitted_at.desc())
        .all()
    )

    def local(value):
        return value.astimezone(TEHRAN) if value and value.tzinfo else value

    if date_from:
        try:
            start = datetime.fromisoformat(date_from).replace(tzinfo=TEHRAN)
            responses = [r for r in responses if r.submitted_at and r.submitted_at >= start]
        except ValueError:
            pass
    if date_to:
        try:
            end = datetime.fromisoformat(date_to).replace(tzinfo=TEHRAN)
            end = end.replace(hour=23, minute=59, second=59)
            responses = [r for r in responses if r.submitted_at and r.submitted_at <= end]
        except ValueError:
            pass
    if search:
        needle = search.strip()
        filtered = []
        for response in responses:
            blob = " ".join(str(v) for v in (response.answers or {}).values())
            if needle in blob or needle in str((response.meta or {}).get("ip", "")):
                filtered.append(response)
        responses = filtered
    return responses


def build_view(form: FormModel, responses: list[Response]) -> dict:
    answers_list = [r.answers or {} for r in responses]
    questions = [q for q in form.questions if q.qtype != "section"]
    breakdown = [{"question": q, "data": aggregate(q, answers_list)} for q in questions]
    today = datetime.now(TEHRAN).date()
    return {
        "questions": questions,
        "breakdown": breakdown,
        "answers_list": answers_list,
        "total": len(responses),
        "today_count": sum(
            1
            for r in responses
            if r.submitted_at and r.submitted_at.astimezone(TEHRAN).date() == today
        ),
        "avg_score": round(
            sum(r.score for r in responses if r.score is not None)
            / max(1, len([r for r in responses if r.score is not None])),
            2,
        )
        if any(r.score is not None for r in responses)
        else None,
    }


def national_report(form: FormModel, responses: list[Response]) -> dict | None:
    """Allowlist against the submitted national codes, for the owner's report."""
    if not form.get_setting("national_gate"):
        return None
    allowed = [str(code) for code in (form.get_setting("national_ids") or [])]
    taken: dict[str, Response] = {}
    for response in responses:
        key = response.respondent_key or ""
        if key.startswith("nid:"):
            taken[key[4:]] = response
    rows = []
    for code in allowed:
        response = taken.pop(code, None)
        rows.append({"code": code, "response": response, "done": response is not None})
    # Codes that answered but are no longer on the list (the list was edited).
    for code, response in taken.items():
        rows.append(
            {"code": code, "response": response, "done": True, "extra": True}
        )
    done = sum(1 for row in rows if row["done"] and not row.get("extra"))
    return {
        "rows": rows,
        "allowed": len(allowed),
        "done": done,
        "missing": max(len(allowed) - done, 0),
        "extra": sum(1 for row in rows if row.get("extra")),
        "rate": round(done * 100 / len(allowed), 1) if allowed else 0,
    }


@router.get("/forms/{form_id}/results")
def results(
    form_id: int,
    request: Request,
    date_from: str = "",
    date_to: str = "",
    q: str = "",
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    responses = load_responses(db, form, date_from, date_to, q)
    visits = db.query(func.count(Visit.id)).filter(Visit.form_id == form.id).scalar() or 0
    view = build_view(form, responses)
    # Coverage is measured over every response, not only the filtered ones.
    all_responses = db.query(Response).filter(Response.form_id == form.id).all()
    report = national_report(form, all_responses)
    shares = db.query(ShareLink).filter(ShareLink.form_id == form.id).all()
    completion = round(view["total"] * 100 / visits, 1) if visits else 0
    return templates_response(
        request,
        "results.html",
        {
            "user": user,
            "form": form,
            "responses": responses,
            "visits": visits,
            "completion": completion,
            "shares": shares,
            "base_url": BASE_URL,
            "filters": {"date_from": date_from, "date_to": date_to, "q": q},
            "answer_text": answer_text,
            "max_score": max_score([x for x in form.questions]),
            "types": TYPE_LABELS,
            "national_report": report,
            **view,
        },
    )


@router.get("/responses/{response_id}")
def response_detail(response_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    response = db.get(Response, response_id)
    if response is None:
        raise HTTPException(status_code=404, detail="پاسخ یافت نشد")
    form = visible_form(db, user, response.form_id)
    return templates_response(
        request,
        "response_detail.html",
        {
            "user": user,
            "form": form,
            "response": response,
            "questions": [q for q in form.questions if q.qtype != "section"],
            "answer_text": answer_text,
            "max_score": max_score(list(form.questions)),
        },
    )


@router.post("/responses/{response_id}/tags")
def add_tag(
    response_id: int,
    request: Request,
    label: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    response = db.get(Response, response_id)
    if response is None:
        raise HTTPException(status_code=404, detail="پاسخ یافت نشد")
    visible_form(db, user, response.form_id)
    if user.role != "viewer" and label.strip():
        db.add(Tag(response_id=response.id, label=label.strip(), author=user.username))
        db.commit()
    return RedirectResponse(f"/responses/{response_id}", status_code=303)


@router.post("/tags/{tag_id}/delete")
def delete_tag(tag_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="برچسب یافت نشد")
    response = db.get(Response, tag.response_id)
    if response is None:
        raise HTTPException(status_code=404, detail="پاسخ یافت نشد")
    visible_form(db, user, response.form_id)
    response_id = tag.response_id
    if user.role != "viewer":
        db.delete(tag)
        db.commit()
    return RedirectResponse(f"/responses/{response_id}", status_code=303)


@router.post("/responses/{response_id}/comments")
def add_comment(
    response_id: int,
    request: Request,
    body: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    response = db.get(Response, response_id)
    if response is None:
        raise HTTPException(status_code=404, detail="پاسخ یافت نشد")
    visible_form(db, user, response.form_id)
    if user.role != "viewer" and body.strip():
        db.add(Comment(response_id=response.id, body=body.strip(), author=user.username))
        db.commit()
    return RedirectResponse(f"/responses/{response_id}", status_code=303)


# ----------------------------------------------------------------- exports


@router.get("/forms/{form_id}/export.csv")
def export_csv(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    responses = (
        db.query(Response)
        .filter(Response.form_id == form.id)
        .order_by(Response.submitted_at)
        .all()
    )
    questions = [q for q in form.questions if q.qtype != "section"]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    columns = ["#", "تاریخ ثبت", "IP", "نمره"]
    columns += [q.title.replace("\n", " ") for q in questions]
    writer.writerow(columns)
    for index, response in enumerate(responses, start=1):
        answers = response.answers or {}
        writer.writerow(
            [
                index,
                response.submitted_at.strftime("%Y-%m-%d %H:%M"),
                (response.meta or {}).get("ip", ""),
                response.score if response.score is not None else "",
            ]
            + [answer_text(q, answers.get(str(q.id))) for q in questions]
        )

    payload = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        io.BytesIO(payload.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="form-{form.id}-responses.csv"'},
    )


@router.get("/forms/{form_id}/export.xlsx")
def export_xlsx(form_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    form = visible_form(db, user, form_id)
    from openpyxl import Workbook

    responses = (
        db.query(Response)
        .filter(Response.form_id == form.id)
        .order_by(Response.submitted_at)
        .all()
    )
    questions = [q for q in form.questions if q.qtype != "section"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "responses"
    sheet.append(["#", "تاریخ ثبت", "IP", "نمره"] + [q.title for q in questions])
    for index, response in enumerate(responses, start=1):
        answers = response.answers or {}
        sheet.append(
            [
                index,
                response.submitted_at.strftime("%Y-%m-%d %H:%M"),
                (response.meta or {}).get("ip", ""),
                response.score if response.score is not None else "",
            ]
            + [answer_text(q, answers.get(str(q.id))) for q in questions]
        )
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="form-{form.id}.xlsx"'},
    )
