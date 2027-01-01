"""Tests for the logged-in user's password update endpoint."""

from __future__ import annotations

import uuid

from app.core.security import hash_password
from tests.auth_helpers import login_with_otp


async def test_update_password_flow(client, db, otp_codes):
    suffix = uuid.uuid4().hex[:8]
    email = f"pwd-test-{suffix}@impala.test"
    old_password = "OldPassword-123"
    new_password = "NewPassword-456"
    user_id = await db.fetchval(
        "INSERT INTO users (email, password_hash, role, name, created_at, updated_at) "
        "VALUES ($1, $2, 'admin'::\"UserRole\", 'Password Tester', "
        "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id",
        email,
        hash_password(old_password),
    )
    try:
        login = await login_with_otp(client, email, old_password, otp_codes)
        headers = {"Authorization": f"Bearer {login['token']}"}

        no_auth = await client.put(
            "/api/auth/password",
            json={"currentPassword": old_password, "newPassword": new_password},
        )
        assert no_auth.status_code == 401
        assert no_auth.json() == {"message": "Missing token"}

        missing = await client.put("/api/auth/password", headers=headers, json={})
        assert missing.status_code == 400
        assert missing.json() == {"message": "Current password and new password are required"}

        short = await client.put(
            "/api/auth/password",
            headers=headers,
            json={"currentPassword": old_password, "newPassword": "short"},
        )
        assert short.status_code == 400
        assert short.json() == {"message": "New password must be at least 8 characters"}

        wrong = await client.put(
            "/api/auth/password",
            headers=headers,
            json={"currentPassword": "NotMyPassword", "newPassword": new_password},
        )
        assert wrong.status_code == 400
        assert wrong.json() == {"message": "Current password is incorrect"}

        changed = await client.put(
            "/api/auth/password",
            headers=headers,
            json={"currentPassword": old_password, "newPassword": new_password},
        )
        assert changed.status_code == 200
        assert changed.json() == {"success": True, "message": "Password updated successfully"}

        # Old password no longer works; new password starts a fresh OTP login.
        old_login = await client.post("/api/auth/login", json={"email": email, "password": old_password})
        assert old_login.status_code == 401
        assert old_login.json() == {"message": "Invalid credentials"}
        new_login = await client.post("/api/auth/login", json={"email": email, "password": new_password})
        assert new_login.status_code == 200
        assert new_login.json()["otpRequired"] is True
        verified = await client.post(
            "/api/auth/login/verify",
            json={
                "challengeId": new_login.json()["challengeId"],
                "code": otp_codes[-1]["code"],
            },
        )
        assert verified.status_code == 200
        assert "token" in verified.json()
    finally:
        await db.execute("DELETE FROM users WHERE id = $1", user_id)
