"""Shared pytest fixtures. Uses the local `impala_pytest` PostgreSQL copy."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Must be set before importing app modules (Settings is instantiated on import).
os.environ["DATABASE_URL"] = "postgresql://postgres@127.0.0.1:5433/impala_pytest"
os.environ["BROADCAST_OVERRIDE_EMAILS"] = (
    "davidndizeye101@gmail.com,ndizeyedavid101@gmail.com,davidanotherone6@gmail.com"
)
os.environ["PUBLIC_API_BASE"] = "http://127.0.0.1:8000"
os.environ["PUBLIC_SITE_BASE"] = "http://localhost:8080"
os.environ["NODE_ENV"] = "development"
os.environ["PUBLIC_CACHE_REFRESH_ENABLED"] = "false"

import asyncio  # noqa: E402

import asyncpg  # noqa: E402
import bcrypt  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from app.core.database import engine  # noqa: E402
from app.core.public_cache import public_cache  # noqa: E402
from app.core.rate_limit import (  # noqa: E402
    ai_ask_rate_limiter,
    ai_chat_rate_limiter,
    ai_summary_feedback_rate_limiter,
    ai_summary_rate_limiter,
    contact_rate_limiter,
    feedback_rate_limiter,
)
from app.main import app  # noqa: E402

TEST_DATABASE_DSN = "postgresql://postgres@127.0.0.1:5433/impala_pytest"
TEST_ADMIN_EMAIL = "pytest-admin@impala.test"
TEST_ADMIN_PASSWORD = "PytestAdmin-Local-Only-1"


def _ensure_test_admin() -> None:
    """Seed a disposable admin into the pytest database only."""

    async def _seed() -> None:
        password_hash = bcrypt.hashpw(TEST_ADMIN_PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
        conn = await asyncpg.connect(TEST_DATABASE_DSN)
        try:
            await conn.execute(
                """
                INSERT INTO users (email, password_hash, role, name, created_at, updated_at)
                VALUES ($1, $2, 'admin'::"UserRole", 'Pytest Admin',
                        (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'))
                ON CONFLICT (email) DO UPDATE
                SET password_hash = EXCLUDED.password_hash, role = 'admin'::"UserRole"
                """,
                TEST_ADMIN_EMAIL,
                password_hash,
            )
        finally:
            await conn.close()

    asyncio.run(_seed())


@pytest.fixture(scope="session", autouse=True)
def _seed_admin_fixture():
    _ensure_test_admin()
    yield


@pytest_asyncio.fixture
async def client():
    contact_rate_limiter.reset()
    feedback_rate_limiter.reset()
    ai_summary_rate_limiter.reset()
    ai_summary_feedback_rate_limiter.reset()
    ai_ask_rate_limiter.reset()
    ai_chat_rate_limiter.reset()
    public_cache.clear()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    # pytest-asyncio uses a fresh event loop per test; close pooled asyncpg
    # connections in the loop that created them.
    await engine.dispose()


@pytest_asyncio.fixture
def otp_codes(monkeypatch):
    """Capture OTP codes instead of calling the email provider in tests."""
    codes: list[dict[str, str]] = []

    async def fake_send(to: str, code: str):
        codes.append({"to": to, "code": code})
        return {"sent": True, "provider": "test"}

    monkeypatch.setattr("app.api.routers.auth.send_login_otp_email", fake_send)
    return codes


@pytest_asyncio.fixture
async def admin_token(client, otp_codes) -> str:
    from tests.auth_helpers import login_with_otp

    data = await login_with_otp(
        client, TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD, otp_codes
    )
    return data["token"]


@pytest_asyncio.fixture
async def admin_headers(admin_token) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_token}"}


@pytest_asyncio.fixture
async def db():
    conn = await asyncpg.connect(TEST_DATABASE_DSN)
    try:
        yield conn
    finally:
        await conn.close()


def forge_token(user_id: int, email: str = "author@test.local", role: str = "author") -> str:
    import time

    import jwt

    from app.core.config import settings

    now = int(time.time())
    return jwt.encode(
        {"id": user_id, "email": email, "role": role, "iat": now, "exp": now + 3600},
        settings.jwt_secret,
        algorithm="HS256",
    )
