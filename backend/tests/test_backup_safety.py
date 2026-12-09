import copy
import hashlib
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from app import storage as db
from app.backup import export_backup, restore_backup, save_snapshot
from app.maintenance import main, restore_drill
from app.telemetry import TelemetryService
from test_telemetry import TelemetryFixture


class BackupSafetyTests(TelemetryFixture, unittest.TestCase):
    def test_backup_requires_explicit_database_target_before_initializing_service(self):
        for environment in ({}, {"APP_ENV": "production"}):
            with patch.dict("os.environ", environment, clear=True), patch("sys.argv", ["maintenance", "backup", "--directory", self.temporary.name]), patch("app.maintenance.TelemetryService") as service:
                self.assertEqual(main(), 1)
                service.assert_not_called()

    def test_configuration_path_is_resolved_after_environment_loading(self):
        configuration = copy.deepcopy(self.service.configuration)
        configuration["machines"][0]["equipment_name"] = "Configured after import"
        path = Path(self.temporary.name) / "custom-equipment.json"
        path.write_text(json.dumps(configuration), encoding="utf-8")
        from app.equipment import get_equipment_configuration
        with patch.dict("os.environ", {"EQUIPMENT_CONFIG_FILE": str(path)}):
            self.assertEqual(get_equipment_configuration()["machines"][0]["equipment_name"], "Configured after import")

    def test_read_only_service_does_not_seed_or_migrate_database(self):
        with patch("app.storage.migrate") as migrate, patch.object(TelemetryService, "_insert_asset") as insert:
            reader = TelemetryService(self.service.engine, configuration=self.service.configuration, initialize=False)
            export_backup(reader)
            migrate.assert_not_called()
            insert.assert_not_called()

    def resigned(self, document):
        document["sha256"] = hashlib.sha256(json.dumps(document["payload"], sort_keys=True, allow_nan=False).encode()).hexdigest()
        return document

    def test_rejects_logically_invalid_backup_even_with_valid_checksum(self):
        self.service.ingest(self.sample())
        original = export_backup(self.service)
        bad_reference = copy.deepcopy(original)
        bad_reference["payload"]["tables"]["metric_readings"][0]["sample_key"] = "missing-sample"
        duplicate = copy.deepcopy(original)
        duplicate["payload"]["tables"]["assets"].append(copy.deepcopy(duplicate["payload"]["tables"]["assets"][0]))
        invalid_type = copy.deepcopy(original)
        invalid_type["payload"]["tables"]["metric_latest"][0]["value"] = "not-a-number"
        for document in (bad_reference, duplicate, invalid_type):
            with self.assertRaises(ValueError):
                restore_backup(self.service, self.resigned(document))
        self.assertEqual(export_backup(self.service)["payload"]["tables"], original["payload"]["tables"])

    def test_snapshot_failure_cannot_replace_operational_state(self):
        document = export_backup(self.service)
        self.service.ingest(self.sample())
        before = export_backup(self.service)["payload"]["tables"]
        with patch("app.backup.save_snapshot", side_effect=OSError("destination unavailable")):
            with self.assertRaises(OSError):
                restore_backup(self.service, document)
        self.assertEqual(export_backup(self.service)["payload"]["tables"], before)

    def test_restore_drill_preserves_every_table_and_does_not_touch_live_state(self):
        alarm = self.temperature_alarm()
        self.service.acknowledge(alarm["id"], "operator")
        before = export_backup(self.service)
        report = restore_drill(before)
        self.assertTrue(report["restored_and_compared"])
        self.assertEqual(export_backup(self.service)["payload"]["tables"], before["payload"]["tables"])

    def test_concurrent_ingestion_waits_until_restore_finishes(self):
        document = export_backup(self.service)
        other = TelemetryService(db.database_engine(self.url), clock=self.clock)
        writer_done = threading.Event()
        body = self.sample()
        writer_errors = []
        def write():
            try:
                other.ingest(body)
            except Exception as error:
                writer_errors.append(error)
            finally:
                writer_done.set()
        writer = threading.Thread(target=write)
        def snapshot_hook(service, current):
            path = save_snapshot(service, current)
            writer.start()
            self.assertFalse(writer_done.wait(0.2), "An ingestion write crossed the restore boundary.")
            return path
        try:
            with patch("app.backup.save_snapshot", side_effect=snapshot_hook):
                restore_backup(self.service, document)
            self.assertTrue(writer_done.wait(5))
            self.assertEqual(writer_errors, [])
            current = next(machine for machine in self.service.snapshot()["machines"] if machine["id"] == "MC_03")
            self.assertIn("Temperature", current["metrics"])
        finally:
            if writer.ident:
                writer.join(5)
            other.engine.dispose()
