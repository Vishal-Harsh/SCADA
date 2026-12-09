"""Configuration-driven equipment profiles used by the fleet API."""

import json
import math
import os
import re
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(os.getenv("EQUIPMENT_CONFIG_FILE", Path(__file__).resolve().parent / "equipment_config.json"))


def get_equipment_configuration() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as config_file:
        configuration = json.load(config_file)
    profiles = configuration.get("profiles", {})
    machines = configuration.get("machines", [])
    if not profiles or not machines:
        raise ValueError("Equipment configuration must include profiles and machines.")
    metrics = configuration.get("metrics", {})
    for metric_id, definition in metrics.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", metric_id):
            raise ValueError("Metric identifiers must be letters, numbers, or underscores.")
        if not definition.get("label") or not definition.get("unit"):
            raise ValueError("Every metric needs a label and canonical unit.")
        if not all(math.isfinite(definition[k]) for k in ("minimum", "maximum", "simulation_value")) or definition["minimum"] >= definition["maximum"]:
            raise ValueError("Invalid metric range.")
    for profile in profiles.values():
        if not 1 <= profile["sample_interval_seconds"] < profile["stale_after_seconds"] <= 86400:
            raise ValueError("Sampling interval must be shorter than the stale-data timeout.")
        ids = set()
        if not profile["metrics"] or any(metric not in metrics for metric in profile["metrics"]):
            raise ValueError("Profile has an undefined metric.")
        for rule in profile["rules"]:
            if rule["id"] in ids or rule["metric"] not in metrics or rule["unit"] != metrics[rule["metric"]]["unit"]:
                raise ValueError("Rule IDs must be unique, with a configured metric and canonical unit.")
            ids.add(rule["id"])
            if rule["operator"] not in ("gt", "lt", "eq", "outside") or rule["severity"] not in ("WARNING", "CRITICAL"):
                raise ValueError("Invalid alarm operator or severity.")
            required = ("low", "high") if rule["operator"] == "outside" else ("threshold",)
            if any(not isinstance(rule.get(k), (float, int)) or not math.isfinite(rule[k]) for k in required):
                raise ValueError("Alarm thresholds must be finite numbers.")
            if any(not 0 <= rule.get(k, 0) <= 3600 for k in ("trigger_seconds", "recovery_seconds")):
                raise ValueError("Alarm durations must be between 0 and 3600 seconds.")
    ids = set()
    for machine in machines:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", machine["id"]) or machine["id"] in ids:
            raise ValueError("Machine IDs must be unique identifiers.")
        ids.add(machine["id"])
        if machine.get("profile") not in profiles:
            raise ValueError(f"Machine {machine.get('id')} uses an unknown equipment profile.")
        if not all(machine.get(k) for k in ("equipment_name", "location", "data_source")):
            raise ValueError("Machine identity, location, and data source must be specified.")
    return configuration


def get_machine_profile(machine_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    configuration = get_equipment_configuration()
    machine = next((item for item in configuration["machines"] if item["id"] == machine_id), None)
    if machine is None:
        return None
    return machine, configuration["profiles"][machine["profile"]]
