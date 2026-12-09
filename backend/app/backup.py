"""Portable full-state backups, validated and restored in one transaction."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path

from sqlalchemy import select
from app import storage as db
from app.telemetry import timestamp

TABLES = [db.assets, db.samples, db.readings, db.latest, db.rules, db.alarms,
          db.transitions, db.outbox, db.controls, db.rejections]


def export_backup(service):
    with service.transaction() as connection:
        payload = {"version": 1, "created_at": timestamp(service.clock()),
                   "configuration": service.configuration,
                   "tables": {table.name: [dict(r) for r in connection.execute(select(table)).mappings()] for table in TABLES}}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return {"sha256": digest, "payload": payload}


def save_snapshot(service):
    directory = Path(os.getenv("OPERATIONAL_BACKUP_DIR", Path(__file__).resolve().parent / "data" / "operational-backups"))
    directory.mkdir(parents=True, exist_ok=True)
    document = export_backup(service)
    name = f"equipment-{service.clock().strftime('%Y%m%dT%H%M%S%fZ')}.json"
    path = directory / name
    temporary = directory / (name + ".tmp")
    temporary.write_text(json.dumps(document, allow_nan=False), encoding="utf8")
    os.replace(temporary, path)
    for old in sorted(directory.glob("equipment-*.json"), reverse=True)[14:]:
        old.unlink()
    return path


def restore_backup(service, document):
    payload = document.get("payload", {})
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if digest != document.get("sha256") or payload.get("version") != 1:
        raise ValueError("Backup checksum or format is invalid.")
    for key in ("profiles", "metrics"):
        if payload.get("configuration", {}).get(key) != service.configuration[key]:
            raise ValueError("Backup equipment profiles differ from the configured profiles. Review the configuration before restoring.")
    tables = payload.get("tables", {})
    if set(tables) != {table.name for table in TABLES}:
        raise ValueError("Backup does not contain the complete operational state.")
    if not tables[db.assets.name] or sum(len(rows) for rows in tables.values()) > 1_000_000:
        raise ValueError("Backup is empty or exceeds the supported row count.")
    for table in TABLES:
        for row in tables[table.name]:
            if set(row) != set(table.c.keys()):
                raise ValueError(f"Backup columns are invalid in {table.name}.")
            for column in table.c:
                value = row[column.name]
                if value is None:
                    if not column.nullable and not column.primary_key:
                        raise ValueError("Backup contains missing required values.")
                    continue
                if column.name.endswith("_at") or column.name in ("pending_since", "recovering_since", "next_attempt_at"):
                    parsed = datetime.fromisoformat(value)
                    if not parsed.tzinfo:
                        raise ValueError("Backup timestamps must include a timezone.")
    known = {row["id"]: row["configuration"] for row in tables[db.assets.name]}
    for asset in known.values():
        if asset.get("profile") not in service.configuration["profiles"]:
            raise ValueError("Backup contains an unknown equipment profile.")
    for name in (db.samples.name, db.readings.name, db.latest.name, db.rules.name, db.controls.name):
        if any(row["machine_id"] not in known for row in tables[name]):
            raise ValueError("Backup contains readings or state for an unknown asset.")
    for name in (db.readings.name, db.latest.name):
        for row in tables[name]:
            definition = service.configuration["metrics"].get(row["metric"])
            if not definition or row["unit"] != definition["unit"]:
                raise ValueError("Backup has an unknown metric or incompatible unit.")
    # A verified snapshot is saved before any replacement.
    snapshot = save_snapshot(service)
    with service.transaction() as connection:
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
