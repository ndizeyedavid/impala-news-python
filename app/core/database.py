"""Async SQLAlchemy engine/session setup with Neon/asyncpg URL handling."""

from __future__ import annotations

import ssl
from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings


def normalize_database_url(raw_url: str) -> tuple[str, dict]:
    """Convert a Prisma/Postgres URL into a SQLAlchemy asyncpg URL + connect args."""
    raw = raw_url.strip().strip('"').strip("'")
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]

    parts = urlsplit(raw)
    scheme = parts.scheme
    if scheme in ("postgresql", "postgres"):
        scheme = "postgresql+asyncpg"
    elif scheme == "postgresql+asyncpg":
        pass
    else:
        raise ValueError(f"Unsupported database URL scheme: {scheme!r}")

    sslmode: str | None = None
    kept_params: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered == "channel_binding":
            continue
        if lowered == "sslmode":
            sslmode = value.strip().lower()
            continue
        kept_params.append((key, value))

    url = urlunsplit((scheme, parts.netloc, parts.path, urlencode(kept_params), parts.fragment))
    connect_args: dict = {"prepared_statement_cache_size": 0}
    if sslmode in ("require", "prefer", "allow", "verify-ca", "verify-full"):
        connect_args["ssl"] = ssl.create_default_context()
    elif sslmode == "disable":
        pass
    elif sslmode is not None:
        raise ValueError(f"Unsupported sslmode: {sslmode!r}")
    return url, connect_args


_db_url, _connect_args = normalize_database_url(settings.database_url)

engine = create_async_engine(
    _db_url,
    connect_args=_connect_args,
    pool_size=5,
    max_overflow=5,
    pool_recycle=300,
    pool_pre_ping=True,
    echo=False,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession]:
    """Yield a request-scoped session; commit on success, rollback on error."""
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        else:
            await session.commit()


__all__ = ["SessionLocal", "engine", "get_db", "normalize_database_url"]
