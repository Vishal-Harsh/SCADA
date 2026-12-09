"""Portable full-state backups, validated and restored in one transaction."""
from datetime import datetime
from contextlib import nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import uuid

from sqlalchemy import select
from app import storage as db
from app.telemetry import timestamp

TABLES = [db.assets, db.samples, db.readings, db.latest, db.rules, db.alarms,
          db.transitions, db.outbox, db.controls, db.rejections]


def export_backup(service, connection=None):
    with (service.read_transaction() if connection is None else nullcontext(connection)) as connection:
        payload = {"version": 1, "created_at": timestamp(service.clock()),
                   "configuration": service.configuration,
                   "tables": {table.name: [dict(r) for r in connection.execute(select(table)).mappings()] for table in TABLES}}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return {"sha256": digest, "payload": payload}


def save_snapshot(service, document=None, directory=None):
    directory = Path(directory or os.getenv("OPERATIONAL_BACKUP_DIR", Path(__file__).resolve().parent / "data" / "operational-backups"))
    directory.mkdir(parents=True, exist_ok=True)
    document = export_backup(service) if document is None else document
    name = f"equipment-{service.clock().strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}.json"
    path = directory / name
    temporary = directory / (name + ".tmp")
    temporary.write_text(json.dumps(document, allow_nan=False), encoding="utf8")
    os.replace(temporary, path)
    for old in sorted(directory.glob("equipment-*.json"), reverse=True)[14:]:
        old.unlink()
    return path


def validate_backup(service, document):
    if not isinstance(document, dict):
        raise ValueError("Choose an equipment JSON backup.")
    payload = document.get("payload", {})
    if not isinstance(payload, dict):
        raise ValueError("Backup payload must be an object.")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if digest != document.get("sha256") or payload.get("version") != 1:
        raise ValueError("Backup checksum or format is invalid.")
    for key in ("profiles", "metrics"):
        if payload.get("configuration", {}).get(key) != service.configuration[key]:
            raise ValueError("Backup equipment profiles differ from the configured profiles. Review the configuration before restoring.")
    tables = payload.get("tables", {})
    if not isinstance(tables, dict) or set(tables) != {table.name for table in TABLES}:
        raise ValueError("Backup does not contain the complete operational state.")
    if not all(isinstance(rows, list) for rows in tables.values()):
        raise ValueError("Backup tables must contain row lists.")
    if not tables[db.assets.name] or sum(len(rows) for rows in tables.values()) > 1_000_000:
        raise ValueError("Backup is empty or exceeds the supported row count.")
    for table in TABLES:
        primary_keys = set()
        for row in tables[table.name]:
            if not isinstance(row, dict) or set(row) != set(table.c.keys()):
                raise ValueError(f"Backup columns are invalid in {table.name}.")
            for column in table.c:
                value = row[column.name]
                if value is None:
                    if not column.nullable or column.primary_key:
                        raise ValueError("Backup contains missing required values.")
                    continue
                expected = column.type.python_type
                if expected is float:
                    valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
                elif expected is dict:
                    valid = isinstance(value, dict)
                else:
                    valid = type(value) is expected
                if not valid or (isinstance(value, str) and getattr(column.type, "length", None) and len(value) > column.type.length):
                    raise ValueError(f"Backup contains an invalid value in {table.name}.{column.name}.")
                if column.name.endswith("_at") or column.name in ("pending_since", "recovering_since", "next_attempt_at"):
                    parsed = datetime.fromisoformat(value)
                    if not parsed.tzinfo:
                        raise ValueError("Backup timestamps must include a timezone.")
            key = tuple(row[column.name] for column in table.primary_key)
            if key in primary_keys:
                raise ValueError(f"Backup contains duplicate rows in {table.name}.")
            primary_keys.add(key)
    known = {row["id"]: row["configuration"] for row in tables[db.assets.name]}
    for machine_id, asset in known.items():
        if asset.get("id") != machine_id or asset.get("profile") not in service.configuration["profiles"] or not all(asset.get(key) for key in ("equipment_name", "location", "data_source")):
            raise ValueError("Backup contains an unknown equipment profile.")
    for name in (db.samples.name, db.readings.name, db.latest.name, db.rules.name, db.controls.name):
        if any(row["machine_id"] not in known for row in tables[name]):
            raise ValueError("Backup contains readings or state for an unknown asset.")
    for name in (db.readings.name, db.latest.name):
        for row in tables[name]:
            definition = service.configuration["metrics"].get(row["metric"])
            if not definition or row["unit"] != definition["unit"]:
                raise ValueError("Backup has an unknown metric or incompatible unit.")
            profile = service.configuration["profiles"][known[row["machine_id"]]["profile"]]
            if row["metric"] not in set(profile["metrics"]) | {rule["metric"] for rule in profile["rules"]}:
                raise ValueError("Backup metric does not belong to the equipment profile.")
    saved_samples = {row["id"]: row for row in tables[db.samples.name]}
    source_ids = set()
    for row in saved_samples.values():
        key = (row["source"], row["machine_id"], row["sample_id"])
        if key in source_ids:
            raise ValueError("Backup contains duplicate source sample IDs.")
        source_ids.add(key)
    for row in tables[db.readings.name]:
        sample = saved_samples.get(row["sample_key"])
        if not sample or any(row[key] != sample[key] for key in ("machine_id", "measured_at", "received_at")):
            raise ValueError("Backup contains a reading without its matching sample.")
    alarms = {row["id"]: row for row in tables[db.alarms.name]}
    active = set()
    for row in alarms.values():
        if row["severity"] not in ("WARNING", "CRITICAL"):
            raise ValueError("Backup has an invalid alarm severity.")
        if not row["rule_id"].startswith("legacy-"):
            if row["machine_id"] not in known:
                raise ValueError("Backup has an alarm for unknown equipment.")
            if not row["cleared_at"]:
                key = (row["machine_id"], row["rule_id"])
                if key in active:
                    raise ValueError("Backup contains duplicate active incidents.")
                active.add(key)
        if bool(row["acknowledged_by"]) != bool(row["acknowledged_at"]):
            raise ValueError("Backup acknowledgement is incomplete.")
    transitions = {row["id"]: row for row in tables[db.transitions.name]}
    if any(row["alarm_id"] not in alarms and row["alarm_id"] not in ("configuration", "simulation") for row in transitions.values()):
        raise ValueError("Backup contains event history without its alarm.")
    for row in tables[db.outbox.name]:
        if row["id"] not in transitions or row["attempts"] < 0 or row["payload"].get("id") != row["id"]:
            raise ValueError("Backup contains an invalid notification event.")
    if {row["machine_id"] for row in tables[db.controls.name]} != set(known):
        raise ValueError("Backup must include controls for every configured asset.")
    for row in tables[db.controls.name]:
        if row["scenario"] not in ("normal", "high_temperature") or row["sequence"] < 0:
            raise ValueError("Backup contains invalid simulation state.")
        sequence_values = [int(sample["sample_id"][4:]) for sample in saved_samples.values() if sample["source"] == "simulator" and sample["machine_id"] == row["machine_id"] and sample["sample_id"].startswith("sim-") and sample["sample_id"][4:].isdigit()]
        if sequence_values and row["sequence"] < max(sequence_values):
            raise ValueError("Backup simulator sequence is behind its saved samples.")
    return payload


def restore_backup(service, document):
    payload = validate_backup(service, document)
    tables = payload["tables"]
    # Serialize restoration against all application writes. The snapshot is
    # captured under that same lock, so a concurrent reading cannot be lost
    # between the snapshot and the replacement.
    with service.transaction(exclusive=True) as connection:
        snapshot = save_snapshot(service, export_backup(service, connection))
        for table in reversed(TABLES):
            connection.execute(table.delete())
        for table in TABLES:
            rows = tables[table.name]
            for offset in range(0, len(rows), 1000):
                connection.execute(table.insert(), rows[offset:offset + 1000])
        if service.engine.dialect.name == "postgresql":
            from sqlalchemy import text
            # Imported explicit IDs must not collide with later auto-generated IDs.
            connection.execute(text("SELECT setval(pg_get_serial_sequence('metric_readings','id'), COALESCE((SELECT MAX(id) FROM metric_readings), 1), EXISTS(SELECT 1 FROM metric_readings))"))
    return {"message": "Operational state restored. Readings, alarms and acknowledgements were retained.", "previous_state_snapshot": snapshot.name}
