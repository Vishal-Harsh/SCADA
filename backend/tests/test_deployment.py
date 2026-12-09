import json
from pathlib import Path
import tempfile
import unittest

from app.deployment import deployment_issues, load_environment_file


def production_environment():
    return {
        "APP_ENV": "production", "AUTH_MODE": "oidc", "TELEMETRY_MODE": "simulation",
        "DATABASE_URL": "postgresql+psycopg://user:password@database:5432/equipment",
        "OIDC_ISSUER": "https://identity.example/", "OIDC_JWKS_URL": "https://identity.example/keys",
        "OIDC_AUDIENCE": "equipment-api", "OIDC_CLIENT_ID": "equipment-browser",
        "CORS_ALLOWED_ORIGINS": "https://equipment.example", "NEXT_PUBLIC_API_URL": "https://equipment.example",
        "INGESTION_API_KEY": "test-only-credential-" * 3,
    }


class DeploymentTests(unittest.TestCase):
    def test_valid_production_configuration(self):
        self.assertEqual(deployment_issues(production_environment()), [])

    def test_rejects_unsafe_or_incomplete_settings_without_exposing_values(self):
        replacements = {
            "AUTH_MODE": "local", "DATABASE_URL": "sqlite:///local.sqlite3",
            "OIDC_JWKS_URL": "http://insecure.example/keys", "OIDC_CLIENT_ID": "",
            "CORS_ALLOWED_ORIGINS": "*", "NEXT_PUBLIC_API_URL": "http://localhost:8000",
            "INGESTION_API_KEY": "replace-with-a-secret-of-at-least-32-characters",
            "API_BIND_ADDRESS": "0.0.0.0", "INGESTION_WORKER_ENABLED": "false",
        }
        for setting, value in replacements.items():
            with self.subTest(setting=setting):
                environment = production_environment()
                environment[setting] = value
                issues = deployment_issues(environment)
                self.assertIn(setting, [issue.setting for issue in issues])
                self.assertNotIn("password@database", json.dumps([issue.__dict__ for issue in issues]))

    def test_webhook_requires_https_and_a_signing_secret(self):
        environment = production_environment()
        environment.update(ALARM_WEBHOOK_URL="http://receiver.example/hook", ALARM_WEBHOOK_SECRET="replace-with-a-very-long-secret-123456")
        self.assertTrue({"ALARM_WEBHOOK_URL", "ALARM_WEBHOOK_SECRET"}.issubset({issue.setting for issue in deployment_issues(environment)}))

    def test_local_demo_requires_valid_credentials_but_no_cloud_account(self):
        environment = {"SCADA_AUTH_SECRET": "test-only-secret-" * 3, "SCADA_ADMIN_USERNAME": "admin", "SCADA_ADMIN_PASSWORD": "LocalDemo2026!"}
        self.assertEqual(deployment_issues(environment), [])

    def test_environment_file_is_parsed_as_data_without_expansion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text('SCADA_AUTH_SECRET="literal-$(never-run)-value"\nIGNORED COMMAND\n', encoding="utf8")
            environment = load_environment_file(path, {})
            self.assertEqual(environment, {"SCADA_AUTH_SECRET": "literal-$(never-run)-value"})
