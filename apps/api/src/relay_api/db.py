from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


def make_engine(url: str) -> Engine:
    # hide_parameters: SQL errors in logs never include the values (hashes, emails, text).
    return create_engine(url, pool_pre_ping=True, future=True, hide_parameters=True)


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def transaction(factory: sessionmaker[Session]) -> Iterator[Session]:
    """`with transaction(f) as db:` commits on success, rolls back on error."""
    db = factory()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Generator form for FastAPI dependencies (`yield from`). Don't `return` out of a
    `for db in session_scope(...)` loop: the commit would be skipped. Use transaction()."""
    db = factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
