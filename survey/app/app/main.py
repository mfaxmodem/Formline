import mimetypes
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

from . import admin, api, guard, public
from .database import SessionLocal, engine, init_db
from .models import User
from .security import AuthRequired, hash_password
from .templating import BASE_DIR

DATA_DIR = os.getenv("DATA_DIR", "/data")


def seed_admin() -> None:
    username = os.getenv("ADMIN_USER", "admin")
    password = os.getenv("ADMIN_PASSWORD")
    if not password:
        password = secrets.token_urlsafe(12)
        print(
            f"[seed] ADMIN_PASSWORD is not set; generated a one-time admin password: {password}",
            flush=True,
        )
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.username == username).first()
        if existing is None:
            db.add(
                User(username=username, password_hash=hash_password(password), role="admin")
            )
            db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(os.path.join(DATA_DIR, "uploads"), exist_ok=True)
    init_db()
    seed_admin()
    yield


# The interactive API docs are an internal convenience, not a public endpoint:
# they stay off unless ENABLE_API_DOCS=1 is set explicitly.
API_DOCS = (os.getenv("ENABLE_API_DOCS", "0") or "").strip() == "1"

app = FastAPI(
    title="پرسش‌نامه‌ساز سازمانی",
    lifespan=lifespan,
    docs_url="/docs" if API_DOCS else None,
    redoc_url="/redoc" if API_DOCS else None,
    openapi_url="/openapi.json" if API_DOCS else None,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SECRET_KEY", "dev-secret-change-me"),
    session_cookie="survey_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
    https_only=guard.BASE_URL.startswith("https://"),
)


# Pages that depend on the visitor's session or on a one-time code must not be
# cached: a shared browser or a CDN could otherwise replay an older copy.
NO_STORE_PREFIXES = ("/login", "/logout", "/f/", "/api/")


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    """Same-origin check for writes plus security headers on every response."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not guard.same_origin(
        request
    ):
        return JSONResponse({"detail": "درخواست از مبدأ نامعتبر رد شد"}, status_code=403)
    response = await call_next(request)
    for name, value in guard.security_headers(request.url.path).items():
        response.headers.setdefault(name, value)
    if request.url.path.startswith(NO_STORE_PREFIXES):
        response.headers.setdefault("Cache-Control", "no-store")
    if guard.BASE_URL.startswith("https://"):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response

# Some Python versions do not know WebP, and the logo/banner is served as WebP;
# without this it goes out as application/octet-stream.
mimetypes.add_type("image/webp", ".webp")

app.mount(
    "/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static"
)


# Browsers request /favicon.ico on their own; serve the brand icon there so
# the tab icon never comes back as a 404.
@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
def favicon():
    from fastapi.responses import FileResponse

    path = os.path.join(BASE_DIR, "static", "img", "favicon.svg")
    return FileResponse(
        path,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=604800"},
    )

app.include_router(admin.router)
app.include_router(public.router)
app.include_router(api.router)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """A Persian page for people on a missing URL; JSON stays for the API."""
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 404:
        from types import SimpleNamespace

        from .templating import templates

        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"form": SimpleNamespace(title="صفحه پیدا نشد", description="")},
            status_code=404,
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT 1")
    return JSONResponse({"status": "ok"})
