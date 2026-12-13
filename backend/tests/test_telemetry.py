import copy
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema
from app import storage as db
from app.backup import export_backup, restore_backup
from app.equipment import get_equipment_configuration
from app.migration import import_legacy
from app.telemetry import TelemetryService, timestamp
from app.worker import IngestionWorker


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class TelemetryFixture:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.url = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{Path(self.temporary.name).as_posix()}/test.sqlite3"
        self.test_schema = None
        self.base_engine = None
        if os.getenv("TEST_DATABASE_URL"):
            if make_url(self.url).get_backend_name() != "postgresql":
                raise ValueError("TEST_DATABASE_URL must point to PostgreSQL.")
            self.test_schema = "equipment_test_" + uuid.uuid4().hex
            self.base_engine = db.database_engine(self.url)
            with self.base_engine.begin() as connection:
                connection.execute(CreateSchema(self.test_schema))
            self.url = make_url(self.url).update_query_dict({"options": f"-csearch_path={self.test_schema}"}).render_as_string(hide_password=False)
        engine = db.database_engine(self.url)
        self.clock = Clock()
        self.service = TelemetryService(engine, clock=self.clock)
        self.counter = 0
        self.environment = patch.dict(os.environ, {"OPERATIONAL_BACKUP_DIR": str(Path(self.temporary.name) / "backups"), "TELEMETRY_MODE": "simulation", "ALARM_WEBHOOK_URL": ""})
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.service.engine.dispose()
        if self.base_engine:
            with self.base_engine.begin() as connection:
                connection.execute(DropSchema(self.test_schema, cascade=True))
            self.base_engine.dispose()
        self.temporary.cleanup()

    def sample(self, machine="MC_03", temperature=60, **changes):
        self.counter += 1
        profile_id = "motor" if machine == "MT_01" else "pump"
        profile = self.service.configuration["profiles"][profile_id]
        metrics = {metric: {"value": self.service.configuration["metrics"][metric]["simulation_value"], "unit": self.service.configuration["metrics"][metric]["unit"]} for metric in profile["metrics"]}
        metrics["Temperature"]["value"] = temperature
        body = {"machine_id": machine, "sample_id": str(self.counter), "source": "simulator", "measured_at": timestamp(self.clock()), "metrics": metrics}
        body.update(changes)
        return body

    def temperature_alarm(self):
        self.service.ingest(self.sample(temperature=90))
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=90))
        return next(a for a in self.service.snapshot()["alarms"] if a["rule_id"] == "temperature")


class TelemetryTests(TelemetryFixture, unittest.TestCase):
    def test_two_monitoring_edits_with_the_same_revision_cannot_both_commit(self):
        monitoring = {"measurements": [{"key": "speed", "label": "Speed", "unit": "RPM",
                                       "alarm": {"direction": "above", "warning": 1000}}]}
        self.service.add_asset({"id": "FAN_01", "name": "Workshop fan", "profile": "custom",
                                "equipment_name": "Workshop fan", "location": "Workshop",
                                "data_source": "site-gateway", "monitoring": monitoring}, "admin")
        other = TelemetryService(db.database_engine(self.url), clock=self.clock)
        results = []
        start = threading.Barrier(2)

        def save(service, limit):
            settings = copy.deepcopy(monitoring)
            settings["measurements"][0]["alarm"]["warning"] = limit
            start.wait(timeout=5)
            try:
                service.update_monitoring("FAN_01", settings, 1, "admin")
                results.append("saved")
            except ValueError as error:
                results.append(str(error))

        threads = [threading.Thread(target=save, args=(service, limit))
                   for service, limit in ((self.service, 1200), (other, 1400))]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertCountEqual(results, ["saved", "This configuration was changed elsewhere. Reopen it before saving."])
            self.assertEqual([event["revision"] for event in self.service.monitoring_history("FAN_01")], [2, 1])
        finally:
            other.engine.dispose()

    def test_single_demo_mode_hides_builtin_assets_without_losing_saved_data(self):
        old_alarm = self.temperature_alarm()
        self.service.add_asset({"id": "PUMP_DEMO_01", "name": "External Demo Pump", "profile": "pump",
                                "equipment_name": "Demo pump", "location": "Test bench",
                                "data_source": "simulated-external-pump"}, "admin")
        before = export_backup(self.service)["payload"]["tables"]

        with patch.dict(os.environ, {"SCADA_HIDE_BUILTIN_DEMOS": "true"}):
            self.service = TelemetryService(self.service.engine, clock=self.clock)
            fleet = self.service.snapshot()
            self.assertEqual([machine["id"] for machine in fleet["machines"]], ["PUMP_DEMO_01"])
            self.assertEqual(fleet["alarms"], [])
            self.assertEqual(fleet["active_alarm_count"], 0)
            with self.assertRaises(ValueError):
                self.service.history("MC_03", "Temperature")
            with self.assertRaises(ValueError):
                self.service.ingest(self.sample(temperature=92))
            sent = []
            IngestionWorker(self.service).deliver_notifications(sender=sent.append)
            self.assertEqual(sent, [])
            self.clock.advance(400)
            IngestionWorker(self.service).tick()
            accepted = self.service.ingest(self.sample(machine="PUMP_DEMO_01", source="simulated-external-pump"))
            self.assertEqual(accepted["status"], "accepted")
            self.service.add_asset({"id": "MACHINE_SITE_01", "name": "Customer machine", "profile": "motor",
                                    "equipment_name": "Site equipment", "location": "Workshop",
                                    "data_source": "site-gateway"}, "admin")
            live = self.service.snapshot()
            self.assertEqual({machine["id"] for machine in live["machines"]}, {"PUMP_DEMO_01", "MACHINE_SITE_01"})
            self.assertEqual(next(machine for machine in live["machines"] if machine["id"] == "PUMP_DEMO_01")["freshness"], "reporting")
            saved = export_backup(self.service)["payload"]["tables"]
            self.assertEqual(
                {sample["id"]: sample for sample in saved["telemetry_samples"] if sample["source"] == "simulator"},
                {sample["id"]: sample for sample in before["telemetry_samples"]},
            )
            self.assertEqual([alarm["id"] for alarm in saved["equipment_alarms"] if alarm["machine_id"] != "PUMP_DEMO_01"],
                             [old_alarm["id"]])

    def test_single_demo_mode_skips_builtin_seed_assets_in_a_new_database(self):
        with patch.dict(os.environ, {"SCADA_HIDE_BUILTIN_DEMOS": "true"}):
            engine = db.database_engine(f"sqlite:///{Path(self.temporary.name, 'new.sqlite3').as_posix()}")
            try:
                standalone = TelemetryService(engine, clock=self.clock)
                self.assertEqual(export_backup(standalone)["payload"]["tables"]["assets"], [])
                standalone.add_asset({"id": "MC_01", "name": "Workshop drive", "profile": "motor",
                                      "equipment_name": "Drive motor", "location": "Workshop",
                                      "data_source": "site-gateway"}, "admin")
                self.assertEqual([machine["id"] for machine in standalone.snapshot()["machines"]], ["MC_01"])
            finally:
                engine.dispose()

    def test_alarm_acknowledgement_and_restart_recovery(self):
        alarm = self.temperature_alarm()
        self.service.acknowledge(alarm["id"], "operator-7")
        self.service.engine.dispose()
        self.service = TelemetryService(db.database_engine(self.url), clock=self.clock)
        persisted = next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])
        self.assertEqual(persisted["acknowledged_by"], "operator-7")
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=65))
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=65))
        recovered = next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])
        self.assertEqual(recovered["status"], "CLEARED")
        self.assertEqual([r["kind"] for r in self.service.alarm_history(alarm["id"])], ["RAISED", "ACKNOWLEDGED", "CLEARED"])

    def test_duplicate_does_not_refresh_reading_or_repeat_alarm(self):
        body = self.sample()
        self.service.ingest(body)
        self.clock.advance(20)
        self.assertEqual(self.service.ingest(body)["status"], "duplicate")
        self.service.check_freshness()
        asset = next(m for m in self.service.snapshot()["machines"] if m["id"] == "MC_03")
        self.assertEqual(asset["freshness"], "stale")
        with self.service.engine.connect() as connection:
            self.assertEqual(connection.execute(select(func.count()).select_from(db.samples)).scalar_one(), 1)
        changed = copy.deepcopy(body)
        changed["metrics"]["Temperature"]["value"] = 95
        with self.assertRaisesRegex(ValueError, "reused"):
            self.service.ingest(changed)

    def test_units_convert_and_incompatible_units_are_rejected_atomically(self):
        body = self.sample()
        body["metrics"]["Temperature"] = {"value": 140, "unit": "°F"}
        self.service.ingest(body)
        asset = next(m for m in self.service.snapshot()["machines"] if m["id"] == "MC_03")
        self.assertAlmostEqual(asset["metrics"]["Temperature"]["value"], 60)
        invalid = self.sample()
        invalid["metrics"]["Pressure"]["unit"] = "°C"
        with self.assertRaisesRegex(ValueError, "cannot be converted"):
            self.service.ingest(invalid)
        with self.service.engine.connect() as connection:
            self.assertEqual(connection.execute(select(func.count()).select_from(db.samples)).scalar_one(), 1)
            self.assertEqual(connection.execute(select(func.count()).select_from(db.rejections)).scalar_one(), 1)

    def test_late_reading_cannot_clear_current_alarm(self):
        alarm = self.temperature_alarm()
        self.clock.advance(5)
        old = self.sample(temperature=50, measured_at=timestamp(self.clock() - timedelta(minutes=1)))
        self.assertEqual(self.service.ingest(old)["status"], "historical")
        self.assertIsNone(next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])["cleared_at"])

    def test_stale_is_per_machine_and_does_not_clear_equipment_alarm(self):
        alarm = self.temperature_alarm()
        self.clock.advance(16)
        self.service.ingest(self.sample(machine="MT_01"))
        self.service.check_freshness()
        snapshot = self.service.snapshot()
        states = {m["id"]: m["freshness"] for m in snapshot["machines"]}
        self.assertEqual(states["MC_03"], "stale")
        self.assertEqual(states["MT_01"], "reporting")
        self.assertIsNone(next(a for a in snapshot["alarms"] if a["id"] == alarm["id"])["cleared_at"])

    def test_hysteresis_and_interrupted_recovery(self):
        alarm = self.temperature_alarm()
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=79))
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=79))
        self.assertIsNone(next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])["cleared_at"])
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=65))
        self.clock.advance(20)
        self.service.check_freshness()
        self.service.ingest(self.sample(temperature=65))
        self.assertIsNone(next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])["cleared_at"])
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=65))
        self.assertIsNotNone(next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])["cleared_at"])

    def test_partial_samples_cannot_hide_missing_metrics(self):
        self.service.ingest(self.sample())
        self.clock.advance(20)
        self.service.ingest(self.sample(metrics={"Temperature": {"value": 60, "unit": "°C"}}))
        asset = next(m for m in self.service.snapshot()["machines"] if m["id"] == "MC_03")
        self.assertEqual(asset["freshness"], "stale")
        self.assertCountEqual(asset["stale_metrics"], ["Pressure", "Vibration", "Voltage", "Current"])

    def test_stale_pressure_does_not_interrupt_temperature_alarm_or_recovery(self):
        self.service.ingest(self.sample())
        self.clock.advance(20)
        for temperature in [90, 90, 60, 60]:
            self.service.ingest(self.sample(metrics={"Temperature": {"value": temperature, "unit": "°C"}}))
            self.service.check_freshness()
            self.clock.advance(5)
        incidents = {event["rule_id"]: event for event in self.service.snapshot()["alarms"]
                     if event["machine_id"] == "MC_03"}
        self.assertEqual(incidents["temperature"]["status"], "CLEARED")
        self.assertEqual(incidents["telemetry-stale"]["status"], "ACTIVE")

    def test_timeout_resets_only_the_missing_sensor_timer(self):
        self.service.ingest(self.sample(temperature=90))
        self.clock.advance(15)
        self.service.check_freshness()
        with self.service.engine.connect() as connection:
            pending = connection.execute(select(db.rules.c.pending_since).where(
                db.rules.c.machine_id == "MC_03", db.rules.c.rule_id == "temperature"
            )).scalar_one()
        self.assertIsNone(pending)

    def test_reading_at_timeout_cannot_confirm_recovery(self):
        alarm = self.temperature_alarm()
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=60))
        delayed = self.clock() + timedelta(seconds=5)
        self.clock.advance(20)
        self.service.ingest(self.sample(temperature=60, measured_at=delayed))
        event = next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])
        self.assertIsNone(event["cleared_at"])

    def test_first_reading_timeout_is_stale_until_valid_data_arrives(self):
        def current_asset():
            return next(asset for asset in self.service.snapshot()["machines"] if asset["id"] == "MC_03")

        self.assertEqual(current_asset()["freshness"], "awaiting")
        self.clock.advance(16)
        self.service.check_freshness()
        self.assertEqual(current_asset()["freshness"], "stale")
        self.assertIsNone(current_asset()["last_measured_at"])
        self.service.ingest(self.sample())
        self.service.check_freshness()
        self.assertEqual(current_asset()["freshness"], "reporting")
        self.assertEqual(current_asset()["stale_metrics"], [])

    def test_open_alarms_survive_the_recent_history_limit(self):
        active = self.temperature_alarm()
        self.service.acknowledge(active["id"], "operator")
        self.clock.advance(1)
        now = timestamp(self.clock())
        with self.service.transaction() as connection:
            connection.execute(db.alarms.insert(), [
                dict(id=f"history-{index}", machine_id="MC_03", rule_id="pressure",
                     metric="Pressure", severity="WARNING", message="Recovered",
                     raised_at=now, updated_at=now, cleared_at=now)
                for index in range(501)
            ])
        fleet = self.service.snapshot()
        self.assertEqual(fleet["active_alarm_count"], 1)
        self.assertEqual([a["id"] for a in fleet["alarms"] if a["status"] == "ACKNOWLEDGED"], [active["id"]])
        self.assertEqual(len(fleet["alarms"]), 501)

    def test_severity_escalates_on_one_incident(self):
        self.service.ingest(self.sample(temperature=75))
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=75))
        incident = next(a for a in self.service.snapshot()["alarms"] if a["metric"] == "Temperature")
        self.assertEqual(incident["severity"], "WARNING")
        self.clock.advance(5)
        self.service.ingest(self.sample(temperature=90))
        events = [a for a in self.service.snapshot()["alarms"] if a["metric"] == "Temperature"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], incident["id"])
        self.assertEqual(events[0]["severity"], "CRITICAL")
        self.assertEqual(self.service.alarm_history(incident["id"])[-1]["kind"], "ESCALATED")

    def test_future_unknown_and_invalid_samples_are_rejected(self):
        for body in (self.sample(measured_at=timestamp(self.clock() + timedelta(minutes=10))), self.sample(machine_id="unknown"), self.sample(metrics={"Temperature": {"value": float("nan"), "unit": "°C"}})):
            with self.assertRaises(ValueError):
                self.service.ingest(body)

    def test_stale_alarm_escalates_and_clears_on_complete_fresh_readings(self):
        self.service.ingest(self.sample())
        self.clock.advance(16)
        self.service.check_freshness()
        self.clock.advance(301)
        self.service.check_freshness()
        alarm = next(a for a in self.service.snapshot()["alarms"] if a["machine_id"] == "MC_03" and a["metric"] == "Telemetry")
        self.assertEqual(alarm["severity"], "CRITICAL")
        self.service.ingest(self.sample())
        self.service.check_freshness()
        recovered = next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])
        self.assertEqual(recovered["status"], "CLEARED")

    def test_worker_runs_without_http_and_configuration_adds_machine(self):
        worker = IngestionWorker(self.service)
        worker.tick()
        self.assertEqual(len([m for m in self.service.snapshot()["machines"] if m["freshness"] == "reporting"]), 6)
        self.service.add_asset({"id": "MT_02", "name": "Motor 2", "profile": "motor", "equipment_name": "Auxiliary motor", "location": "Pump room", "data_source": "simulator"}, "admin")
        self.clock.advance(5)
        worker.tick()
        asset = next(m for m in self.service.snapshot()["machines"] if m["id"] == "MT_02")
        self.assertEqual(asset["freshness"], "reporting")
        self.assertNotIn("Pressure", asset["metrics"])
        worker.stop()

    def test_only_one_worker_holds_ingestion_lease(self):
        first, second = IngestionWorker(self.service), IngestionWorker(self.service)
        self.assertTrue(first._claim())
        self.assertFalse(second._claim())
        self.clock.advance(11)
        self.assertTrue(second._claim())

    def test_expired_worker_cannot_write_after_takeover(self):
        first, second = IngestionWorker(self.service), IngestionWorker(self.service)
        first.tick()
        self.clock.advance(11)
        self.assertTrue(second._claim())
        self.assertFalse(first._produce_sample("MC_01"))
        second.tick()
        with self.service.engine.connect() as connection:
            sequence = connection.execute(select(db.controls.c.sequence).where(db.controls.c.machine_id == "MC_01")).scalar_one()
        self.assertEqual(sequence, 2)

    def test_sample_and_simulator_sequence_roll_back_together(self):
        worker = IngestionWorker(self.service)
        self.assertTrue(worker._claim())
        with patch.object(self.service, "_ingest", side_effect=OSError("storage failure")):
            with self.assertRaises(OSError):
                worker._produce_sample("MC_01")
        with self.service.engine.connect() as connection:
            sequence = connection.execute(select(db.controls.c.sequence).where(db.controls.c.machine_id == "MC_01")).scalar_one()
        self.assertEqual(sequence, 0)

    def test_slow_notification_receiver_does_not_hold_ingestion_lock(self):
        self.temperature_alarm()
        worker = IngestionWorker(self.service)
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        def receiver(_event):
            entered.set()
            release.wait(5)
        delivery = threading.Thread(target=lambda: worker.deliver_notifications(receiver))
        delivery.start()
        try:
            self.assertTrue(entered.wait(3))
            self.clock.advance(5)
            producer = threading.Thread(target=lambda: (worker.tick(), done.set()))
            producer.start()
            self.assertTrue(done.wait(3), "Notification delivery blocked ingestion.")
            producer.join()
        finally:
            release.set()
            delivery.join(5)

    def test_concurrent_duplicate_is_processed_once_across_connections(self):
        other = TelemetryService(db.database_engine(self.url), clock=self.clock)
        from concurrent.futures import ThreadPoolExecutor
        body = self.sample()
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda service: service.ingest(body)["status"], (self.service, other)))
            self.assertCountEqual(results, ["accepted", "duplicate"])
        finally:
            other.engine.dispose()

    def test_backup_restores_acknowledgements_and_rejects_corruption(self):
        alarm = self.temperature_alarm()
        self.service.acknowledge(alarm["id"], "operator")
        document = export_backup(self.service)
        self.clock.advance(5)
        restore_backup(self.service, document)
        self.assertEqual(next(a for a in self.service.snapshot()["alarms"] if a["id"] == alarm["id"])["acknowledged_by"], "operator")
        document["payload"]["tables"]["equipment_alarms"][0]["message"] = "Corrupted"
        with self.assertRaisesRegex(ValueError, "checksum"):
            restore_backup(self.service, document)

    def test_notification_retry_and_success_are_persisted(self):
        self.temperature_alarm()
        worker = IngestionWorker(self.service)
        def failed(_event):
            raise OSError("receiver offline")
        worker.deliver_notifications(failed)
        self.clock.advance(10)
        received = []
        worker.deliver_notifications(lambda event: received.append(event["id"]))
        self.assertGreater(len(received), 0)
        with self.service.engine.connect() as connection:
            self.assertTrue(all(r["attempts"] == 2 and r["delivered_at"] for r in connection.execute(select(db.outbox)).mappings()))

    def test_legacy_import_is_read_only_and_repeatable(self):
        source = Path(self.temporary.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(source)) as connection:
            connection.execute("CREATE TABLE sensor_readings (id INTEGER PRIMARY KEY, Time TEXT, Machine TEXT, Temperature REAL, Pressure REAL, Vibration REAL, Voltage REAL, Current REAL, Fault INTEGER)")
            connection.execute("INSERT INTO sensor_readings VALUES (1, '2026-01-01 10:00:00', 'MC_01',60,40,2,220,10,0)")
            connection.commit()
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        self.assertGreater(import_legacy(self.service, source)["readings"], 0)
        self.assertTrue(import_legacy(self.service, source)["already_imported"])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
