"""Definitions and alarm rules for measurements configured on one machine."""

import hashlib
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator


MeasurementKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
SensorTag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Limit = Annotated[FiniteFloat, Field(ge=-1e9, le=1e9)]


class AlarmLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    direction: Literal["above", "below"]
    warning: Limit | None = None
    critical: Limit | None = None
    trigger_seconds: int = Field(default=0, ge=0, le=3600)
    recovery_seconds: int = Field(default=0, ge=0, le=3600)
    clear_margin: FiniteFloat = Field(default=0, ge=0, le=1e9)

    @model_validator(mode="after")
    def check_limits(self):
        if self.warning is None and self.critical is None:
            raise ValueError("Enter a warning or critical threshold.")
        if self.warning is not None and self.critical is not None:
            ordered = self.warning < self.critical if self.direction == "above" else self.warning > self.critical
            if not ordered:
                raise ValueError("The critical limit must be farther from normal than the warning limit.")
        return self


class MachineMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    key: MeasurementKey
    label: Label
    unit: Unit
    sensor_tag: SensorTag | None = None
    alarm: AlarmLimits | None = None


class MonitoringConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    measurements: list[MachineMeasurement] = Field(min_length=1, max_length=20)
    sample_interval_seconds: int = Field(default=5, ge=1, le=3600)
    stale_after_seconds: int = Field(default=20, ge=2, le=86400)

    @model_validator(mode="after")
    def check_configuration(self):
        keys = [measurement.key.lower() for measurement in self.measurements]
        if len(keys) != len(set(keys)):
            raise ValueError("Measurement keys must be unique within this machine.")
        if self.stale_after_seconds <= self.sample_interval_seconds:
            raise ValueError("The stale timeout must be longer than the reading interval.")
        if any(measurement.unit.lower() == "boolean" for measurement in self.measurements):
            raise ValueError("Custom measurements use numeric units. Use a unit such as count for numeric states.")
        return self


def monitoring_audit_key(machine_id):
    return "monitoring:" + hashlib.sha256(machine_id.encode()).hexdigest()[:48]


def resolve_monitoring(configuration, asset):
    if "monitoring" not in asset:
        return configuration["profiles"][asset["profile"]], configuration["metrics"]

    monitoring = asset["monitoring"]
    definitions = {}
    rules = []
    for measurement in monitoring["measurements"]:
        key, label, unit = measurement["key"], measurement["label"], measurement["unit"]
        definitions[key] = {
            "label": label, "unit": unit, "minimum": -1e12, "maximum": 1e12, "decimals": 3,
        }
        limits = measurement["alarm"]
        if limits is None:
            continue
        high = limits["direction"] == "above"
        for severity in ("warning", "critical"):
            threshold = limits[severity]
            if threshold is not None:
                rules.append({
                    "id": f"{key}-{severity}",
                    "metric": key,
                    "severity": severity.upper(),
                    "unit": unit,
                    "operator": "gt" if high else "lt",
                    "threshold": threshold,
                    "recovery_threshold": threshold - limits["clear_margin"] if high else threshold + limits["clear_margin"],
                    "trigger_seconds": limits["trigger_seconds"],
                    "recovery_seconds": limits["recovery_seconds"],
                    "message": f"{label} is {limits['direction']} {threshold:g} {unit}.",
                })
    profile = {
        "label": "Custom",
        "description": "Machine with configured measurements",
        "metrics": list(definitions),
        "rules": rules,
        "sample_interval_seconds": monitoring["sample_interval_seconds"],
        "stale_after_seconds": monitoring["stale_after_seconds"],
    }
    return profile, definitions


def valid_simulation_scenario(asset, scenario):
    if scenario == "normal":
        return True
    if not asset.get("monitoring"):
        return scenario == "high_temperature"
    if not re.fullmatch(r"threshold-(?:[0-9]|1[0-9])", scenario):
        return False
    index = int(scenario.split("-")[1])
    measurements = asset["monitoring"]["measurements"]
    return index < len(measurements) and measurements[index]["alarm"] is not None


def simulated_measurements(asset, scenario):
    result = {}
    for index, measurement in enumerate(asset["monitoring"]["measurements"]):
        limits = measurement["alarm"]
        value = 0.0
        if limits is not None:
            thresholds = [limits[key] for key in ("warning", "critical") if limits[key] is not None]
            sign = 1 if limits["direction"] == "above" else -1
            if scenario == f"threshold-{index}":
                threshold = thresholds[-1]
                value = threshold + sign * max(1, abs(threshold) * 0.05)
            else:
                threshold = thresholds[0]
                value = threshold - sign * (limits["clear_margin"] + max(1, abs(threshold) * 0.05))
        result[measurement["key"]] = {"value": value, "unit": measurement["unit"]}
    return result
