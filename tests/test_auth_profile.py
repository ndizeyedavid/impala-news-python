"""Profile name update tests."""

from __future__ import annotations

import uuid

from app.core.security import hash_password
from tests.auth_helpers import login_with_otp


async def test_profile_name_update_flow(client, db, otp_codes):
    suffix = uuid.uuid4().hex[:8]
    email = f"profile-test-{suffix}@impala.test"
    user_id = await db.fetchval(
        "INSERT INTO users (email, password_hash, role, name, created_at, updated_at) "
        "VALUES ($1, $2, 'admin'::\"UserRole\", 'Old Name', "
        "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id",
        email,
        hash_password("ProfilePassword-123"),
    )
    try:
        login = await login_with_otp(client, email, "ProfilePassword-123", otp_codes)
        headers = {"Authorization": f"Bearer {login['token']}"}

        updated = await client.put(
            "/api/auth/profile", headers=headers, json={"name": "  New   Name  "}
        )
        assert updated.status_code == 200
        assert updated.json()["success"] is True
        assert updated.json()["user"]["name"] == "New Name"
        assert updated.json()["user"]["email"] == email
        assert "createdAt" in updated.json()["user"]

        me = await client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["user"]["name"] == "New Name"

        short = await client.put("/api/auth/profile", headers=headers, json={"name": " A "})
        assert short.status_code == 400
        assert short.json() == {"message": "Name must be between 2 and 80 characters"}

        missing = await client.put("/api/auth/profile", headers=headers, json={})
        assert missing.status_code == 400

        too_long = await client.put(
            "/api/auth/profile", headers=headers, json={"name": "x" * 81}
        )
        assert too_long.status_code == 400

        no_auth = await client.put("/api/auth/profile", json={"name": "New Name"})
        assert no_auth.status_code == 401
    finally:
        await db.execute("DELETE FROM admin_trusted_devices WHERE user_id = $1", user_id)
        await db.execute("DELETE FROM admin_login_otps WHERE user_id = $1", user_id)
        await db.execute("DELETE FROM users WHERE id = $1", user_id)
