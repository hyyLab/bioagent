"""SQLAlchemy database setup (SQLite by default, MySQL-ready via DATABASE_URL)."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        url = settings.sqlalchemy_database_url
        _engine = create_engine(
            url,
            connect_args={"check_same_thread": False}
            if url.startswith("sqlite")
            else {},
            pool_pre_ping=True,
        )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_session_local():
    get_engine()
    return _SessionLocal


def init_db() -> None:
    """Create all tables. Called at app startup."""
    from app import models  # noqa: F401  (register models)

    get_engine()
    Base.metadata.create_all(_engine)


def reset_engine() -> None:
    """Drop cached engine/session factory (used by tests with isolated storage)."""
    global _engine, _SessionLocal
    _engine = None
    _SessionLocal = None


def session_scope() -> Session:
    """Context-managed session factory."""
    return get_session_local()()


# FastAPI dependency
def db_session():
    s = get_session_local()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
