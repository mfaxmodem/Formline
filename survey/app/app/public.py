import base64
import binascii
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .helpers import (
    MULTI_TYPES,
    NUMERIC_TYPES,
    answer_text,
    is_visible,
    national_digits,
    pattern_error,
    pipe_text,
    score_answers,
    valid_national_code,
)
from . import guard, sms
from .models import AccessCode, Form as FormModel, OtpCode, Question, Response, Visit
from .templating import templates

router = APIRouter()
TEHRAN = ZoneInfo("Asia/Tehran")
DATA_DIR = os.getenv("DATA_DIR", "/data")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")


# ----------------------------------------------------------------- helpers


def now() -> datetime:
    return datetime.now(TEHRAN)


def parse_setting_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=TEHRAN)
    except ValueError:
        return None


def get_form_or_404(db: Session, slug: str) -> FormModel:
    form = db.query(FormModel).filter(FormModel.slug == slug).first()
    if form is None:
        raise HTTPException(status_code=404, detail="پرسش‌نامه یافت نشد")
    return form


def thanks_text(form: FormModel) -> str:
    return form.get_setting("thanks") or "پاسخ شما ثبت شد. سپاسگزاریم."


def response_count(db: Session, form: FormModel) -> int:
    return db.query(func.count(Response.id)).filter(Response.form_id == form.id).scalar() or 0


DEVICE_COOKIE_AGE = 60 * 60 * 24 * 365 * 2
DUPLICATE_TEXT = "شما قبلاً به این پرسش‌نامه پاسخ داده‌اید."
NATIONAL_DUPLICATE_TEXT = "این کد ملی قبلاً در این پرسش‌نامه شرکت کرده است."
DUPLICATE_HEADING = "شما قبلاً در این پرسش‌نامه شرکت کرده‌اید"
INELIGIBLE_HEADING = "امکان شرکت شما در این پرسش‌نامه وجود ندارد"
NOT_ALLOWED_TEXT = (
    "کد ملی واردشده در فهرست افراد مجاز این پرسش‌نامه نیست. "
    "اگر فکر می‌کنید اشتباهی رخ داده، با برگزارکنندهٔ نظرسنجی تماس بگیرید."
)
NO_LIST_TEXT = (
    "فهرست افراد مجاز این پرسش‌نامه هنوز تنظیم نشده است؛ "
    "برای شرکت با برگزارکنندهٔ نظرسنجی تماس بگیرید."
)
# National-code attempts, per client address: the list itself is secret, so
# guessing must be slow even though the codes are only ten digits.
NATIONAL_LIMITER = guard.RateLimiter(limit=20, window_seconds=600)


def device_token(request: Request, form: FormModel) -> str:
    """Long-lived per-browser token; regenerates if the cookie is missing."""
    raw = request.cookies.get(f"pid_{form.id}") or ""
    if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", raw):
        return raw
    return secrets.token_urlsafe(24)


def set_device_cookie(response, form: FormModel, request: Request) -> None:
    if request.cookies.get(f"pid_{form.id}"):
        return
    response.set_cookie(
        f"pid_{form.id}",
        device_token(request, form),
        max_age=DEVICE_COOKIE_AGE,
        httponly=True,
        samesite="lax",
        secure=guard.COOKIE_SECURE,
        path="/",
    )


def identity_for(
    request: Request, form: FormModel, fingerprint: str, session_code: str | None
) -> tuple[str, str]:
    """Return (respondent key, device key) for the one-response-per-person rule.

    A verified phone number is the only exact identity, so OTP forms key on it.
    Access codes are single use, so they key on the code. Anonymous forms fall
    back to a device fingerprint (canvas + hardware + locale) with a browser
    cookie as a second signal.
    """
    if session_code and session_code.startswith("otp:"):
        return f"otp:{session_code.split(':', 1)[1]}", ""
    if session_code and session_code.startswith("nid:"):
        return session_code, ""
    if session_code:
        return f"code:{session_code}", ""
    token = device_token(request, form)
    clean = (fingerprint or "").strip()[:600]
    if clean:
        digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:40]
        return f"fp:{digest}", f"dev:{token}"
    ip = client_ip(request)
    ua = (request.headers.get("user-agent") or "")[:200]
    digest = hashlib.sha256(f"{token}|{ip}|{ua}".encode()).hexdigest()[:40]
    return f"dev:{digest}", f"dev:{token}"


def duplicate_reason(
    db: Session,
    request: Request,
    form: FormModel,
    session_code: str | None,
    fingerprint: str = "",
) -> str:
    """Return a message when this respondent already answered, else ""."""
    if not form.get_setting("one_per_person"):
        return ""
    if request.cookies.get(f"done_{form.id}"):
        return DUPLICATE_TEXT
    key, device = identity_for(request, form, fingerprint, session_code)
    conditions = [Response.respondent_key == key]
    if device:
        conditions.append(Response.device_key == device)
    exists = (
        db.query(Response.id)
        .filter(Response.form_id == form.id, or_(*conditions))
        .first()
    )
    return DUPLICATE_TEXT if exists else ""


def closed_reason(form: FormModel, count: int) -> str:
    if form.status != "published":
        return "این پرسش‌نامه فعال نیست."
    start = parse_setting_dt(form.get_setting("start_at"))
    end = parse_setting_dt(form.get_setting("end_at"))
    current = now()
    if start and current < start:
        return "زمان پاسخ‌دهی هنوز آغاز نشده است."
    if end and current > end:
        return "زمان پاسخ‌دهی به پایان رسیده است."
    capacity = int(form.get_setting("capacity") or 0)
    if capacity and count >= capacity:
        return "ظرفیت پاسخ‌دهی این پرسش‌نامه تکمیل شده است."
    return ""


def captcha_prompt(request: Request) -> str:
    if "captcha_a" not in request.session:
        request.session["captcha_a"] = random.randint(2, 9)
        request.session["captcha_b"] = random.randint(2, 9)
    a = request.session["captcha_a"]
    b = request.session["captcha_b"]
    return f"{a} + {b}"


def captcha_ok(request: Request, value: str) -> bool:
    try:
        expected = int(request.session.get("captcha_a", -1)) + int(
            request.session.get("captcha_b", -1)
        )
        return int(str(value).strip()) == expected
    except (TypeError, ValueError):
        return False


PUBLIC_FONT = '"Vazirmatn", "Segoe UI", Tahoma, sans-serif'


def theme_context(form: FormModel) -> dict:
    settings = form.settings or {}
    return {
        "theme_color": settings.get("theme_color") or "#0f766e",
        # Public forms always use the bundled Vazirmatn face, whatever older
        # rows may still hold in settings.font_family.
        "font_family": PUBLIC_FONT,
        "font_size": int(settings.get("font_size") or 15),
        "logo_text": settings.get("logo_text") or "",
        "cover": settings.get("cover") or "",
    }


def aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=TEHRAN)


def otp_sent_state(request: Request, form: FormModel) -> dict | None:
    info = request.session.get(f"otp_sent_{form.id}")
    if not isinstance(info, dict) or not info.get("phone"):
        return None
    try:
        sent_at = aware(datetime.fromisoformat(str(info.get("at") or "")))
    except ValueError:
        return None
    if sent_at is None:
        return None
    elapsed = (now() - sent_at).total_seconds()
    return {
        "phone": sms.mask_phone(str(info["phone"])),
        "left": max(int(sms.OTP_TTL - elapsed), 0),
    }


def gate_context(
    request: Request,
    form: FormModel,
    error: str | None = None,
    mode: str | None = None,
) -> dict:
    otp_mode = bool(form.get_setting("otp"))
    chosen = mode or ("otp" if otp_mode else "code")
    return {
        "form": form,
        "mode": chosen,
        "error": error,
        "sent": otp_sent_state(request, form) if chosen == "otp" else None,
        "sms_ready": sms.gateway_ready() if chosen == "otp" else True,
        "captcha": captcha_prompt(request)
        if form.get_setting("captcha") and chosen != "national"
        else "",
        **theme_context(form),
    }


def national_gate_on(form: FormModel) -> bool:
    return bool(form.get_setting("national_gate"))


def closed_page(
    request: Request,
    form: FormModel,
    heading: str,
    reason: str,
    status_code: int = 403,
):
    return templates.TemplateResponse(
        request=request,
        name="closed.html",
        context={
            "form": form,
            "heading": heading,
            "reason": reason,
            **theme_context(form),
        },
        status_code=status_code,
    )


def national_problem(form: FormModel, code: str) -> str:
    """Return a message when this national code may not answer, else ""."""
    allowed = {str(item) for item in (form.get_setting("national_ids") or [])}
    if not allowed:
        return NO_LIST_TEXT
    if code not in allowed:
        return NOT_ALLOWED_TEXT
    return ""


def national_used(db: Session, form: FormModel, code: str) -> bool:
    return (
        db.query(Response.id)
        .filter(
            Response.form_id == form.id,
            Response.respondent_key == f"nid:{code}",
        )
        .first()
        is not None
    )


def client_ip(request: Request) -> str:
    """Client address, from a forwarding header only behind a trusted proxy."""
    return guard.client_ip(request)


def record_visit(request: Request, form: FormModel, db: Session) -> None:
    key = f"visited_{form.id}"
    if request.session.get(key):
        return
    request.session[key] = True
    db.add(
        Visit(
            form_id=form.id,
            meta={
                "ip": client_ip(request),
                "ua": (request.headers.get("user-agent") or "")[:200],
            },
        )
    )
    db.commit()


def ordered_questions(form: FormModel, request: Request) -> list[Question]:
    questions = [q for q in form.questions]
    if form.get_setting("shuffle_questions"):
        random.shuffle(questions)
    return questions


def quota_state(form: FormModel, db: Session) -> dict:
    """Per-option remaining capacity for the form's quota question."""
    qid = form.get_setting("quota_qid")
    quotas = form.get_setting("quotas") or {}
    if not qid or not quotas:
        return {}
    try:
        qid = int(qid)
    except (TypeError, ValueError):
        return {}
    question = next((q for q in form.questions if q.id == qid), None)
    if question is None:
        return {}
    used = {str(option_id): 0 for option_id in quotas}
    for (answers,) in db.query(Response.answers).filter(Response.form_id == form.id):
        value = (answers or {}).get(str(qid))
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, str) and item in used:
                used[item] += 1
    options = {
        option_id: {
            "limit": int(limit),
            "used": used.get(str(option_id), 0),
            "left": max(int(limit) - used.get(str(option_id), 0), 0),
        }
        for option_id, limit in quotas.items()
    }
    return {"qid": qid, "question": question, "options": options}


def option_list(question: Question, form: FormModel) -> list[dict]:
    options = list(question.options or [])
    if form.get_setting("shuffle_options") and question.qtype in ("radio", "checkbox", "select"):
        random.shuffle(options)
    return options


def display_question(question: Question, answers: dict, questions: list) -> dict:
    return {
        "id": question.id,
        "title": pipe_text(question.title, answers, questions),
        "help": pipe_text(question.help_text, answers, questions),
    }


# -------------------------------------------------------------- public pages


@router.get("/f/{slug}")
def show_form(
    slug: str,
    request: Request,
    preview: int = 0,
    code: str = "",
    db: Session = Depends(get_db),
):
    form = get_form_or_404(db, slug)
    count = response_count(db, form)
    reason = closed_reason(form, count)

    if reason and not preview:
        return templates.TemplateResponse(
            request=request,
            name="closed.html",
            context={"form": form, "reason": reason, **theme_context(form)},
        )

    if request.query_params.get("change") and not preview:
        request.session.pop(f"otp_sent_{form.id}", None)
        return RedirectResponse(f"/f/{form.slug}", status_code=303)

    if form.get_setting("one_per_person") and not preview:
        duplicate = duplicate_reason(db, request, form, request.session.get(f"code_{form.id}"))
        if duplicate:
            return templates.TemplateResponse(
                request=request,
                name="closed.html",
                context={"form": form, "reason": duplicate, **theme_context(form)},
            )

    if form.get_setting("otp") and not preview:
        if not request.session.get(f"code_{form.id}"):
            return templates.TemplateResponse(
                request=request, name="gate.html", context=gate_context(request, form)
            )

    if national_gate_on(form) and not preview:
        if not (form.get_setting("national_ids") or []):
            return closed_page(request, form, INELIGIBLE_HEADING, NO_LIST_TEXT)
        verified = str(request.session.get(f"nid_{form.id}") or "")
        if not verified:
            return templates.TemplateResponse(
                request=request,
                name="gate.html",
                context=gate_context(request, form, mode="national"),
            )
        request.session[f"code_{form.id}"] = f"nid:{verified}"
        if national_used(db, form, verified):
            return closed_page(
                request,
                form,
                DUPLICATE_HEADING,
                NATIONAL_DUPLICATE_TEXT,
                409,
            )

    if form.get_setting("access_codes") and not preview:
        session_key = f"code_{form.id}"
        if code:
            record = (
                db.query(AccessCode)
                .filter(AccessCode.form_id == form.id, AccessCode.code == code.strip())
                .first()
            )
            if record and not record.used_at:
                request.session[session_key] = record.code
                record_visit(request, form, db)
                return RedirectResponse(f"/f/{form.slug}", status_code=303)
            return templates.TemplateResponse(
                request=request,
                name="gate.html",
                context=gate_context(
                    request, form, "این کد معتبر نیست یا قبلاً استفاده شده است."
                ),
                status_code=400,
            )
        if not request.session.get(session_key):
            return templates.TemplateResponse(
                request=request, name="gate.html", context=gate_context(request, form)
            )

    record_visit(request, form, db)
    questions = ordered_questions(form, request)
    page = templates.TemplateResponse(
        request=request,
        name="public_form.html",
        context={
            "form": form,
            "questions": questions,
            "preview": preview,
            "errors": [],
            "answers": {},
            "captcha": captcha_prompt(request) if form.get_setting("captcha") else "",
            "one_page": bool(form.get_setting("one_per_page")),
            "duration": int(form.get_setting("duration_minutes") or 0),
            "option_list": lambda q: option_list(q, form),
            "display": lambda q, a: display_question(q, a, questions),
            "quota": quota_state(form, db),
            "answers_map": {},
            "hidden_vars": {
                key: value
                for key, value in request.query_params.items()
                if key not in ("preview", "code")
            },
            **theme_context(form),
        },
    )
    set_device_cookie(page, form, request)
    return page


@router.post("/f/{slug}/code")
def submit_code(
    slug: str, request: Request, code: str = Form(""), db: Session = Depends(get_db)
):
    form = get_form_or_404(db, slug)
    record = (
        db.query(AccessCode)
        .filter(AccessCode.form_id == form.id, AccessCode.code == code.strip().upper())
        .first()
    )
    if not record or record.used_at:
        return templates.TemplateResponse(
            request=request,
            name="gate.html",
            context=gate_context(
                request, form, "کد واردشده معتبر نیست یا قبلاً استفاده شده است."
            ),
            status_code=400,
        )
    request.session[f"code_{form.id}"] = record.code
    return RedirectResponse(f"/f/{form.slug}", status_code=303)


# ------------------------------------------------------------ national gate


@router.post("/f/{slug}/national")
def national_verify(
    slug: str, request: Request, national: str = Form(""), db: Session = Depends(get_db)
):
    form = get_form_or_404(db, slug)
    if not national_gate_on(form):
        raise HTTPException(status_code=404, detail="این پرسش‌نامه بررسی کد ملی ندارد")

    reason = closed_reason(form, response_count(db, form))
    if reason:
        return templates.TemplateResponse(
            request=request,
            name="closed.html",
            context={"form": form, "reason": reason, **theme_context(form)},
            status_code=400,
        )

    def fail(message: str, status_code: int = 400):
        return templates.TemplateResponse(
            request=request,
            name="gate.html",
            context=gate_context(request, form, message, mode="national"),
            status_code=status_code,
        )

    if not NATIONAL_LIMITER.allow(f"nid:{client_ip(request)}"):
        return fail(
            "تلاش برای ثبت کد ملی زیاد بود؛ چند دقیقه بعد دوباره امتحان کنید.", 429
        )

    code = national_digits(national)
    if not valid_national_code(code):
        return fail("کد ملی معتبر نیست؛ ۱۰ رقم آن را درست وارد کنید.")

    problem = national_problem(form, code)
    if problem:
        return closed_page(request, form, INELIGIBLE_HEADING, problem, 403)

    if national_used(db, form, code):
        return closed_page(
            request, form, DUPLICATE_HEADING, NATIONAL_DUPLICATE_TEXT, 409
        )

    request.session[f"nid_{form.id}"] = code
    request.session[f"code_{form.id}"] = f"nid:{code}"
    request.session.pop(f"otp_sent_{form.id}", None)
    record_visit(request, form, db)
    return RedirectResponse(f"/f/{form.slug}", status_code=303)


# --------------------------------------------------------------- SMS OTP gate


@router.post("/f/{slug}/otp/send")
def otp_send(
    slug: str,
    request: Request,
    phone: str = Form(""),
    captcha: str = Form(""),
    db: Session = Depends(get_db),
):
    form = get_form_or_404(db, slug)
    if not form.get_setting("otp"):
        raise HTTPException(status_code=404, detail="این پرسش‌نامه ورود پیامکی ندارد")

    reason = closed_reason(form, response_count(db, form))
    if reason:
        return templates.TemplateResponse(
            request=request,
            name="closed.html",
            context={"form": form, "reason": reason, **theme_context(form)},
            status_code=400,
        )

    def fail(message: str, status_code: int = 400):
        return templates.TemplateResponse(
            request=request,
            name="gate.html",
            context=gate_context(request, form, message),
            status_code=status_code,
        )

    if form.get_setting("captcha") and not captcha_ok(request, captcha):
        request.session.pop("captcha_a", None)
        request.session.pop("captcha_b", None)
        return fail("پاسخ پرسش امنیتی درست نیست.")

    target = sms.normalize_phone(phone)
    if not re.match(r"^09\d{9}$", target):
        return fail("شمارهٔ موبایل باید ۱۱ رقم و با 09 شروع شود.")

    if not sms.gateway_ready():
        return fail("سرویس پیامک روی این سرور پیکربندی نشده است.", 503)

    current = now()
    requester_ip = client_ip(request)

    latest = (
        db.query(OtpCode)
        .filter(
            OtpCode.form_id == form.id,
            OtpCode.phone == target,
            OtpCode.sent_ok.is_(True),
        )
        .order_by(OtpCode.id.desc())
        .first()
    )
    if latest and latest.sent_at:
        waited = (current - aware(latest.sent_at)).total_seconds()
        if waited < sms.OTP_COOLDOWN:
            return fail(
                "کد قبلی به‌تازگی ارسال شده است؛ "
                f"{int(sms.OTP_COOLDOWN - waited) + 1} ثانیه دیگر تلاش کنید."
            )

    daily = (
        db.query(func.count(OtpCode.id))
        .filter(
            OtpCode.form_id == form.id,
            OtpCode.phone == target,
            OtpCode.sent_at >= current - timedelta(days=1),
        )
        .scalar()
        or 0
    )
    if daily >= sms.OTP_PER_DAY:
        return fail(
            "برای این شماره در ۲۴ ساعت گذشته کد زیادی فرستاده شده است؛ بعداً تلاش کنید.",
            429,
        )

    hourly = (
        db.query(func.count(OtpCode.id))
        .filter(
            OtpCode.form_id == form.id,
            OtpCode.ip == requester_ip,
            OtpCode.sent_at >= current - timedelta(hours=1),
        )
        .scalar()
        or 0
    )
    if hourly >= sms.OTP_PER_HOUR:
        return fail(
            "تعداد درخواست‌های ارسال کد از این دستگاه زیاد است؛ یک ساعت دیگر تلاش کنید.",
            429,
        )

    code = sms.new_otp()
    record = OtpCode(
        form_id=form.id,
        phone=target,
        code_hash=sms.hash_otp(form.id, target, code),
        expires_at=current + timedelta(seconds=sms.OTP_TTL),
        sent_at=current,
        ip=requester_ip,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    ok, problem = sms.send_otp(
        target,
        code,
        form.get_setting("otp_pattern") or "",
        form.get_setting("otp_sender") or "",
        form.get_setting("otp_param") or "",
    )
    record.sent_ok = ok
    if not ok:
        record.used_at = current
    db.commit()

    if not ok:
        return fail(f"ارسال پیامک انجام نشد: {problem}", 502)

    request.session[f"otp_sent_{form.id}"] = {
        "phone": target,
        "at": current.isoformat(),
    }
    return RedirectResponse(f"/f/{form.slug}", status_code=303)


@router.post("/f/{slug}/otp/verify")
def otp_verify(
    slug: str, request: Request, code: str = Form(""), db: Session = Depends(get_db)
):
    form = get_form_or_404(db, slug)
    info = request.session.get(f"otp_sent_{form.id}")
    if not isinstance(info, dict) or not info.get("phone"):
        return RedirectResponse(f"/f/{form.slug}", status_code=303)
    phone = str(info["phone"])
    current = now()

    def fail(message: str):
        return templates.TemplateResponse(
            request=request,
            name="gate.html",
            context=gate_context(request, form, message),
            status_code=400,
        )

    record = (
        db.query(OtpCode)
        .filter(
            OtpCode.form_id == form.id,
            OtpCode.phone == phone,
            OtpCode.used_at.is_(None),
            OtpCode.sent_ok.is_(True),
        )
        .order_by(OtpCode.id.desc())
        .first()
    )
    if record is None:
        return fail("کد فعالی برای این شماره نیست؛ دوباره درخواست کنید.")
    expires = aware(record.expires_at)
    if expires is None or expires <= current:
        record.used_at = current
        db.commit()
        return fail("زمان این کد به پایان رسیده است؛ کد تازه بگیرید.")
    if int(record.attempts or 0) >= sms.OTP_MAX_ATTEMPTS:
        record.used_at = current
        db.commit()
        return fail("تعداد تلاش‌های ناموفق زیاد بود؛ کد تازه بگیرید.")

    record.attempts = int(record.attempts or 0) + 1
    cleaned = re.sub(r"\D", "", code or "")
    expected = sms.hash_otp(form.id, phone, cleaned)
    if not cleaned or not hmac.compare_digest(expected, record.code_hash):
        if record.attempts >= sms.OTP_MAX_ATTEMPTS:
            record.used_at = current
        db.commit()
        return fail("کد واردشده درست نیست.")

    record.used_at = current
    db.commit()
    request.session[f"code_{form.id}"] = f"otp:{phone}"
    request.session.pop(f"otp_sent_{form.id}", None)
    record_visit(request, form, db)
    return RedirectResponse(f"/f/{form.slug}", status_code=303)


@router.get("/f/{slug}/thanks")
def thanks(slug: str, request: Request, db: Session = Depends(get_db)):
    form = get_form_or_404(db, slug)
    score = None
    max_points = None
    show_score = bool(form.get_setting("show_score"))
    last_id = request.session.pop(f"last_response_{form.id}", None)
    if last_id and show_score:
        response = db.get(Response, last_id)
        if response:
            score = response.score
            from .helpers import max_score

            max_points = max_score(list(form.questions))
    return templates.TemplateResponse(
        request=request,
        name="thanks.html",
        context={
            "form": form,
            "thanks": thanks_text(form),
            "score": score,
            "max_score": max_points,
            **theme_context(form),
        },
    )


# ------------------------------------------------------------------- upload


# Attachments a respondent may upload. The extension is the only thing the
# server trusts, and anything outside this list is rejected before it is stored.
ANSWER_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".csv",
    ".txt",
    ".zip",
    ".rar",
    ".7z",
    ".mp3",
    ".mp4",
    ".mov",
}
ANSWER_HARD_LIMIT = 40 * 1024 * 1024


def save_upload(form: FormModel, question: Question, upload: UploadFile) -> dict:
    folder = os.path.join(UPLOAD_DIR, str(form.id))
    os.makedirs(folder, exist_ok=True)
    extension = os.path.splitext(upload.filename or "")[1].lower()[:10]
    if extension not in ANSWER_EXTENSIONS:
        raise HTTPException(status_code=400, detail="پسوند این فایل برای پیوست مجاز نیست")
    try:
        wanted_mb = int(question.cfg("max_mb", 5) or 5)
    except (TypeError, ValueError):
        wanted_mb = 5
    limit = max(1, min(wanted_mb, 40)) * 1024 * 1024
    limit = min(limit, ANSWER_HARD_LIMIT)
    token = secrets.token_hex(12)
    path = os.path.join(folder, f"{token}{extension}")
    size = 0
    with open(path, "wb") as handle:
        while True:
            chunk = upload.file.read(1024 * 256)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                handle.close()
                os.remove(path)
                raise HTTPException(
                    status_code=400,
                    detail=f"حجم فایل بیشتر از {limit // (1024 * 1024)} مگابایت است",
                )
            handle.write(chunk)
    if size == 0:
        os.remove(path)
        raise HTTPException(status_code=400, detail="فایل خالی است")
    return {
        "name": upload.filename or f"{token}{extension}",
        "path": f"{form.id}/{token}{extension}",
        "size": size,
    }


def save_signature(form: FormModel, data_url: str) -> dict | None:
    if not data_url or "base64," not in data_url:
        return None
    payload = data_url.split("base64,", 1)[1]
    try:
        raw = base64.b64decode(payload)
    except (binascii.Error, ValueError):
        return None
    folder = os.path.join(UPLOAD_DIR, str(form.id))
    os.makedirs(folder, exist_ok=True)
    token = secrets.token_hex(12)
    with open(os.path.join(folder, f"{token}.png"), "wb") as handle:
        handle.write(raw)
    return {"name": "signature.png", "path": f"{form.id}/{token}.png", "size": len(raw)}


def validate_value(question: Question, value) -> str | None:
    if value in (None, "", [], {}):
        return None
    if question.qtype == "email":
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", str(value)):
            return "قالب ایمیل درست نیست"
    if question.qtype in ("short_text", "long_text", "number"):
        error = pattern_error(question, str(value))
        if error:
            return error
    if question.qtype == "date":
        try:
            datetime.fromisoformat(str(value)[:10])
        except ValueError:
            return "تاریخ معتبر نیست"
    if question.qtype in NUMERIC_TYPES:
        try:
            number = float(str(value))
        except (TypeError, ValueError):
            return "مقدار باید عدد باشد"
        low = float(question.cfg("min", 0))
        high = float(question.cfg("max", 10))
        if question.qtype in ("slider", "scale") and not (low <= number <= high):
            return f"مقدار باید بین {low:g} و {high:g} باشد"
    if question.qtype == "file" and isinstance(value, dict):
        limit = int(question.cfg("max_mb", 5)) * 1024 * 1024
        if int(value.get("size") or 0) > limit:
            return f"حجم فایل بیشتر از {question.cfg('max_mb', 5)} مگابایت است"
    return None


# ------------------------------------------------------------------- submit


def send_webhook(url: str, secret: str, payload: dict) -> None:
    """Send the webhook through the isolated gateway (web has no internet)."""
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if sms.gateway_ready():
            sms.forward_webhook(url, payload, signature)
            return
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "X-Signature": signature},
            method="POST",
        )
        urllib.request.urlopen(request, timeout=5).read()
    except Exception:
        pass


@router.post("/f/{slug}")
async def submit_form(
    slug: str,
    request: Request,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
):
    form = get_form_or_404(db, slug)
    count = response_count(db, form)
    reason = closed_reason(form, count)
    if reason:
        return templates.TemplateResponse(
            request=request,
            name="closed.html",
            context={"form": form, "reason": reason, **theme_context(form)},
            status_code=400,
        )

    session_code = request.session.get(f"code_{form.id}")
    if (form.get_setting("access_codes") or form.get_setting("otp")) and not session_code:
        return RedirectResponse(f"/f/{form.slug}", status_code=303)

    national = ""
    if national_gate_on(form):
        national = str(request.session.get(f"nid_{form.id}") or "")
        if not national:
            return RedirectResponse(f"/f/{form.slug}", status_code=303)
        session_code = f"nid:{national}"
        if national_used(db, form, national):
            return closed_page(
                request, form, DUPLICATE_HEADING, NATIONAL_DUPLICATE_TEXT, 409
            )

    form_data = await request.form()
    questions = list(form.questions)

    fingerprint = str(form_data.get("_fp") or "")[:600]
    respondent_key = device_key = ""
    if form.get_setting("one_per_person"):
        duplicate = duplicate_reason(db, request, form, session_code, fingerprint)
        if duplicate:
            return closed_page(
                request, form, DUPLICATE_HEADING, duplicate, 409
            )
    # A verified national code is a firm identity even when the "one response"
    # switch is off: the same code may never answer twice.
    if form.get_setting("one_per_person") or national:
        respondent_key, device_key = identity_for(request, form, fingerprint, session_code)

    if form.get_setting("captcha") and not captcha_ok(request, form_data.get("captcha") or ""):
        request.session.pop("captcha_a", None)
        request.session.pop("captcha_b", None)
        return templates.TemplateResponse(
            request=request,
            name="public_form.html",
            context={
                "form": form,
                "questions": questions,
                "preview": 0,
                "errors": ["پاسخ پرسش امنیتی درست نیست."],
                "answers": {},
                "captcha": captcha_prompt(request),
                "one_page": bool(form.get_setting("one_per_page")),
                "duration": int(form.get_setting("duration_minutes") or 0),
                "option_list": lambda q: option_list(q, form),
                "display": lambda q, a: display_question(q, a, questions),
                "quota": quota_state(form, db),
                "answers_map": {},
                "hidden_vars": {},
                **theme_context(form),
            },
            status_code=400,
        )

    answers: dict[str, object] = {}
    errors: list[str] = []

    for question in questions:
        if question.qtype == "section":
            continue
        key = f"q_{question.id}"
        value: object = ""

        if question.qtype == "file":
            upload = form_data.get(key)
            if hasattr(upload, "filename") and getattr(upload, "filename", None):
                value = save_upload(form, question, upload)
        elif question.qtype == "signature":
            signature = save_signature(form, str(form_data.get(key) or ""))
            if signature:
                value = signature
        elif question.qtype == "matrix":
            matrix = {}
            for row in question.cfg("rows") or []:
                column = form_data.get(f"m_{question.id}_{row}")
                if column:
                    matrix[row] = str(column)
            value = matrix
        elif question.qtype == "ranking":
            raw = str(form_data.get(key) or "")
            value = [part.strip() for part in raw.split(",") if part.strip()]
        elif question.qtype in MULTI_TYPES:
            value = [str(v) for v in form_data.getlist(key)]
        elif question.qtype in NUMERIC_TYPES:
            value = str(form_data.get(key) or "").strip()
        else:
            value = str(form_data.get(key) or "").strip()

        answers[str(question.id)] = value

    hidden = {
        key[2:]: str(value)[:300]
        for key, value in form_data.items()
        if key.startswith("v_") and isinstance(value, str)
    }

    quota = quota_state(form, db)
    if quota:
        chosen = answers.get(str(quota["qid"]))
        chosen_list = chosen if isinstance(chosen, list) else [chosen]
        labels = {
            str(option.get("id")): option.get("label", "")
            for option in quota["question"].options or []
        }
        for option_id in chosen_list:
            state = quota["options"].get(str(option_id))
            if state and state["left"] <= 0:
                errors.append(
                    f"ظرفیت گزینهٔ «{labels.get(str(option_id), '')}» تکمیل شده است."
                )

    for question in questions:
        if question.qtype == "section":
            continue
        if not is_visible(question, answers, questions):
            continue
        value = answers.get(str(question.id))
        if question.required and value in (None, "", [], {}):
            errors.append(question.title)
            continue
        problem = validate_value(question, value)
        if problem:
            errors.append(f"{question.title}: {problem}")

    if errors:
        return templates.TemplateResponse(
            request=request,
            name="public_form.html",
            context={
                "form": form,
                "questions": questions,
                "preview": 0,
                "errors": errors,
                "answers": answers,
                "captcha": captcha_prompt(request) if form.get_setting("captcha") else "",
                "one_page": bool(form.get_setting("one_per_page")),
                "duration": int(form.get_setting("duration_minutes") or 0),
                "option_list": lambda q: option_list(q, form),
                "display": lambda q, a: display_question(q, a, questions),
                "quota": quota_state(form, db),
                "answers_map": answers,
                "hidden_vars": {},
                **theme_context(form),
            },
            status_code=400,
        )

    client_ip = guard.client_ip(request)

    score = score_answers(questions, answers) if form.get_setting("exam_mode") else None
    response = Response(
        form_id=form.id,
        answers=answers,
        score=score,
        meta={
            "ip": client_ip,
            "ua": (request.headers.get("user-agent") or "")[:300],
            "vars": hidden,
            "code": session_code or "",
            "phone": session_code.split(":", 1)[1]
            if (session_code or "").startswith("otp:")
            else "",
        },
        respondent_key=respondent_key or None,
        device_key=device_key or None,
        submitted_at=now(),
    )
    db.add(response)

    if session_code:
        record = (
            db.query(AccessCode)
            .filter(AccessCode.form_id == form.id, AccessCode.code == session_code)
            .first()
        )
        if record and not record.used_at:
            record.used_at = now()
            record.used_ip = client_ip

    try:
        db.commit()
    except IntegrityError:
        # A simultaneous submit from the same person slipped past the check;
        # the unique index on (form_id, respondent_key) is the final guard.
        db.rollback()
        return closed_page(request, form, DUPLICATE_HEADING, DUPLICATE_TEXT, 409)
    db.refresh(response)
    request.session[f"last_response_{form.id}"] = response.id

    webhook_url = form.get_setting("webhook_url")
    if webhook_url:
        background.add_task(
            send_webhook,
            webhook_url,
            f"whsec_{form.id}",
            {
                "form": {"id": form.id, "slug": form.slug, "title": form.title},
                "response": {
                    "id": response.id,
                    "submitted_at": response.submitted_at.isoformat(),
                    "score": response.score,
                    "answers": answers,
                },
            },
        )

    redirect_url = (form.get_setting("redirect_url") or "").strip()
    if redirect_url:
        target = RedirectResponse(redirect_url, status_code=303)
        if form.get_setting("one_per_person"):
            target.set_cookie(
                f"done_{form.id}",
                "1",
                max_age=60 * 60 * 24 * 365,
                httponly=True,
                samesite="lax",
                secure=guard.COOKIE_SECURE,
            )
            set_device_cookie(target, form, request)
        return target

    result = RedirectResponse(f"/f/{form.slug}/thanks", status_code=303)
    if form.get_setting("one_per_person"):
        result.set_cookie(
            f"done_{form.id}",
            "1",
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="lax",
            secure=guard.COOKIE_SECURE,
        )
        set_device_cookie(result, form, request)
    return result


# -------------------------------------------------------------------- files


MEDIA_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mov": "video/quicktime",
}


@router.get("/media/{form_id}/{name}")
def serve_media(form_id: int, name: str):
    """Public URL for images attached to questions."""
    from fastapi.responses import FileResponse

    safe = os.path.basename(name)
    extension = os.path.splitext(safe)[1].lower()
    mime = MEDIA_MIME.get(extension)
    if not mime or safe != name:
        raise HTTPException(status_code=404, detail="تصویر یافت نشد")
    path = os.path.join(UPLOAD_DIR, "media", str(form_id), safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="تصویر یافت نشد")
    return FileResponse(
        path,
        media_type=mime,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/files/{form_id}/{name}")
def serve_file(
    form_id: int, name: str, request: Request, db: Session = Depends(get_db)
):
    from .admin import current_user, get_form_or_404

    user = current_user(request, db)
    if user is None:
        raise HTTPException(status_code=403, detail="دسترسی ندارید")
    form = get_form_or_404(db, form_id)
    # A designer may only fetch attachments of forms they can edit; viewers and
    # admins keep read access to every form they can already list.
    if user.role == "designer" and form.owner_id not in (None, user.id):
        raise HTTPException(status_code=403, detail="این پرسش‌نامه در اختیار شما نیست")
    safe = os.path.basename(name)
    if safe != name:
        raise HTTPException(status_code=404, detail="فایل یافت نشد")
    extension = os.path.splitext(safe)[1].lower()
    path = os.path.join(UPLOAD_DIR, str(form_id), safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="فایل یافت نشد")
    guess = "image/png" if extension == ".png" else "application/octet-stream"
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if extension not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        # Anything else is downloaded, never rendered in the app's origin.
        headers["Content-Disposition"] = f'attachment; filename="{safe}"'
    from fastapi.responses import FileResponse

    return FileResponse(path, media_type=guess, headers=headers)


# ------------------------------------------------------------ shared results


@router.get("/s/{token}")
def shared_results(token: str, request: Request, db: Session = Depends(get_db)):
    from .models import ShareLink
    from .admin import build_view

    share = db.query(ShareLink).filter(ShareLink.token == token).first()
    if share is None:
        raise HTTPException(status_code=404, detail="لینک اشتراک معتبر نیست")
    form = db.get(FormModel, share.form_id)
    if form is None:
        raise HTTPException(status_code=404, detail="پرسش‌نامه یافت نشد")
    responses = (
        db.query(Response)
        .filter(Response.form_id == form.id)
        .order_by(Response.submitted_at.desc())
        .all()
    )
    view = build_view(form, responses)
    return templates.TemplateResponse(
        request=request,
        name="results.html",
        context={
            "user": None,
            "form": form,
            "responses": responses,
            "visits": 0,
            "completion": 0,
            "shares": [],
            "base_url": "",
            "filters": {"date_from": "", "date_to": "", "q": ""},
            "answer_text": answer_text,
            "max_score": None,
            "types": {},
            "readonly": True,
            **view,
        },
    )
