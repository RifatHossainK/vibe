import os

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import DATA_DIR

DATA_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)

# Database selection (2026-11-18): PostgreSQL on Render, SQLite locally.
# When DATABASE_URL is set (Render injects it from the free PostgreSQL
# database in render.yaml), the backend uses PostgreSQL. When it is not
# set (local dev), behaviour is exactly as before: a SQLite file at
# DATA_DIR/vibe.db. No secret is stored here — the URL comes from the
# environment only, never from a committed file.
#
# Render injects DATABASE_URL starting with "postgres://", which
# SQLAlchemy 2.x no longer accepts (the "postgres://" scheme was removed
# in 2.0). Normalize it to "postgresql+psycopg2://": SQLAlchemy 2.x's
# bare "postgresql://" dialect defaults to the psycopg (v3) driver,
# which is NOT installed — the installed driver is psycopg2-binary
# (see requirements.txt), so the dialect must name psycopg2 explicitly.
# A plain "postgresql://" URL is normalized the same way.
_DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if _DATABASE_URL.startswith("postgres://"):
    _DATABASE_URL = "postgresql+psycopg2://" + _DATABASE_URL[len("postgres://"):]
elif _DATABASE_URL.startswith("postgresql://"):
    _DATABASE_URL = "postgresql+psycopg2://" + _DATABASE_URL[len("postgresql://"):]
if _DATABASE_URL:
    SQLALCHEMY_DATABASE_URL = _DATABASE_URL
    # PostgreSQL: no check_same_thread (that is SQLite-only). pool_pre_ping
    # drops stale pooled connections (Render free services spin down when
    # idle, which otherwise leaves dead connections in the pool).
    engine = create_engine(SQLALCHEMY_DATABASE_URL, pool_pre_ping=True)
else:
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{DATA_DIR / 'vibe.db'}"
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema():
    """Lightweight migration for pre-existing databases.

    create_all() only creates missing tables, so a database made before
    a column existed needs ALTER TABLE. This is idempotent: it checks
    SQLAlchemy inspect().get_columns() first and only adds what is
    missing. It also backfills a username for every existing user that
    has none (from the email local-part, uniquified), so no data is
    wiped.

    Dialect note: the ALTER TABLE statements use types that work on
    both SQLite and PostgreSQL (VARCHAR / INTEGER / TEXT, plus
    CREATE UNIQUE INDEX IF NOT EXISTS) — except the expires_at column,
    which needs TIMESTAMP on PostgreSQL (there is no DATETIME type)
    and DATETIME on SQLite, so its type is picked from the engine
    dialect below.
    """
    from sqlalchemy import inspect, text

    is_postgres = engine.dialect.name == "postgresql"
    # PostgreSQL has no DATETIME type; SQLite has no TIMESTAMP keyword
    # in this position (DATETIME is its native spelling).
    expires_at_type = "TIMESTAMP" if is_postgres else "DATETIME"

    cols = {c["name"] for c in inspect(engine).get_columns("users")}
    with engine.begin() as conn:
        if "username" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN username VARCHAR(20)"))
        if "avatar_path" not in cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN avatar_path VARCHAR(1024)"))
        conn.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users(username)")
        )

    # Disappearing messages: per-conversation timer + per-message expiry.
    conv_cols = {c["name"] for c in inspect(engine).get_columns("conversations")}
    with engine.begin() as conn:
        if "disappearing_seconds" not in conv_cols:
            conn.execute(
                text("ALTER TABLE conversations ADD COLUMN disappearing_seconds INTEGER NOT NULL DEFAULT 0")
            )
        if "is_group" not in conv_cols:
            conn.execute(
                text("ALTER TABLE conversations ADD COLUMN is_group INTEGER NOT NULL DEFAULT 0")
            )
        if "name" not in conv_cols:
            conn.execute(text("ALTER TABLE conversations ADD COLUMN name VARCHAR(100)"))
    msg_cols = {c["name"] for c in inspect(engine).get_columns("messages")}
    with engine.begin() as conn:
        if "expires_at" not in msg_cols:
            conn.execute(
                text(f"ALTER TABLE messages ADD COLUMN expires_at {expires_at_type}")
            )
        if "disappear_seconds" not in msg_cols:
            conn.execute(text("ALTER TABLE messages ADD COLUMN disappear_seconds INTEGER"))
        if "deleted_for" not in msg_cols:
            conn.execute(
                text("ALTER TABLE messages ADD COLUMN deleted_for TEXT NOT NULL DEFAULT '[]'")
            )
        if "deleted_for_everyone" not in msg_cols:
            conn.execute(
                text("ALTER TABLE messages ADD COLUMN deleted_for_everyone INTEGER NOT NULL DEFAULT 0")
            )
        if "deleted_by" not in msg_cols:
            conn.execute(text("ALTER TABLE messages ADD COLUMN deleted_by INTEGER"))

    # Backfill usernames for rows that have none.
    # Local import: helpers imports models, which imports this module.
    from . import helpers, models

    db = SessionLocal()
    try:
        missing = (
            db.query(models.User).filter(models.User.username.is_(None)).all()
        )
        if not missing:
            return
        for user in missing:
            local_part = (user.email or "").split("@")[0]
            user.username = helpers.generate_unique_username(db, local_part)
        db.commit()
    finally:
        db.close()
