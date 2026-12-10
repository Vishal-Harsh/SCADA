import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app import security
from app.main import app
from test_telemetry import Clock
from app.telemetry import timestamp


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {
            "DATABASE_URL": f"sqlite:///{Path(self.temp.name).as_posix()}/api.sqlite3",
            "SCADA_DB_FILE": str(Path(self.temp.name) / "no-legacy.db"),
            "AUTH_MODE": "local", "APP_ENV": "development", "SCADA_AUTH_SECRET": "test-only-secret-" * 3,
            "SCADA_ADMIN_USERNAME": "admin", "SCADA_ADMIN_PASSWORD": "Admin-Password-2026!",
            "SCADA_OPERATOR_USERNAME": "operator", "SCADA_OPERATOR_PASSWORD": "Operator-Password-2026!",
            "SCADA_VIEWER_USERNAME": "viewer", "SCADA_VIEWER_PASSWORD": "Viewer-Password-2026!",
            "INGESTION_API_KEY": "test-ingestion-credential-" * 2, "INGESTION_WORKER_ENABLED": "false", "TELEMETRY_MODE": "simulation",
        })
        self.environment.start()
        self.client = TestClient(app).__enter__()
        self.clock = Clock()
        app.state.telemetry.clock = self.clock

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.environment.stop()
        self.temp.cleanup()

    def headers(self, role):
        return {"Authorization": "Bearer " + security.issue_token(role, role)}

    def test_reading_ingestion_and_role_boundaries(self):
        self.assertEqual(self.client.get("/api/fleet").status_code, 401)
        self.assertEqual(self.client.get("/api/fleet", headers=self.headers("viewer")).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/backup", headers=self.headers("viewer")).status_code, 403)
        self.assertEqual(self.client.post("/api/alarms/unknown/acknowledge", headers=self.headers("viewer")).status_code, 403)
        self.assertEqual(self.client.post("/api/machines/MC_03/simulation", json={"paused": True, "scenario": "normal"}, headers=self.headers("operator")).status_code, 403)
        sample = {"machine_id": "MC_03", "sample_id": "api-1", "source": "simulator", "measured_at": timestamp(self.clock()), "metrics": {"Temperature": {"value": 90, "unit": "°C"}}}
        self.assertEqual(self.client.post("/api/ingest", json=sample).status_code, 401)
        ingestion = {"X-Ingestion-Key": os.environ["INGESTION_API_KEY"]}
        self.assertEqual(self.client.post("/api/ingest", json=sample, headers=ingestion).status_code, 200)
        self.clock.advance(5)
        sample.update(sample_id="api-2", measured_at=timestamp(self.clock()))
        self.client.post("/api/ingest", json=sample, headers=ingestion)
        fleet = self.client.get("/api/fleet", headers=self.headers("viewer")).json()
        alarm = next(alarm for alarm in fleet["alarms"] if alarm["metric"] == "Temperature")
        self.assertEqual(self.client.post(f"/api/alarms/{alarm['id']}/acknowledge", headers=self.headers("operator")).status_code, 200)
        self.assertEqual(self.client.post(f"/api/alarms/{alarm['id']}/acknowledge", headers=self.headers("operator")).status_code, 409)

    def test_live_mode_disables_simulator_commands(self):
        with patch.dict(os.environ, {"TELEMETRY_MODE": "live"}):
            self.assertEqual(self.client.post("/api/machines/MC_03/simulation", json={"paused": False, "scenario": "high_temperature"}, headers=self.headers("admin")).status_code, 403)

    def test_admin_only_sign_in_blocks_non_admin_dashboard_reads_and_preserves_ingestion(self):
        credentials = {"Authorization": "Bearer test-oidc-token"}
        with patch.dict(os.environ, {"AUTH_MODE": "oidc", "OIDC_ADMIN_ONLY": "true"}):
            for role, expected in (("viewer", 403), ("operator", 403), ("admin", 200)):
                with self.subTest(role=role), patch.object(security, "oidc_user", return_value={"username": role, "role": role}):
                    for path in ("/api/auth/me", "/api/fleet", "/api/machines/MC_01/history?metric=Temperature"):
                        self.assertEqual(self.client.get(path, headers=credentials).status_code, expected)
            sample = {"machine_id": "MC_01", "sample_id": "admin-only-ingest", "source": "simulator",
                      "measured_at": timestamp(self.clock()), "metrics": {"Temperature": {"value": 59, "unit": "°C"}}}
            headers = {"X-Ingestion-Key": os.environ["INGESTION_API_KEY"]}
            self.assertEqual(self.client.post("/api/ingest", json=sample, headers=headers).status_code, 200)

    def test_add_motor_through_configuration(self):
        body = {"id": "MT_02", "name": "Motor 2", "profile": "motor", "equipment_name": "Auxiliary drive motor", "location": "Pump room"}
        self.assertEqual(self.client.post("/api/machines", json=body, headers=self.headers("admin")).status_code, 200)
        fleet = self.client.get("/api/fleet", headers=self.headers("viewer")).json()
        self.assertEqual(len(fleet["machines"]), 7)
        self.assertEqual(fleet["machines"][-1]["equipment_name"], body["equipment_name"])

    def test_model_validation_and_rejected_units(self):
        body = {"machine_id": "MC_01", "sample_id": "bad-unit", "source": "simulator", "measured_at": timestamp(self.clock()), "metrics": {"Temperature": {"value": 40, "unit": "PSI"}}}
        response = self.client.post("/api/ingest", json=body, headers={"X-Ingestion-Key": os.environ["INGESTION_API_KEY"]})
        self.assertEqual(response.status_code, 422)
        self.assertIn("cannot be converted", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
