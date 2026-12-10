"""Small, environment-configured authentication layer for the single-site demo."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
from functools import lru_cache
import jwt
from collections import defaultdict, deque
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

TOKEN_LIFETIME_SECONDS = 60 * 60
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
        ("SCADA_OPERATOR_USERNAME", "SCADA_OPERATOR_PASSWORD", "operator"),
        ("SCADA_VIEWER_USERNAME", "SCADA_VIEWER_PASSWORD", "viewer"),
    ):
        username = os.getenv(username_key, "").strip()
        password = os.getenv(password_key, "")
        if username and username not in users and len(password) >= 12 and not _is_placeholder(password):
            users[username] = {"password": password, "role": role}
    return users


def authentication_is_configured() -> bool:
    if os.getenv("AUTH_MODE", "local") == "oidc":
        return all(os.getenv(key) for key in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL", "OIDC_CLIENT_ID")) and all(os.getenv(key, "").startswith("https://") for key in ("OIDC_ISSUER", "OIDC_JWKS_URL"))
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


def issue_token(username: str, role: str) -> str:
    now = int(time.time())
    return jwt.encode({"sub": username, "role": role, "iat": now, "exp": now + TOKEN_LIFETIME_SECONDS, "iss": "equipment-local", "aud": "equipment-api"}, _auth_secret(), algorithm="HS256")


def login(username: str, password: str, client_key: str) -> dict[str, Any]:
    if os.getenv("AUTH_MODE", "local") != "local":
        raise HTTPException(status_code=403, detail="Use your organisation's sign-in provider.")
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
        if os.getenv("AUTH_MODE", "local") == "oidc":
            user = oidc_user(credentials.credentials)
            if os.getenv("OIDC_ADMIN_ONLY", "false").lower() == "true" and user["role"] != "admin":
                raise HTTPException(status_code=403, detail="Administrator access is required.")
            return user
        payload = jwt.decode(credentials.credentials, _auth_secret(), algorithms=["HS256"], issuer="equipment-local", audience="equipment-api", options={"require": ["exp", "iat", "sub"]})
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


def operator_user(user: dict[str, str] = Depends(current_user)) -> dict[str, str]:
    if user["role"] not in ("operator", "admin"):
        raise HTTPException(status_code=403, detail="Operator access is required to acknowledge alarms.")
    return user


@lru_cache(maxsize=4)
def jwks_client(url):
    if not url.startswith("https://"):
        raise ValueError("Identity provider keys must use HTTPS.")
    return jwt.PyJWKClient(url, cache_keys=True, timeout=5)


def oidc_user(token):
    key = jwks_client(os.environ["OIDC_JWKS_URL"]).get_signing_key_from_jwt(token).key
    payload = jwt.decode(token, key, algorithms=["RS256"], issuer=os.environ["OIDC_ISSUER"], audience=os.environ["OIDC_AUDIENCE"], options={"require": ["exp", "iat", "sub"]})
    claims = payload.get(os.getenv("OIDC_ROLES_CLAIM", "roles"), [])
    if not isinstance(claims, list):
        claims = []
    role = "admin" if "equipment-admin" in claims else "operator" if "equipment-operator" in claims else "viewer"
    return {"username": str(payload["sub"]), "role": role}


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
