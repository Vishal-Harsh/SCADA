"""Configuration-driven equipment profiles used by the fleet API."""

import json
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).resolve().parent / "equipment_config.json"


def get_equipment_configuration() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as config_file:
        configuration = json.load(config_file)
    profiles = configuration.get("profiles", {})
    machines = configuration.get("machines", [])
    if not profiles or not machines:
        raise ValueError("Equipment configuration must include profiles and machines.")
    for machine in machines:
        if machine.get("profile") not in profiles:
            raise ValueError(f"Machine {machine.get('id')} uses an unknown equipment profile.")
    return configuration


def get_machine_profile(machine_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    configuration = get_equipment_configuration()
    machine = next((item for item in configuration["machines"] if item["id"] == machine_id), None)
    if machine is None:
        return None
    return machine, configuration["profiles"][machine["profile"]]
