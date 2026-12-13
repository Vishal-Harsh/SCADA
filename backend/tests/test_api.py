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
from app.maintenance import restore_drill
from app.monitoring import monitoring_audit_key
from app.worker import IngestionWorker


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
        self.assertTrue(self.client.get("/api/fleet", headers=self.headers("admin")).json()["simulation_enabled"])
        with patch.dict(os.environ, {"TELEMETRY_MODE": "live"}):
            self.assertFalse(self.client.get("/api/fleet", headers=self.headers("admin")).json()["simulation_enabled"])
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

    def custom_machine(self, machine_id="WORKSHOP_01", source="simulator"):
        return {
            "id": machine_id, "name": "Workshop fan", "profile": "custom",
            "equipment_name": "Workshop fan", "location": "Workshop",
            "data_source": source,
            "monitoring": {
                "sample_interval_seconds": 5, "stale_after_seconds": 20,
                "measurements": [{"key": "speed", "label": "Shaft speed", "unit": "RPM",
                                  "sensor_tag": "FAN_SPEED",
                                  "alarm": {"direction": "above", "warning": 1000, "critical": 1200,
                                            "trigger_seconds": 0, "recovery_seconds": 0, "clear_margin": 10}}],
            },
        }

    def test_custom_machine_can_demonstrate_alarm_and_recovery_through_worker(self):
        machine = self.custom_machine()
        admin = self.headers("admin")
        self.assertEqual(self.client.post("/api/machines", json=machine, headers=self.headers("viewer")).status_code, 403)
        result = self.client.post("/api/machines", json=machine, headers=admin)
        self.assertEqual(result.status_code, 200, result.text)
        path = "/api/machines/WORKSHOP_01/simulation"
        worker = IngestionWorker(app.state.telemetry)
        worker.tick()
        self.assertEqual(self.client.post(path, json={"paused": False, "scenario": "threshold-0"}, headers=admin).status_code, 200)
        self.clock.advance(5)
        worker.tick()
        fleet = self.client.get("/api/fleet", headers=admin).json()
        active = next(alarm for alarm in fleet["alarms"] if alarm["machine_id"] == machine["id"])
        self.assertEqual((active["metric"], active["severity"], active["status"]), ("speed", "CRITICAL", "ACTIVE"))
        self.assertIn("1200", active["message"])
        self.assertEqual(self.client.post(path, json={"paused": False, "scenario": "normal"}, headers=admin).status_code, 200)
        self.clock.advance(5)
        worker.tick()
        fleet = self.client.get("/api/fleet", headers=admin).json()
        recovered = next(alarm for alarm in fleet["alarms"] if alarm["id"] == active["id"])
        self.assertEqual(recovered["status"], "CLEARED")
        detail = next(asset for asset in fleet["machines"] if asset["id"] == machine["id"])
        self.assertEqual(detail["metric_definitions"]["speed"]["unit"], "RPM")
        points = self.client.get("/api/machines/WORKSHOP_01/history?metric=speed", headers=admin).json()
        self.assertEqual(len(points), 3)

    def test_custom_rules_are_per_machine_versioned_and_included_in_backups(self):
        admin = self.headers("admin")
        machine = self.custom_machine(source="workshop-gateway")
        second = self.custom_machine("WORKSHOP_02", "second-gateway")
        second["monitoring"]["measurements"][0].update(unit="Hz", label="Rotation frequency")
        for asset in (machine, second):
            result = self.client.post("/api/machines", json=asset, headers=admin)
            self.assertEqual(result.status_code, 200, result.text)
        path = "/api/machines/WORKSHOP_01/monitoring"
        revision = copy.deepcopy(machine["monitoring"])
        revision["measurements"][0]["alarm"].update(direction="below", warning=800, critical=600)
        update = {"revision": 1, "monitoring": revision}
        self.assertEqual(self.client.post(path, json=update, headers=admin).status_code, 200)
        self.assertEqual(self.client.post(path, json=update, headers=admin).status_code, 409)
        bad_unit = copy.deepcopy(revision)
        bad_unit["measurements"][0]["unit"] = "Hz"
        self.assertEqual(self.client.post(path, json={"revision": 2, "monitoring": bad_unit}, headers=admin).status_code, 409)
        audit = self.client.get(path + "/history", headers=admin).json()
        self.assertEqual([(row["revision"], row["actor"]) for row in audit], [(2, "admin"), (1, "admin")])
        self.assertEqual(audit[0]["before"]["measurements"][0]["alarm"]["critical"], 1200)
        viewer = self.headers("viewer")
        self.assertEqual(self.client.get(path + "/history", headers=viewer).status_code, 403)
        self.assertEqual(self.client.get(
            f"/api/alarms/{monitoring_audit_key(machine['id'])}/history", headers=viewer
        ).json(), [])
        ingest = {"X-Ingestion-Key": os.environ["INGESTION_API_KEY"]}
        body = self.custom_machine(source="workshop-gateway")
        sample = {"machine_id": body["id"], "source": body["data_source"], "sample_id": "reading-1",
                  "measured_at": timestamp(self.clock()), "metrics": {"speed": {"value": 590, "unit": "Hz"}}}
        self.assertEqual(self.client.post("/api/ingest", json=sample, headers=ingest).status_code, 422)
        sample["metrics"]["speed"]["unit"] = "RPM"
        self.assertEqual(self.client.post("/api/ingest", json=sample, headers=ingest).status_code, 200)
        fleet = self.client.get("/api/fleet", headers=admin).json()
        alarm = next(alarm for alarm in fleet["alarms"] if alarm["machine_id"] == machine["id"])
        self.assertIn("below 600 RPM", alarm["message"])
        configured = {row["id"]: row for row in fleet["machines"]}
        self.assertEqual(configured["WORKSHOP_02"]["metric_definitions"]["speed"]["unit"], "Hz")
        self.assertEqual(self.client.post(path, json={"revision": 2, "monitoring": machine["monitoring"]}, headers=admin).status_code, 409)
        document = self.client.get("/api/admin/backup", headers=admin).json()
        self.assertTrue(restore_drill(document)["restored_and_compared"])

    def test_custom_machine_rejects_ambiguous_measurements_and_thresholds(self):
        machine = self.custom_machine()
        measurements = machine["monitoring"]["measurements"]
        measurements[0]["alarm"]["critical"] = 900
        self.assertEqual(self.client.post("/api/machines", json=machine, headers=self.headers("admin")).status_code, 422)
        measurements[0]["alarm"]["critical"] = 1200
        measurements.append({**measurements[0], "key": "SPEED"})
        self.assertEqual(self.client.post("/api/machines", json=machine, headers=self.headers("admin")).status_code, 422)

    def test_custom_rule_continues_on_a_fresh_metric_when_another_metric_is_missing(self):
        machine = self.custom_machine(source="precision-gateway")
        measurements = machine["monitoring"]["measurements"]
        measurements[0].update(unit="A", key="small_current")
        measurements[0]["alarm"].update(warning=1e-10, critical=None, trigger_seconds=5, clear_margin=0)
        measurements.append({"key": "vibration", "label": "Vibration", "unit": "mm/s"})
        admin = self.headers("admin")
        self.assertEqual(self.client.post("/api/machines", json=machine, headers=admin).status_code, 200)
        self.clock.advance(30)
        for index in range(2):
            reading = {"machine_id": machine["id"], "source": machine["data_source"], "sample_id": str(index),
                       "measured_at": timestamp(self.clock()),
                       "metrics": {"small_current": {"unit": "A", "value": 2e-10}}}
            self.assertEqual(self.client.post("/api/ingest", json=reading,
                headers={"X-Ingestion-Key": os.environ["INGESTION_API_KEY"]}).status_code, 200)
            app.state.telemetry.check_freshness()
            self.clock.advance(5)
        alarms = self.client.get("/api/fleet", headers=admin).json()["alarms"]
        self.assertEqual({alarm["rule_id"] for alarm in alarms if alarm["machine_id"] == machine["id"]},
                         {"small_current", "telemetry-stale"})

    def test_existing_site_profile_named_custom_can_still_be_used(self):
        service = app.state.telemetry
        self.addCleanup(service.configuration["profiles"].pop, "custom")
        service.configuration["profiles"]["custom"] = copy.deepcopy(service.configuration["profiles"]["motor"])
        machine = self.custom_machine(source="site-gateway")
        machine.pop("monitoring")
        admin = self.headers("admin")
        result = self.client.post("/api/machines", json=machine, headers=admin)
        self.assertEqual(result.status_code, 200, result.text)
        fleet = self.client.get("/api/fleet", headers=admin).json()
        self.assertEqual(next(row for row in fleet["machines"] if row["id"] == machine["id"])["profile_label"], "Motor")
        document = self.client.get("/api/admin/backup", headers=admin).json()
        self.assertTrue(restore_drill(document, configuration=service.configuration)["restored_and_compared"])


if __name__ == "__main__":
    unittest.main()
