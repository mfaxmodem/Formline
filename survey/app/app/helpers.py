import re
import statistics
from collections import Counter
from datetime import date as date_cls

from markupsafe import Markup, escape

TYPE_LABELS = {
    "short_text": "متن کوتاه",
    "long_text": "متن بلند",
    "radio": "تک‌گزینه‌ای",
    "checkbox": "چندگزینه‌ای",
    "select": "لیست کشویی",
    "ranking": "اولویت‌دهی (رتبه‌بندی)",
    "number": "عدد",
    "email": "ایمیل",
    "date": "تاریخ",
    "rating": "طیفی (۱ تا ۵)",
    "scale": "درجه‌بندی (۱ تا ۱۰)",
    "slider": "اسلایدر (بازهٔ عددی)",
    "matrix": "جدولی / ماتریسی",
    "file": "آپلود فایل",
    "signature": "امضا",
    "section": "توضیح / سرصفحه (بدون پاسخ)",
}

CHOICE_TYPES = {"radio", "checkbox", "select"}
MULTI_TYPES = {"checkbox", "ranking"}
NUMERIC_TYPES = {"number", "rating", "scale", "slider"}
NEEDS_OPTIONS = {"radio", "checkbox", "select", "ranking"}

PATTERNS = {
    "mobile": (r"^09\d{9}$", "شمارهٔ موبایل باید ۱۱ رقم و با 09 شروع شود"),
    "national": (r"^\d{10}$", "کد ملی باید ۱۰ رقم باشد"),
    "sheba": (r"^IR\d{24}$", "شمارهٔ شبا باید با IR شروع شود و ۲۴ رقم داشته باشد"),
    "postal": (r"^\d{10}$", "کد پستی باید ۱۰ رقم باشد"),
    "plate": (r"^\d{2}[آ-یA-Za-z]\d{3}-?\d{2}$", "پلاک باید مانند ۱۲ب۳۴۵-۶۷ باشد"),
    "phone": (r"^0\d{10}$", "شمارهٔ تلفن ثابت باید ۱۱ رقم و با 0 شروع شود"),
}

PATTERN_LABELS = {
    "": "بدون الگو",
    "mobile": "شمارهٔ موبایل",
    "national": "کد ملی",
    "sheba": "شمارهٔ شبا",
    "postal": "کد پستی",
    "plate": "پلاک خودرو",
    "phone": "تلفن ثابت",
}

CHART_COLORS = [
    "#0f766e",
    "#14b8a6",
    "#0ea5e9",
    "#6366f1",
    "#f59e0b",
    "#dc2626",
    "#65a30d",
    "#64748b",
    "#a855f7",
]

PIPE_RE = re.compile(r"\{\{\s*q(\d+)\s*\}\}")


# ---------------------------------------------------------------- rich text

BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
LINK_RE = re.compile(r"\[([^\]\n]{1,80})\]\(([^)\s]{1,300})\)")


def rich_text(value) -> Markup:
    """Tiny safe markup: **bold** and [text](http link), everything else escaped."""
    text = str(value or "")
    if not text:
        return Markup("")
    safe = str(escape(text))

    def link(match):
        label, url = match.group(1), match.group(2)
        # Absolute http(s) or a same-origin path; "//host" would silently leave
        # the site, so it is rejected too.
        if not re.match(r"^(https?://|/(?!/))", url):
            return label
        return (
            f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'
        )

    safe = LINK_RE.sub(link, safe)
    safe = BOLD_RE.sub(r"<strong>\1</strong>", safe)
    return Markup(safe.replace("\n", "<br>"))


# --------------------------------------------------------------- utilities


def strip_rich(text: str) -> str:
    """Plain text of a rich label, for exports, charts and results tables."""
    plain = BOLD_RE.sub(r"\1", str(text or ""))
    return LINK_RE.sub(r"\1", plain)


def label_of(question, value: str) -> str:
    for option in question.options or []:
        if option.get("id") == value:
            return strip_rich(option.get("label", ""))
    return str(value or "")


def merge_options(new_text: str, old_options: list | None) -> list[dict]:
    old = {str(o.get("label")): o for o in (old_options or [])}
    labels = [line.strip() for line in (new_text or "").splitlines() if line.strip()]
    result: list[dict] = []
    used: set[str] = set()
    counter = 1
    for label in labels:
        previous = old.get(label) or {}
        option_id = previous.get("id")
        while not option_id or option_id in used:
            option_id = f"o{counter}"
            counter += 1
        used.add(option_id)
        option = {"id": option_id, "label": label}
        if previous.get("media"):
            option["media"] = previous["media"]
        result.append(option)
    return result


def parse_lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def pipe_text(text: str, answers: dict, questions: list) -> str:
    """Replace {{q12}} placeholders with the answer to question 12."""
    if not text or "{{" not in text:
        return text
    index = {str(q.id): q for q in questions}

    def repl(match):
        question = index.get(match.group(1))
        if question is None:
            return ""
        return answer_text(question, (answers or {}).get(str(question.id)))

    return PIPE_RE.sub(repl, text)


# -------------------------------------------------------------- validation


PERSIAN_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
)


def national_digits(value: str) -> str:
    """Keep the digits of a national code typed on a Persian or Latin keyboard."""
    return re.sub(r"\D", "", str(value or "").translate(PERSIAN_DIGITS))


def valid_national_code(code: str) -> bool:
    if not code or len(code) != 10 or not code.isdigit():
        return False
    if len(set(code)) == 1:
        return False
    total = sum(int(code[i]) * (10 - i) for i in range(9))
    remainder = total % 11
    expected = remainder if remainder < 2 else 11 - remainder
    return int(code[9]) == expected


def pattern_error(question, value: str) -> str | None:
    pattern = question.cfg("pattern") or ""
    if not pattern or not value:
        return None
    if pattern == "national":
        return None if valid_national_code(value) else "کد ملی معتبر نیست"
    spec = PATTERNS.get(pattern)
    if not spec:
        return None
    regex, message = spec
    return None if re.match(regex, value.strip()) else message


LOGIC_OPS = ("answered", "not_answered", "eq", "neq", "gt", "lt")


def logic_rules(logic) -> list[dict]:
    """Support both the old single condition and the newer rule list."""
    if not isinstance(logic, dict) or not logic:
        return []
    rules = logic.get("rules")
    if isinstance(rules, list):
        return [rule for rule in rules if isinstance(rule, dict) and rule.get("qid")]
    if logic.get("qid"):
        return [
            {
                "qid": logic.get("qid"),
                "op": logic.get("op", "answered"),
                "value": logic.get("value", ""),
            }
        ]
    return []


def rule_matches(rule: dict, answers: dict, questions: list) -> bool:
    try:
        parent_id = int(rule.get("qid"))
    except (TypeError, ValueError):
        return True
    parent = next((q for q in questions if q.id == parent_id), None)
    if parent is None:
        return True

    raw = answers.get(str(parent.id))
    present = raw not in (None, "", [], {})
    op = rule.get("op", "answered")

    if op == "answered":
        return present
    if op == "not_answered":
        return not present

    target = str(rule.get("value") or "").strip()
    if not target:
        return True

    if parent.qtype == "matrix" and isinstance(raw, dict):
        matched = target in [str(v) for v in raw.values()]
    elif parent.qtype in MULTI_TYPES:
        matched = target in [label_of(parent, v) for v in (raw or [])]
    elif parent.qtype in NUMERIC_TYPES:
        matched = str(raw).strip() == target
    else:
        matched = label_of(parent, raw) == target

    if op == "neq":
        return not matched
    if op in ("gt", "lt"):
        try:
            left = float(str(raw).strip())
            right = float(target)
        except (TypeError, ValueError):
            return True
        return left > right if op == "gt" else left < right
    return matched


def is_visible(question, answers: dict, questions: list) -> bool:
    rules = logic_rules(question.logic)
    if not rules:
        return True
    results = [rule_matches(rule, answers, questions) for rule in rules]
    match = "any" if str((question.logic or {}).get("match")) == "any" else "all"
    return any(results) if match == "any" else all(results)


def answer_text(question, value) -> str:
    if value in (None, "", [], {}):
        return ""
    if question.qtype == "file" and isinstance(value, dict):
        return str(value.get("name") or "")
    if question.qtype == "signature":
        return "امضا ثبت شده"
    if question.qtype == "matrix" and isinstance(value, dict):
        return "، ".join(f"{row}: {col}" for row, col in value.items())
    if isinstance(value, list):
        if question.qtype == "ranking":
            digits = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
            return "، ".join(
                f"{str(index).translate(digits)}) {label_of(question, v)}"
                for index, v in enumerate(value, start=1)
            )
        return "، ".join(label_of(question, v) for v in value)
    if question.qtype in CHOICE_TYPES:
        return label_of(question, value)
    if question.qtype == "date":
        return fa_date(value)
    return strip_rich(value)


def fa_date(value) -> str:
    """Render an ISO date (as stored by the public form) in the Jalali calendar."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        import jdatetime

        parsed = date_cls.fromisoformat(text[:10])
    except (ValueError, TypeError):
        return text
    return jdatetime.date.fromgregorian(date=parsed).strftime("%Y/%m/%d")


# ----------------------------------------------------------------- scoring


def score_answers(questions: list, answers: dict) -> float | None:
    total = 0.0
    graded = 0
    for question in questions:
        correct = question.cfg("correct")
        if not correct:
            continue
        graded += 1
        points = float(question.cfg("score") or 1)
        value = answers.get(str(question.id))
        hit = correct in value if isinstance(value, list) else value == correct
        if hit:
            total += points
    return round(total, 2) if graded else None


def max_score(questions: list) -> float:
    total = 0.0
    for question in questions:
        if question.cfg("correct"):
            total += float(question.cfg("score") or 1)
    return round(total, 2)


# -------------------------------------------------------------- statistics


def describe_numbers(values: list) -> dict:
    numbers = []
    for value in values:
        try:
            numbers.append(float(value))
        except (TypeError, ValueError):
            pass
    if not numbers:
        return {"count": 0, "avg": 0, "min": 0, "max": 0, "median": 0, "mode": 0, "stdev": 0}
    counter = Counter(round(n, 2) for n in numbers)
    mode_value = counter.most_common(1)[0][0]
    return {
        "count": len(numbers),
        "avg": round(statistics.fmean(numbers), 2),
        "min": min(numbers),
        "max": max(numbers),
        "median": round(statistics.median(numbers), 2),
        "mode": mode_value,
        "stdev": round(statistics.pstdev(numbers), 2) if len(numbers) > 1 else 0,
    }


def donut_svg(rows: list, size: int = 130, thickness: int = 18) -> Markup:
    center = size / 2
    radius = (size - thickness) / 2
    circumference = 2 * 3.141592653589793 * radius
    offset = 0.0
    parts = []
    for index, row in enumerate(rows[:9]):
        pct = float(row.get("pct") or 0)
        if pct <= 0:
            continue
        dash = circumference * pct / 100
        parts.append(
            f'<circle cx="{center}" cy="{center}" r="{radius:.1f}" fill="none" '
            f'stroke="{CHART_COLORS[index % len(CHART_COLORS)]}" stroke-width="{thickness}" '
            f'stroke-dasharray="{dash:.2f} {circumference - dash:.2f}" '
            f'stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 {center} {center})"/>'
        )
        offset += dash
    if not parts:
        return Markup("")
    return Markup(
        f'<svg class="donut" width="{size}" height="{size}" '
        f'viewBox="0 0 {size} {size}" role="img" aria-label="نمودار">'
        + "".join(parts)
        + "</svg>"
    )


# ------------------------------------------------------------- aggregation


def aggregate(question, answers_list: list[dict]) -> dict:
    values = []
    for answers in answers_list:
        value = (answers or {}).get(str(question.id))
        if value in (None, "", [], {}):
            continue
        values.append(value)

    if question.qtype == "matrix":
        rows = question.cfg("rows") or []
        counts: Counter = Counter()
        for value in values:
            if isinstance(value, dict):
                counts.update(value.values())
        total = sum(counts.values()) or 1
        table = []
        for row in rows:
            per_row: Counter = Counter()
            for value in values:
                if isinstance(value, dict) and value.get(row):
                    per_row[value[row]] += 1
            table.append(
                {
                    "row": row,
                    "cells": [
                        {"col": col, "count": per_row[col], "pct": round(per_row[col] * 100 / len(values), 1)}
                        for col in (question.cfg("cols") or [])
                    ],
                }
            )
        return {"kind": "matrix", "table": table, "answered": len(values), "total": total}

    if question.qtype in CHOICE_TYPES:
        counts = Counter()
        for value in values:
            if isinstance(value, list):
                counts.update(value)
            else:
                counts[value] += 1
        total = sum(counts.values()) or 1
        rows = [
            {
                "label": label_of(question, key),
                "count": count,
                "pct": round(count * 100 / total, 1),
            }
            for key, count in counts.most_common()
        ]
        return {"kind": "choice", "rows": rows, "answered": len(values), "chart": donut_svg(rows)}

    if question.qtype == "ranking":
        positions: dict[str, list[int]] = {}
        for value in values:
            if not isinstance(value, list):
                continue
            for index, option_id in enumerate(value, start=1):
                positions.setdefault(option_id, []).append(index)
        rows = [
            {
                "label": label_of(question, option_id),
                "count": round(statistics.fmean(pos), 2),
                "pct": round(100 * len(pos) / (len(values) or 1), 1),
            }
            for option_id, pos in positions.items()
        ]
        rows.sort(key=lambda item: item["count"])
        return {"kind": "ranking", "rows": rows, "answered": len(values)}

    if question.qtype in NUMERIC_TYPES:
        stats = describe_numbers(values)
        return {"kind": "stats", **stats, "answered": len(values)}

    if question.qtype in ("file", "signature"):
        return {
            "kind": "files",
            "answered": len(values),
            "items": [v for v in values if isinstance(v, dict)][-20:],
        }

    return {
        "kind": "text",
        "lines": [str(v) for v in values[-20:]][::-1],
        "answered": len(values),
    }
