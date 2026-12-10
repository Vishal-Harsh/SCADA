"""Standalone SCADA telemetry producer. Requires only Python's standard library."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


LOCAL_API = "http://127.0.0.1:8000"
DEMO_ASSET = {
    "id": "PUMP_DEMO_01",
    "name": "External Demo Pump",
    "profile": "pump",
    "equipment_name": "Simulated centrifugal pump",
    "location": "Virtual test bench",
    "service": "External readings demonstration",
    "data_source": "simulated-external-pump",
}
DEMO_METRICS = {
    "Temperature": (59, "°C"),
    "Pressure": (40, "PSI"),
    "Vibration": (2.2, "mm/s"),
    "Voltage": (220, "V"),
    "Current": (10, "A"),
}


class PumpGenerator:
    def __init__(self):
        self.sequence = 0

    def sample(self, condition):
        self.sequence += 1
        metrics = {
            metric: {"value": round(base * (1 + 0.02 * math.sin(self.sequence / 5 + index)), 3),
                     "unit": unit}
            for index, (metric, (base, unit)) in enumerate(DEMO_METRICS.items())
        }
        if condition == "high_temperature":
            metrics["Temperature"]["value"] = 92.0
        return {
            "machine_id": DEMO_ASSET["id"],
            "source": DEMO_ASSET["data_source"],
            "sample_id": uuid4().hex,
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "metrics": metrics,
        }


def validate_mapping(config):
    if not isinstance(config, dict) or set(config) != {"machine_id", "source", "metrics"}:
        raise ValueError("Mapping requires machine_id, source and metrics.")
    for key in ("machine_id", "source"):
        value = config[key]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
            raise ValueError(f"Invalid {key} in mapping.")
    if (config["machine_id"].upper() == DEMO_ASSET["id"]
            or config["source"].lower() in {"simulator", DEMO_ASSET["data_source"]}):
        raise ValueError("Use a separate machine ID and source for real readings.")
    metrics = config["metrics"]
    if not isinstance(metrics, dict) or not 1 <= len(metrics) <= 100:
        raise ValueError("Map between 1 and 100 metrics.")
    for definition in metrics.values():
        if (not isinstance(definition, dict) or set(definition) != {"tag", "unit"}
                or not all(isinstance(v, str) and v.strip() for v in definition.values())
                or len(definition["unit"]) > 30):
            raise ValueError("Every metric mapping requires a tag and a unit.")
    return config


def map_reading(config, reading):
    if not isinstance(reading, dict) or not isinstance(reading.get("tags"), dict):
        raise ValueError("Each reading must be an object with a tags object.")
    sample_id = reading.get("sample_id")
    measured_at = reading.get("measured_at")
    if not isinstance(sample_id, str) or not sample_id.strip() or len(sample_id) > 160:
        raise ValueError("Supply a stable sample_id of 1 to 160 characters.")
    if (not isinstance(measured_at, str) or not 10 <= len(measured_at) <= 40
            or datetime.fromisoformat(measured_at).utcoffset() is None):
        raise ValueError("Supply a measurement time with its timezone.")
    tags = reading["tags"]
    metrics = {}
    for metric, definition in config["metrics"].items():
        tag = definition["tag"]
        if tag not in tags or tags[tag] is None:
            continue
        try:
            value = float(tags[tag]) if type(tags[tag]) in (int, float) else math.nan
        except OverflowError:
            value = math.nan
        if not math.isfinite(value):
            raise ValueError("Mapped readings must be finite numeric values or null for missing data.")
        metrics[metric] = {"value": value, "unit": definition["unit"]}
    if not metrics:
        raise ValueError("The reading has no available mapped tags.")
    return {"machine_id": config["machine_id"], "source": config["source"],
            "sample_id": sample_id, "measured_at": measured_at, "metrics": metrics}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ScadaClient:
    def __init__(self, base_url, key):
        self.base_url = base_url.rstrip("/")
        self.key = key
        # Send credentials only to the configured endpoint.
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path, body=None, headers=None):
        request = Request(self.base_url + path, data=body, headers=headers or {})
        with self.opener.open(request, timeout=5) as response:
            return json.load(response)

    def send(self, sample, retry_delay=1):
        body = json.dumps(sample, allow_nan=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-Ingestion-Key": self.key}
        for attempt in range(3):
            try:
                return self.request("/api/ingest", body, headers)
            except HTTPError as error:
                error.close()
                if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                    raise
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
            time.sleep(retry_delay * (attempt + 1))

    def register_demo(self, settings):
        login = json.dumps({"username": settings["SCADA_ADMIN_USERNAME"],
                            "password": settings["SCADA_ADMIN_PASSWORD"]}).encode("utf-8")
        token = self.request("/api/auth/login", login, {"Content-Type": "application/json"})["access_token"]
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        status = self.request("/api/admin/status", headers=headers)
        if status["mode"] != "simulation" or status["authentication"] != "local":
            raise ValueError("Demo registration requires local authentication and simulation mode.")
        try:
            self.request("/api/machines", json.dumps(DEMO_ASSET).encode("utf-8"), headers)
        except HTTPError as error:
            error.close()
            if error.code != 409:
                raise
            fleet = self.request("/api/fleet", headers=headers)
            if not any(all(machine.get(k) == v for k, v in DEMO_ASSET.items()) for machine in fleet["machines"]):
                raise ValueError("The demo machine ID is already used by a different machine.")


def publish(client, sample, condition):
    result = client.send(sample)
    outcome = result["status"]
    print(f"{sample['measured_at']} {sample['machine_id']} {condition}: {outcome}", flush=True)


def simulate(client, scenario, once):
    pump = PumpGenerator()
    # Four five-second samples sustain the alarm; 22 seconds lets telemetry go stale.
    if scenario == "exercise":
        for condition in ("normal", "high_temperature", "normal"):
            for _ in range(4):
                publish(client, pump.sample(condition), condition)
                time.sleep(5)
        print("Pausing readings for 22 seconds to demonstrate telemetry loss.", flush=True)
        time.sleep(22)
    condition = "high_temperature" if scenario == "high-temperature" else "normal"
    while True:
        publish(client, pump.sample(condition), condition)
        if once:
            return
        time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    demo = modes.add_parser("simulate", help="Send fictional readings to local SCADA")
    demo.add_argument("--settings", type=Path,
                      default=Path(__file__).resolve().parents[2] / ".local" / "demo-settings.json")
    demo.add_argument("--register", action="store_true", help="Add the dedicated local demo pump")
    demo.add_argument("--once", action="store_true")
    demo.add_argument("--scenario", choices=("normal", "high-temperature", "exercise"), default="normal")
    gateway = modes.add_parser("gateway", help="Publish mapped machine readings from JSON lines on stdin")
    gateway.add_argument("--mapping", type=Path, required=True)
    gateway.add_argument("--api", required=True, help="SCADA base URL (HTTPS for remote servers)")
    modes.add_parser("hosted-demo", help="Run the hosted demo against the co-located backend")
    args = parser.parse_args()

    try:
        if args.mode == "simulate":
            if args.once and args.scenario == "exercise":
                parser.error("--once cannot be combined with the exercise.")
            settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
            key = os.getenv("INGESTION_API_KEY") or settings["INGESTION_API_KEY"]
            client = ScadaClient(LOCAL_API, key)
            if args.register:
                client.register_demo(settings)
            simulate(client, args.scenario, args.once)
        elif args.mode == "hosted-demo":
            if os.getenv("HOSTED_PUMP_DEMO") != "true" or os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
                parser.error("The hosted pump demo requires HOSTED_PUMP_DEMO=true and simulation mode.")
            key = os.environ["INGESTION_API_KEY"]
            port = int(os.getenv("PORT", "8000"))
            run_hosted_demo(ScadaClient(f"http://127.0.0.1:{port}", key))
        else:
            url = urlsplit(args.api)
            if args.api.rstrip("/") != LOCAL_API and (
                    url.scheme != "https" or not url.hostname or url.username or url.password
                    or url.query or url.fragment or url.path not in ("", "/")):
                parser.error("--api must be an HTTPS origin or " + LOCAL_API)
            key = os.getenv("INGESTION_API_KEY")
            if not key:
                parser.error("Set INGESTION_API_KEY in the environment.")
            client = ScadaClient(args.api, key)
            mapping = validate_mapping(json.loads(args.mapping.read_text(encoding="utf-8-sig")))
            for line_number, line in enumerate(sys.stdin, 1):
                if not line.strip():
                    continue
                try:
                    sample = map_reading(mapping, json.loads(line))
                except ValueError as error:
                    raise ValueError(f"Invalid reading on line {line_number}: {error}") from None
                publish(client, sample, "gateway reading")
    except KeyboardInterrupt:
        return 0
    except HTTPError as error:
        print(f"SCADA returned HTTP {error.code}. Check the local settings, machine registration and mapping.", file=sys.stderr)
        error.close()
        return 1
    except (URLError, TimeoutError, ConnectionError):
        print("SCADA could not be reached. Check the API address and service status.", file=sys.stderr)
        return 1
    except (OSError, KeyError, ValueError) as error:
        print(f"Readings stopped: {error}", file=sys.stderr)
        return 1
    return 0


def run_hosted_demo(client):
    pump = PumpGenerator()
    while True:
        # Render can briefly overlap releases. Use the same time, ID and
        # values for every publisher within the same five-second interval.
        interval = int(time.time()) // 5
        pump.sequence = interval % 10000
        sample = pump.sample("normal")
        sample["sample_id"] = f"hosted-demo-{interval}"
        sample["measured_at"] = datetime.fromtimestamp(interval * 5, timezone.utc).isoformat()
        try:
            publish(client, sample, "normal")
        except HTTPError as error:
            error.close()
            print(f"Hosted pump demo received HTTP {error.code}; retrying on the next interval.", file=sys.stderr, flush=True)
        except (URLError, TimeoutError, ConnectionError):
            print("Waiting for the co-located SCADA API.", file=sys.stderr, flush=True)
        time.sleep(max(0.05, 5 - time.time() % 5))


if __name__ == "__main__":
    sys.exit(main())
