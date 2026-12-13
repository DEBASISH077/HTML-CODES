import contextvars
import json
import logging
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Stores the active HTTP request ID so every log line includes it
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class Settings(BaseSettings):
    app_name: str = "Marketing Operations Backend"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./marketing_ops.db"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()


def utcnow() -> datetime:
    """Return current UTC time (naive) for consistent SQLite storage and sorting."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AppError(Exception):
    """Simple business error that FastAPI turns into a clean JSON error."""

    def __init__(self, code: str, message: str, status_code: int) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
        }
        return json.dumps(log_data)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.log_level.upper())


class Base(DeclarativeBase):
    pass


def _configure_sqlite(conn: Any, _record: Any) -> None:
    """Enable WAL mode (faster concurrent reads/writes) and foreign keys."""
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL;")
    cur.execute("PRAGMA synchronous=NORMAL;")
    cur.execute("PRAGMA foreign_keys=ON;")
    cur.execute("PRAGMA busy_timeout=5000;")
    cur.close()


def make_engine(db_url: str) -> Engine:
    eng = create_engine(db_url, connect_args={"check_same_thread": False})
    event.listen(eng, "connect", _configure_sqlite)
    return eng


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    """Give each request one DB session: commit on success, rollback on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()