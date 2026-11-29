from collections.abc import Iterator
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from .config import get_settings


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    # The initial MySQL schema stores whole seconds. Match its precision before comparisons and writes.
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


@lru_cache
def get_engine():
    return create_engine(
        get_settings().url(), pool_pre_ping=True, pool_recycle=1800,
        hide_parameters=True, connect_args={"connect_timeout": 3, "read_timeout": 10, "write_timeout": 10},
    )


def get_db() -> Iterator[Session]:
    with Session(get_engine(), expire_on_commit=False) as db:
        yield db
