import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

from . import admin, api, public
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


app = FastAPI(title="پرسش‌نامه‌ساز سازمانی", lifespan=lifespan)

app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SECRET_KEY", "dev-secret-change-me"),
    session_cookie="survey_session",
    max_age=60 * 60 * 24 * 7,
    same_site="lax",
)

app.mount(
    "/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static"
)

app.include_router(admin.router)
app.include_router(public.router)
app.include_router(api.router)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse("/login", status_code=303)


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT 1")
    return JSONResponse({"status": "ok"})
