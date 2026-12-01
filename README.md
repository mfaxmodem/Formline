# Formline — سازمانی پرسش‌نامه‌ساز

A self-hosted, offline-first survey and form builder for organizations. Persian (RTL) UI, SMS one-time-code access for respondents, per-question analytics and Excel/CSV exports. Built to run on a single LAN server with no internet access at the application layer.

فرم‌لاین/پرسش‌نامه‌ساز سازمانی، کاملاً خودمیزبان و مناسب شبکهٔ داخلی: طراحی پرسش‌نامه، انتشار با رمز پیامکی یا کد دسترسی، تحلیل پاسخ‌ها و خروجی اکسل، با رابط کاربری فارسی و راست‌به‌چپ.

> This repository is a working deployment, not a hosted SaaS. Secrets (database password, session key, SMS provider key) live in `.env` and are never committed.

---

## Features

**Questionnaire design**
- 16 question types: short/long text, single & multi choice, dropdown, ranking, number, email, date (Jalali picker), rating, scale, slider, matrix, file upload, signature, section headings.
- Rich text in titles, help text and options: `**bold**` and `[label](https://link)` (rendered safely, escaped first).
- Image or video media per question (images ≤ 6 MB, videos ≤ 40 MB), plus per-option images mapped in order.
- Full-width cover image per questionnaire.
- Multi-condition branching: up to three rules combined with AND/OR (answered, not answered, equals, not equals, greater, less).
- Per-group quotas: cap responses for each option of a choice question; full options disable themselves and are rejected server-side.
- Conditional scoring key, exam mode, shuffle questions/options.

**Distribution & access**
- Public link `/f/<slug>` with preview mode.
- SMS one-time code gate: single card, six-box code input, autofill/paste, auto-submit.
- Offline access codes (single use) and optional math captcha.
- One response per person: verified phone for OTP forms, device fingerprint + cookie otherwise, unique index as final guard. The same rule applies to API submissions via `respondent_key`.
- Start/end windows, total capacity, answer time limit, draft autosave and resume in the browser.

**Analysis & administration**
- Per-question analytics: donut + bars for choices, ranking averages, numeric statistics, matrix tables, file lists, text answers.
- Reports page: KPI tiles, per-questionnaire response bar chart, CSV and Excel exports (Jalali dates, UTF-8 BOM).
- Response detail with tags and comments, share links for read-only results, webhooks on submit.
- Roles: admin / designer / viewer, with ownership filtering.
- Panel sign-in with SMS code (password login only as an operator break-glass on the server).

---

## Architecture

```
edge (nginx, published :8090)
 └── gateway (SMS + webhook egress, read-only, no volumes)
 └── web (FastAPI + Jinja2, internal network only)
      └── db (PostgreSQL 16, internal network only)
```

- `web` is built from `survey/app` (FastAPI, SQLAlchemy 2, PostgreSQL).
- The only container with internet egress is `gateway`; the app and database sit on an `internal: true` Docker network with no published database port.
- Media uploads and the database use named Docker volumes; the edge proxy is stateless and read-only.
- No CDN: fonts, CSS and JS are bundled and served locally.

```
survey/
├── app/            FastAPI application, templates, static assets
│   ├── app/        routers: admin, public, api, models, helpers
│   ├── templates/  Jinja2 (RTL Persian)
│   └── static/     style.css, form.js, otp.js, jalali.js, Vazirmatn
├── gateway/        egress worker for SMS + webhooks
├── edge/           nginx configuration
├── docker-compose.yml
└── smoke*.sh       end-to-end smoke scripts
```

---

## Quick start

Requirements: Docker + Docker Compose, a Linux host on the LAN.

```bash
git clone git@github.com:mfaxmodem/Formline.git
cd Formline/survey

cp .env.example .env
# fill POSTGRES_PASSWORD, SECRET_KEY, ADMIN_PASSWORD and the SMS gateway values

docker compose build
docker compose up -d
```

Open `http://<server-ip>:8090` and sign in with `ADMIN_USER` / `ADMIN_PASSWORD`. Then set the admin phone number in **حساب من** so SMS sign-in works, and switch `LOGIN_MODE=sms`.

`SECRET_KEY` signs sessions — generate a fresh value per deployment, for example:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Without IPPanel credentials the gateway can run in dry-run mode (`SMS_DRY_RUN=1`): codes are written to `docker compose logs gateway` instead of being sent.

### Environment variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | yes | Database password (also used in `DATABASE_URL`) |
| `SECRET_KEY` | yes | Session signing key |
| `ADMIN_PASSWORD` | yes | Initial admin password |
| `BASE_URL` | no | Public origin used in links and QR codes |
| `ADMIN_USER` | no | Initial admin username (default `admin`) |
| `LOGIN_MODE` | no | `sms` (default) or `both` for password login |
| `GATEWAY_TOKEN` | yes for SMS | Shared token between web and gateway |
| `IPPANEL_API_KEY` | for real SMS | IPPanel API key (gateway container only) |
| `IPPANEL_PATTERN_CODE`, `IPPANEL_SENDER`, `IPPANEL_PARAM_NAME` | for real SMS | SMS pattern settings |
| `SMS_DRY_RUN` | no | `1` logs codes instead of sending |
| `WEBHOOK_ALLOWED_HOSTS` | no | Comma-separated allowlist for webhook targets |
| `OTP_TTL_SECONDS`, `OTP_MAX_ATTEMPTS`, `OTP_COOLDOWN_SECONDS`, `OTP_PER_HOUR` | no | OTP limits |

---

## API

Token-protected JSON API under `/api/v1` (create tokens from the form's **API** page):

```bash
curl -H "Authorization: Bearer TOKEN" http://HOST:8090/api/v1/forms/<slug>

curl -X POST http://HOST:8090/api/v1/forms/<slug>/responses \
  -H "Authorization: Bearer TOKEN" -H "Content-Type: application/json" \
  -d '{"respondent_key": "10023456", "answers": {"12": "o1"}}'

curl -H "Authorization: Bearer TOKEN" http://HOST:8090/api/v1/forms/<slug>/results
```

`respondent_key` is required when the form enforces one response per person; duplicates return `409`.

---

## Security notes

- Keep `.env` on the server, mode `600`; never commit it. `.gitignore` blocks it, plus `.deploy/`, keys, logs and dev artifacts.
- Rotate `SECRET_KEY` and `ADMIN_PASSWORD` before exposing the app beyond a trusted LAN.
- The database is not published; the only public port is nginx on `8090`.
- Responses are scoped by ownership/role; share links are read-only tokens.
- Uploaded files are served through the app with extension allowlists (images and videos only for media).

---

## License

Internal project; contact the repository owner before redistribution.
