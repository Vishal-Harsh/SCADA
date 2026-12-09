from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import os
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
import jwt
from app import security


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.environment = patch.dict(os.environ, {"AUTH_MODE": "oidc", "OIDC_ISSUER": "https://identity.example/", "OIDC_AUDIENCE": "equipment", "OIDC_JWKS_URL": "https://identity.example/keys"})
        self.environment.start()

    def tearDown(self):
        self.environment.stop()

    def token(self, **changes):
        now = datetime.now(timezone.utc)
        payload = {"iss": "https://identity.example/", "aud": "equipment", "sub": "operator-123", "iat": now, "exp": now + timedelta(minutes=5), "roles": ["equipment-operator"]}
        payload.update(changes)
        return jwt.encode(payload, self.key, algorithm="RS256")

    def test_verified_provider_roles_and_unknown_roles(self):
        with patch.object(security, "jwks_client") as client:
            client.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())
            self.assertEqual(security.oidc_user(self.token())["role"], "operator")
            self.assertEqual(security.oidc_user(self.token(roles=["unrecognised-admin"]))["role"], "viewer")

    def test_invalid_issuer_audience_expiry_and_signature_are_rejected(self):
        with patch.object(security, "jwks_client") as client:
            client.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())
            invalid = [self.token(iss="https://other.example/"), self.token(aud="other-service"), self.token(exp=datetime.now(timezone.utc) - timedelta(seconds=10))]
            invalid.append(jwt.encode({"sub": "attacker", "role": "admin"}, "untrusted-key-for-test-only-32-characters", algorithm="HS256"))
            for token in invalid:
                with self.assertRaises(HTTPException) as rejected:
                    security.current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
                self.assertEqual(rejected.exception.status_code, 401)

    def test_local_login_is_disabled_in_oidc_mode(self):
        with self.assertRaises(HTTPException) as rejected:
            security.login("admin", "unused", "test")
        self.assertEqual(rejected.exception.status_code, 403)
