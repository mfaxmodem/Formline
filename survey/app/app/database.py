import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+psycopg://survey:survey@db:5432/survey"
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _migrate() -> None:
    """Additive migrations for databases created by earlier versions."""
    if engine.dialect.name != "postgresql":
        return
    statements = (
        "ALTER TABLE responses ADD COLUMN IF NOT EXISTS respondent_key VARCHAR(90)",
        "ALTER TABLE responses ADD COLUMN IF NOT EXISTS device_key VARCHAR(90)",
        "CREATE INDEX IF NOT EXISTS ix_responses_respondent_key "
        "ON responses (form_id, respondent_key)",
        "CREATE INDEX IF NOT EXISTS ix_responses_device_key "
        "ON responses (form_id, device_key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_responses_form_respondent "
        "ON responses (form_id, respondent_key)",
    )
    with engine.begin() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)


def init_db() -> None:
    from . import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(bind=engine)
    _migrate()
