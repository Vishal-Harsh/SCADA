"""Exercise a running simulation through HTTP, without database or browser access."""
import argparse
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class SmokeCheck:
    def __init__(self, api, web, settings):
        self.api, self.web, self.settings = api.rstrip("/"), web, settings
        self.checks = []

    def request(self, path, token=None, body=None, expected=200):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.api + path, headers=headers, data=json.dumps(body).encode() if body is not None else None)
        try:
            with urlopen(request, timeout=10) as response:
                status, value = response.status, json.load(response)
        except HTTPError as error:
            status, value = error.code, json.load(error)
        if status != expected:
            raise RuntimeError(f"Unexpected HTTP status for {path.split('?')[0]}.")
        return value

    def login(self, role):
        prefix = f"SCADA_{role.upper()}_"
        username, password = self.settings.get(prefix + "USERNAME"), self.settings.get(prefix + "PASSWORD")
        if not username or not password:
            raise RuntimeError("All three local demo roles must be configured for this check.")
        return self.request("/api/auth/login", body={"username": username, "password": password})["access_token"]

    def wait(self, predicate, token, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            fleet = self.request("/api/fleet", token)
            value = predicate(fleet)
            if value:
                return value
            time.sleep(1)
        raise RuntimeError("A simulation transition did not arrive within its expected window.")

    def run(self, exercise):
        health = self.request("/health")
        if health["status"] != "ok":
            raise RuntimeError("Application readiness is degraded.")
        with urlopen(self.web, timeout=10) as response:
            if response.status != 200:
                raise RuntimeError("Frontend did not respond.")
        self.checks.append("API and frontend readiness")
        admin, operator, viewer = self.login("admin"), self.login("operator"), self.login("viewer")
        self.request("/api/fleet", expected=401)
        fleet = self.request("/api/fleet", viewer)
        if not fleet["machines"] or any(not machine.get("equipment_name") for machine in fleet["machines"]):
            raise RuntimeError("Fleet equipment identity is incomplete.")
        self.request("/api/admin/status", viewer, expected=403)
        self.request("/api/admin/status", operator, expected=403)
        self.request("/api/alarms/nonexistent/acknowledge", viewer, {}, expected=403)
        self.checks.append("Viewer/operator/admin access boundaries")
        if not exercise:
            return
        status = self.request("/api/admin/status", admin)
        machine = next((machine for machine in fleet["machines"] if machine["id"] == "MC_03"), None)
        if status["mode"] != "simulation" or not machine or machine["data_source"] != "simulator":
            raise RuntimeError("The alarm exercise requires the configured MC_03 simulator.")
        original = machine["simulation"]
        if original["paused"] or original["scenario"] != "normal" or machine["active_alarms"]:
            raise RuntimeError("MC_03 must already be reporting normally without active alarms before the exercise.")
        def change(paused=False, scenario="normal"):
            self.request("/api/machines/MC_03/simulation", admin, {"paused": paused, "scenario": scenario})
        try:
            change(scenario="high_temperature")
            alarm = self.wait(lambda fleet: next((alarm for alarm in fleet["alarms"] if alarm["machine_id"] == "MC_03" and alarm["metric"] == "Temperature" and alarm["status"] == "ACTIVE"), None), admin)
            self.request(f"/api/alarms/{alarm['id']}/acknowledge", operator, {})
            change()
            self.wait(lambda fleet: next((event for event in fleet["alarms"] if event["id"] == alarm["id"] and event["status"] == "CLEARED" and event["acknowledged_by"]), None), admin)
            transitions = self.request(f"/api/alarms/{alarm['id']}/history", viewer)
            if not {"RAISED", "ACKNOWLEDGED", "CLEARED"}.issubset({event["kind"] for event in transitions}):
                raise RuntimeError("Alarm transition history is incomplete.")
            self.checks.append("Alarm raise, operator acknowledgement, recovery and saved history")
            change(paused=True)
            self.wait(lambda fleet: next((asset for asset in fleet["machines"] if asset["id"] == "MC_03" and asset["freshness"] == "stale"), None), admin)
            paused_fleet = self.request("/api/fleet", admin)
            if any(asset["freshness"] != "reporting" for asset in paused_fleet["machines"] if asset["data_source"] == "simulator" and asset["id"] != "MC_03"):
                raise RuntimeError("Pausing one simulator affected another machine's readings.")
            # Freshness is calculated at request time; the independent worker
            # persists its alarm on the next tick. Wait for that durable event.
            telemetry = self.wait(lambda fleet: next((event for event in fleet["alarms"] if event["machine_id"] == "MC_03" and event["metric"] == "Telemetry" and event["status"] != "CLEARED"), None), admin)
            change()
            self.wait(lambda fleet: next((event for event in fleet["alarms"] if event["id"] == telemetry["id"] and event["status"] == "CLEARED"), None), admin)
            self.checks.append("Per-machine stale detection and recovery")
        finally:
            change(paused=original["paused"], scenario=original["scenario"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--web", default="http://127.0.0.1:3000")
    parser.add_argument("--settings", type=Path, help="Ignored local demo settings JSON. Never printed.")
    parser.add_argument("--exercise-alarms", action="store_true", help="Changes the MC_03 simulator only; restores its initial controls on exit.")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    settings = dict(os.environ)
    if args.settings:
        settings.update(json.loads(args.settings.read_text(encoding="utf-8-sig")))
    check = SmokeCheck(args.api, args.web, settings)
    try:
        check.run(args.exercise_alarms)
        report = {"passed": True, "checks": check.checks}
        code = 0
    except Exception:
        report = {"passed": False, "checks": check.checks, "message": "HTTP verification failed. Check readiness, local demo account configuration and simulation state. Credentials and payloads are omitted from this report."}
        code = 1
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
