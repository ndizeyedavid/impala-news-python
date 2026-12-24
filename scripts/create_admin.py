"""Create or update an admin user (parity with backend/create-admin.js)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.database import SessionLocal, engine  # noqa: E402
from app.core.jsutil import utcnow  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models.content import User  # noqa: E402
from app.models.enums import UserRole  # noqa: E402


async def upsert_admin(email: str, password: str, name: str | None) -> str:
    password_hash = hash_password(password)
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            now = utcnow()
            user = User(
                email=email,
                password_hash=password_hash,
                role=UserRole.admin,
                name=name,
                created_at=now,
                updated_at=now,
            )
            session.add(user)
            action = "created"
        else:
            user.password_hash = password_hash
            user.role = UserRole.admin
            if name is not None:
                user.name = name
            user.updated_at = utcnow()
            action = "updated"
        await session.commit()
    await engine.dispose()
    return action


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or update an Impala News admin user")
    parser.add_argument("email")
    parser.add_argument("password", nargs="?")
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    password = args.password or getpass.getpass("Password: ")
    if len(password) < 8:
        raise SystemExit("Password must be at least 8 characters")
    action = asyncio.run(upsert_admin(args.email, password, args.name))
    print(f"Admin {action}: {args.email}")


if __name__ == "__main__":
    main()
