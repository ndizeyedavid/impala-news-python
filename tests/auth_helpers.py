"""Helpers for tests that need to complete the email OTP login flow."""

from __future__ import annotations

from typing import Any


async def login_with_otp(
    client: Any,
    email: str,
    password: str,
    otp_codes: list[dict[str, str]],
    *,
    remember_device: bool = False,
) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    if not data.get("otpRequired"):
        return data
    verify = await client.post(
        "/api/auth/login/verify",
        json={
            "challengeId": data["challengeId"],
            "code": otp_codes[-1]["code"],
            "rememberDevice": remember_device,
        },
    )
    assert verify.status_code == 200, verify.text
    return verify.json()
