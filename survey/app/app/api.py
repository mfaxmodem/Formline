import os
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .helpers import MULTI_TYPES, aggregate, max_score, score_answers
from .models import ApiToken, Form, Response

router = APIRouter(prefix="/api/v1")
TEHRAN = ZoneInfo("Asia/Tehran")


class SubmitPayload(BaseModel):
    answers: dict
    # Stable per-person id (employee code, national id, phone...). Required when
    # the form enforces one response per person, so the same rule as the web
    # form applies to API submissions.
    respondent_key: str | None = None


def authorized_form(slug: str, token: str, db: Session) -> Form:
    record = db.query(ApiToken).filter(ApiToken.token == token).first()
    if record is None:
        raise HTTPException(status_code=401, detail="توکن نامعتبر است")
    form = db.query(Form).filter(Form.slug == slug).first()
    if form is None:
        raise HTTPException(status_code=404, detail="پرسش‌نامه یافت نشد")
    if record.form_id and record.form_id != form.id:
        raise HTTPException(status_code=403, detail="این توکن برای این فرم صادر نشده است")
    return form


@router.get("/forms/{slug}")
def form_schema(
    slug: str,
    authorization: str = Header(""),
    db: Session = Depends(get_db),
):
    token = authorization.replace("Bearer", "").strip()
    form = authorized_form(slug, token, db)
    return {
        "id": form.id,
        "slug": form.slug,
        "title": form.title,
        "status": form.status,
        "max_score": max_score(list(form.questions)),
        "questions": [
            {
                "id": q.id,
                "type": q.qtype,
                "title": q.title,
                "required": q.required,
                "options": q.options or [],
                "config": {
                    key: q.cfg(key)
                    for key in ("min", "max", "step", "rows", "cols", "pattern")
                    if q.cfg(key) not in (None, "", [])
                },
            }
            for q in form.questions
        ],
    }


@router.post("/forms/{slug}/responses")
def submit(
    slug: str,
    payload: SubmitPayload,
    authorization: str = Header(""),
    db: Session = Depends(get_db),
):
    token = authorization.replace("Bearer", "").strip()
    form = authorized_form(slug, token, db)

    questions = list(form.questions)
    valid_ids = {str(q.id) for q in questions}
    answers = {
        str(key): value
        for key, value in (payload.answers or {}).items()
        if str(key) in valid_ids
    }

    missing = [
        q.title
        for q in questions
        if q.required
        and q.qtype != "section"
        and answers.get(str(q.id)) in (None, "", [], {})
    ]
    if missing:
        raise HTTPException(
            status_code=422, detail={"missing": missing, "message": "پاسخ سؤال‌های اجباری ناقص است"}
        )

    respondent_key = (payload.respondent_key or "").strip()[:90]
    if form.get_setting("one_per_person"):
        if not respondent_key:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "این پرسش‌نامه فقط یک پاسخ برای هر نفر می‌پذیرد؛ respondent_key را در بدنهٔ درخواست بفرستید."
                },
            )
        duplicate = (
            db.query(Response)
            .filter(
                Response.form_id == form.id,
                Response.respondent_key == respondent_key,
            )
            .first()
        )
        if duplicate:
            raise HTTPException(
                status_code=409, detail="برای این شناسه قبلاً پاسخ ثبت شده است"
            )

    score = score_answers(questions, answers) if form.get_setting("exam_mode") else None
    response = Response(
        form_id=form.id,
        answers=answers,
        score=score,
        meta={"ip": "api", "ua": "api"},
        respondent_key=respondent_key or None,
        submitted_at=datetime.now(TEHRAN),
    )
    db.add(response)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="برای این شناسه قبلاً پاسخ ثبت شده است"
        )
    db.refresh(response)
    return {
        "id": response.id,
        "score": response.score,
        "submitted_at": response.submitted_at.isoformat(),
    }


@router.get("/forms/{slug}/results")
def results(
    slug: str,
    authorization: str = Header(""),
    db: Session = Depends(get_db),
):
    token = authorization.replace("Bearer", "").strip()
    form = authorized_form(slug, token, db)
    responses = (
        db.query(Response).filter(Response.form_id == form.id).all()
    )
    answers_list = [r.answers or {} for r in responses]
    return {
        "form": {"id": form.id, "slug": form.slug, "title": form.title},
        "total": len(responses),
        "questions": [
            {
                "id": q.id,
                "title": q.title,
                "type": q.qtype,
                "summary": {
                    key: value
                    for key, value in aggregate(q, answers_list).items()
                    if key != "chart"
                },
            }
            for q in form.questions
            if q.qtype != "section"
        ],
    }
