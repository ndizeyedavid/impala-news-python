"""Email OTP login tests for the admin panel."""

from __future__ import annotations

import uuid

from app.core.security import hash_password
from tests.auth_helpers import login_with_otp


def test_otp_email_template_matches_brand_rules():
    from app.services.login_otp import build_otp_email_html

    html = build_otp_email_html("075989")
    assert "normal-logo-full.png" in html
    assert "border-radius" not in html
    assert "box-shadow" not in html
    assert "ADMIN" not in html
    assert "Admin" not in html
    # Each of the 6 digits gets its own centered navy cell.
    assert html.count("width:38px;height:52px;border:1px solid #0b102d") == 6
    assert 'align="center"' in html
    assert "background-color:#0b102d" in html
    for digit in "075989":
        assert f">{digit}</td>" in html


async def _make_user(db, password: str = "OtpPassword-123"):
    suffix = uuid.uuid4().hex[:8]
    email = f"otp-test-{suffix}@impala.test"
    user_id = await db.fetchval(
        "INSERT INTO users (email, password_hash, role, name, created_at, updated_at) "
        "VALUES ($1, $2, 'admin'::\"UserRole\", 'OTP Tester', "
        "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id",
        email,
        hash_password(password),
    )
    return user_id, email


async def _cleanup(db, user_id: int):
    await db.execute(
        "DELETE FROM admin_trusted_devices WHERE user_id = $1", user_id
    )
    await db.execute("DELETE FROM admin_login_otps WHERE user_id = $1", user_id)
    await db.execute("DELETE FROM users WHERE id = $1", user_id)


async def test_login_requires_otp_and_verifies_code(client, db, otp_codes):
    user_id, email = await _make_user(db)
    try:
        started = await client.post(
            "/api/auth/login", json={"email": email, "password": "OtpPassword-123"}
        )
        assert started.status_code == 200
        body = started.json()
        assert body["otpRequired"] is True
        assert body["email"] == email
        assert "token" not in body
        assert body["expiresInSeconds"] == 300
        assert body["resendAfterSeconds"] == 30
        assert len(otp_codes) == 1
        assert otp_codes[0]["to"] == email
        code = otp_codes[0]["code"]
        assert len(code) == 6 and code.isdigit()

        # Resend within the cooldown is rejected without sending another code.
        again = await client.post(
            "/api/auth/login", json={"email": email, "password": "OtpPassword-123"}
        )
        assert again.status_code == 429
        assert again.json()["otpRequired"] is True
        assert again.json()["retryAfter"] >= 1
        assert len(otp_codes) == 1

        verified = await client.post(
            "/api/auth/login/verify",
            json={"challengeId": body["challengeId"], "code": code},
        )
        assert verified.status_code == 200
        assert verified.json()["user"]["email"] == email
        assert verified.json()["token"]

        # A code is single use.
        reused = await client.post(
            "/api/auth/login/verify",
            json={"challengeId": body["challengeId"], "code": code},
        )
        assert reused.status_code == 400
        assert "already used" in reused.json()["message"]
    finally:
        await _cleanup(db, user_id)


async def test_wrong_code_attempts_lock_the_challenge(client, db, otp_codes):
    user_id, email = await _make_user(db)
    try:
        started = await client.post(
            "/api/auth/login", json={"email": email, "password": "OtpPassword-123"}
        )
        challenge_id = started.json()["challengeId"]
        real_code = otp_codes[-1]["code"]
        wrong_code = "000000" if real_code != "000000" else "111111"

        for attempt in range(1, 5):
            response = await client.post(
                "/api/auth/login/verify",
                json={"challengeId": challenge_id, "code": wrong_code},
            )
            assert response.status_code == 400
            assert f"{5 - attempt} attempt" in response.json()["message"]

        locked = await client.post(
            "/api/auth/login/verify",
            json={"challengeId": challenge_id, "code": wrong_code},
        )
        assert locked.status_code == 429
        assert "Too many incorrect attempts" in locked.json()["message"]

        # Even the real code cannot revive a locked challenge.
        after_lock = await client.post(
            "/api/auth/login/verify",
            json={"challengeId": challenge_id, "code": real_code},
        )
        assert after_lock.status_code == 400
    finally:
        await _cleanup(db, user_id)


async def test_remember_device_skips_otp_and_password_change_revokes_it(client, db, otp_codes):
    user_id, email = await _make_user(db)
    try:
        login = await login_with_otp(
            client, email, "OtpPassword-123", otp_codes, remember_device=True
        )
        device_token = login["deviceToken"]
        assert len(device_token) == 64
        assert login["deviceDays"] == 30
        sent_before = len(otp_codes)

        trusted = await client.post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "OtpPassword-123",
                "deviceToken": device_token,
            },
        )
        assert trusted.status_code == 200
        assert trusted.json()["token"]
        assert len(otp_codes) == sent_before

        bad_device = await client.post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "OtpPassword-123",
                "deviceToken": "not-a-real-device-token",
            },
        )
        assert bad_device.status_code == 200
        assert bad_device.json()["otpRequired"] is True

        # Finish the fresh OTP, then change password and confirm trust revocation.
        verified = await client.post(
            "/api/auth/login/verify",
            json={
                "challengeId": bad_device.json()["challengeId"],
                "code": otp_codes[-1]["code"],
            },
        )
        token = verified.json()["token"]
        changed = await client.put(
            "/api/auth/password",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "currentPassword": "OtpPassword-123",
                "newPassword": "NewOtpPassword-456",
            },
        )
        assert changed.status_code == 200

        revoked = await client.post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "NewOtpPassword-456",
                "deviceToken": device_token,
            },
        )
        assert revoked.status_code == 200
        assert revoked.json()["otpRequired"] is True
    finally:
        await _cleanup(db, user_id)
