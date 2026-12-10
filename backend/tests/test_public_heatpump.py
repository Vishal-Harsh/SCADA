from io import BytesIO
import json
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from app.public_heatpump import MACHINE_ID, POLL_SECONDS, PublicHeatPumpFeed, retry_after_seconds
from app.worker import IngestionWorker
from test_telemetry import TelemetryFixture


class PublicHeatPumpTests(TelemetryFixture, unittest.TestCase):
    def test_imports_meter_values_with_source_times_and_deduplicates_overlap(self):
        calls = []
        newest = int(self.clock().timestamp() * 1000) - 120_000
        oldest = newest - 60_000

        def read_source(request, timeout):
            calls.append(request)
            return BytesIO(json.dumps({
                "heatpump_elec": [
                    [newest, 0],
                    [newest - 15_000, None],
                    [oldest, 26.75],
                    [newest + 240_000, 100],
                    [newest - 30_000, "unavailable"],
                ],
            }).encode())

        feed = PublicHeatPumpFeed(self.service, open_source=read_source)
        self.assertEqual(feed.poll(), 2)
        self.assertEqual(feed.poll(), 0)
        for request in calls:
            destination = urlsplit(request.full_url)
            self.assertEqual((destination.scheme, destination.hostname, destination.path),
                             ("https", "heatpumpmonitor.org", "/timeseries/data"))
            params = parse_qs(destination.query)
            self.assertEqual(params["id"], ["2"])
            self.assertEqual(params["feeds"], ["heatpump_elec"])
            self.assertEqual(params["interval"], ["60"])
            self.assertEqual(int(params["start"][0]) % 60_000, 0)
            self.assertNotIn("Authorization", request.headers)
            self.assertNotIn("X-ingestion-key", request.headers)

        pump = next(machine for machine in self.service.snapshot()["machines"] if machine["id"] == MACHINE_ID)
        reading = pump["metrics"]["power_w"]
        self.assertEqual(reading["value"], 0)
        self.assertEqual(reading["unit"], "W")
        self.assertEqual(reading["measured_at"], "2026-12-09T11:58:00.000000+00:00")
        self.assertEqual(pump["freshness"], "reporting")
        self.assertEqual(len(self.service.history(MACHINE_ID, "power_w")), 2)

    def test_missing_samples_leave_the_last_real_reading_stale(self):
        upstream = {"heatpump_elec": [[int(self.clock().timestamp() * 1000) - 120_000, 31]]}
        feed = PublicHeatPumpFeed(
            self.service, open_source=lambda *_args, **_kwargs: BytesIO(json.dumps(upstream).encode()),
        )
        self.assertEqual(feed.poll(), 1)
        original = self.service.history(MACHINE_ID, "power_w")
        self.clock.advance(700)
        upstream["heatpump_elec"] = [[int(self.clock().timestamp() * 1000) - 120_000, None]]
        self.assertEqual(feed.poll(), 0)
        self.service.check_freshness()
        snapshot = self.service.snapshot()
        pump = next(machine for machine in snapshot["machines"] if machine["id"] == MACHINE_ID)
        self.assertEqual(pump["freshness"], "stale")
        self.assertEqual(pump["last_measured_at"], original[0]["measured_at"])
        self.assertTrue(any(alarm["machine_id"] == MACHINE_ID and alarm["rule_id"] == "telemetry-stale"
                            for alarm in snapshot["alarms"]))

    def test_refuses_to_publish_into_an_asset_with_the_same_id_but_a_different_source(self):
        self.service.add_asset({
            "id": MACHINE_ID, "name": "Site pump", "equipment_name": "Site pump", "profile": "pump",
            "location": "Workshop", "data_source": "site-gateway",
        }, "admin")
        feed = PublicHeatPumpFeed(self.service, open_source=lambda *_args, **_kwargs: self.fail("Source was contacted"))
        with self.assertRaisesRegex(ValueError, "different machine"):
            feed.poll()

    def test_public_poll_lease_survives_an_overlapping_service_restart(self):
        first = IngestionWorker(self.service)
        second = IngestionWorker(self.service)
        self.assertTrue(first._claim("public_heatpump_lease", lease_seconds=140))
        first.stop()
        self.clock.advance(20)
        self.assertFalse(second._claim("public_heatpump_lease", lease_seconds=140))
        self.assertTrue(second._claim())
        self.clock.advance(120)
        self.assertTrue(second._claim("public_heatpump_lease", lease_seconds=140))

    def test_public_poll_cooldown_survives_a_restart_after_timeout(self):
        worker = IngestionWorker(self.service)
        with patch.object(worker.stop_event, "wait", side_effect=[False, True]), patch.object(
            PublicHeatPumpFeed, "poll", side_effect=TimeoutError,
        ), self.assertLogs("equipment.worker", "WARNING"):
            worker._run_public_heatpump()
        worker.stop()

        replacement = IngestionWorker(self.service)
        self.clock.advance(POLL_SECONDS + 30)
        self.assertFalse(replacement._claim("public_heatpump_lease", lease_seconds=POLL_SECONDS))
        self.clock.advance(POLL_SECONDS)
        self.assertTrue(replacement._claim("public_heatpump_lease", lease_seconds=POLL_SECONDS))

    def test_respects_upstream_retry_after(self):
        limit = HTTPError("https://heatpumpmonitor.org", 429, "Rate limited", {"Retry-After": "900"}, None)
        self.assertEqual(retry_after_seconds(limit, self.clock()), 900)
        limit.headers["Retry-After"] = "Wed, 09 Dec 2026 12:10:00 GMT"
        self.assertEqual(retry_after_seconds(limit, self.clock()), 600)
