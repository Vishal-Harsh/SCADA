import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from urllib.error import URLError

from backend.app.readings_generator import PumpGenerator, ScadaClient, map_reading, validate_mapping


class GeneratorTests(unittest.TestCase):
    def test_demo_emits_unique_samples_and_all_pump_metrics(self):
        pump = PumpGenerator()
        first = pump.sample("normal")
        hot = pump.sample("high_temperature")
        self.assertNotEqual(first["sample_id"], hot["sample_id"])
        self.assertEqual(first["source"], "simulated-external-pump")
        self.assertEqual(set(first["metrics"]), {"Temperature", "Pressure", "Vibration", "Voltage", "Current"})
        self.assertLess(first["metrics"]["Temperature"]["value"], 68)
        self.assertGreater(hot["metrics"]["Temperature"]["value"], 80)

    def test_real_mapping_preserves_ids_timestamps_and_units_without_filling_missing_tags(self):
        config = validate_mapping({"machine_id": "PUMP_SITE_1", "source": "site-gateway",
                                   "metrics": {"Pressure": {"tag": "PT_101", "unit": "kPa"},
                                               "Temperature": {"tag": "TT_101", "unit": "°C"}}})
        timestamp = datetime.now(timezone.utc).isoformat()
        sample = map_reading(config, {"sample_id": "device-001", "measured_at": timestamp,
                                      "tags": {"PT_101": 275.79, "unmapped": 500}})
        self.assertEqual(sample, {"machine_id": "PUMP_SITE_1", "source": "site-gateway",
                                  "sample_id": "device-001", "measured_at": timestamp,
                                  "metrics": {"Pressure": {"value": 275.79, "unit": "kPa"}}})
        with self.assertRaises(ValueError):
            map_reading(config, {"sample_id": "device-002", "measured_at": timestamp,
                                 "tags": {"PT_101": float("nan")}})

    def test_real_mapping_cannot_reuse_demo_machine_or_source(self):
        for machine, source in (("PUMP_DEMO_01", "gateway"), ("PUMP_SITE_1", "simulated-external-pump"),
                                ("PUMP_SITE_1", "simulator")):
            with self.subTest(machine=machine, source=source), self.assertRaises(ValueError):
                validate_mapping({"machine_id": machine, "source": source,
                                  "metrics": {"Pressure": {"tag": "PT", "unit": "PSI"}}})

    def test_retry_reuses_same_serialized_sample(self):
        client = ScadaClient("http://127.0.0.1:8000", "test-only-key")
        client.request = Mock(side_effect=[URLError("connection reset"), {"duplicate": True}])
        self.assertEqual(client.send(PumpGenerator().sample("normal"), retry_delay=0), {"duplicate": True})
        self.assertEqual(client.request.call_args_list[0], client.request.call_args_list[1])
