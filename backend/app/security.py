"""Small, environment-configured authentication layer for the single-site demo."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

TOKEN_LIFETIME_SECONDS = 60 * 60 * 12
PASSWORD_ITERATIONS = 310_000
bearer_scheme = HTTPBearer(auto_error=False)
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
logger = logging.getLogger("pump_monitor.auth")


def _is_placeholder(value: str) -> bool:
    return value.strip().lower().startswith(("replace-", "change-", "your-"))


def _configured_users() -> dict[str, dict[str, str]]:
    users: dict[str, dict[str, str]] = {}
    for username_key, password_key, role in (
        ("SCADA_ADMIN_USERNAME", "SCADA_ADMIN_PASSWORD", "admin"),
        ("SCADA_VIEWER_USERNAME", "SCADA_VIEWER_PASSWORD", "viewer"),
    ):
        username = os.getenv(username_key, "").strip()
        password = os.getenv(password_key, "")
        if username and username not in users and len(password) >= 12 and not _is_placeholder(password):
            users[username] = {"password": password, "role": role}
    return users


def authentication_is_configured() -> bool:
    secret = os.getenv("SCADA_AUTH_SECRET", "")
    admin_username = os.getenv("SCADA_ADMIN_USERNAME", "").strip()
    admin_password = os.getenv("SCADA_ADMIN_PASSWORD", "")
    return (
        len(secret) >= 32
        and not _is_placeholder(secret)
        and bool(admin_username)
        and len(admin_password) >= 12
        and not _is_placeholder(admin_password)
    )


def _auth_secret() -> bytes:
    secret = os.getenv("SCADA_AUTH_SECRET", "")
    if len(secret) < 32 or _is_placeholder(secret):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured. Set a unique SCADA_AUTH_SECRET of at least 32 characters.",
        )
    return secret.encode("utf-8")


def _password_digest(username: str, password: str) -> bytes:
    salt = hashlib.sha256(f"pump-monitor:{username}".encode("utf-8")).digest()
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)


def _encode(payload: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()


def _decode(value: str) -> dict[str, Any]:
    padded = value + "=" * (-len(value) % 4)
    decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    result = json.loads(decoded)
    if not isinstance(result, dict):
        raise ValueError("Invalid token payload")
    return result


def issue_token(username: str, role: str) -> str:
    now = int(time.time())
    payload = _encode({"sub": username, "role": role, "iat": now, "exp": now + TOKEN_LIFETIME_SECONDS})
    signature = hmac.new(_auth_secret(), payload.encode("ascii"), hashlib.sha256).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{payload}.{encoded_signature}"


def login(username: str, password: str, client_key: str) -> dict[str, Any]:
    now = time.monotonic()
    attempts = _login_attempts[client_key]
    while attempts and now - attempts[0] > 60:
        attempts.popleft()
    if len(attempts) >= 8:
        raise HTTPException(status_code=429, detail="Too many login attempts. Wait one minute and try again.")

    # Check deployment configuration before spending time on password hashing.
    _auth_secret()
    users = _configured_users()
    user = users.get(username)
    supplied = _password_digest(username, password)
    expected = _password_digest(username, user["password"]) if user else _password_digest(username, secrets.token_urlsafe(24))
    if not user or not hmac.compare_digest(supplied, expected):
        attempts.append(now)
        safe_username = "".join(character for character in username if character.isprintable())[:80]
        logger.warning("Sign-in rejected for username=%s client=%s", safe_username, client_key)
        raise HTTPException(status_code=401, detail="Username or password is incorrect.")

    attempts.clear()
    logger.info("Sign-in accepted for username=%s role=%s client=%s", username, user["role"], client_key)
    token = issue_token(username, user["role"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": TOKEN_LIFETIME_SECONDS,
        "username": username,
        "role": user["role"],
    }


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, str]:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="A valid sign-in is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized

    try:
        payload_part, signature_part = credentials.credentials.split(".", 1)
        expected = hmac.new(_auth_secret(), payload_part.encode("ascii"), hashlib.sha256).digest()
        provided = base64.urlsafe_b64decode((signature_part + "=" * (-len(signature_part) % 4)).encode("ascii"))
        if not hmac.compare_digest(expected, provided):
            raise unauthorized
        payload = _decode(payload_part)
        if int(payload["exp"]) <= int(time.time()):
            raise unauthorized
        username = str(payload["sub"])
        role = str(payload["role"])
        configured_user = _configured_users().get(username)
        if configured_user is None or configured_user["role"] != role:
            raise unauthorized
        return {"username": username, "role": role}
    except HTTPException:
        raise
    except Exception:
        raise unauthorized


def admin_user(user: dict[str, str] = Depends(current_user)) -> dict[str, str]:
    if user["role"] != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator access is required.")
    return user


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
