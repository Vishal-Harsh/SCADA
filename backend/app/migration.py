"""Import the old fixed-column database without modifying or deleting it."""
from datetime import datetime
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from zoneinfo import ZoneInfo
import os

from sqlalchemy import select
from app import storage as db
from app.telemetry import timestamp


def import_legacy(service, path):
    path = Path(path)
    if not path.is_file():
        return {"readings": 0, "alarms": 0}
    marker = "legacy_import_v1"
    with service.engine.connect() as connection:
        if connection.execute(select(db.state).where(db.state.c.key == marker)).first():
            return {"already_imported": True}
    legacy_timezone = ZoneInfo(os.getenv("LEGACY_TIMEZONE", "Asia/Kolkata"))

    def legacy_time(value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return timestamp(parsed if parsed.tzinfo else parsed.replace(tzinfo=legacy_timezone))

    reading_count = alarm_count = 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        with service.transaction() as connection:
            # PostgreSQL import shares the schema migration advisory lock.
            if service.engine.dialect.name == "postgresql":
                from sqlalchemy import text
                connection.execute(text("SELECT pg_advisory_xact_lock(7081241)"))
            if connection.execute(select(db.state).where(db.state.c.key == marker)).first():
                return {"already_imported": True}
            assigned = {r["id"]: r["configuration"] for r in connection.execute(select(db.assets)).mappings()}
            exists = source.execute("SELECT 1 FROM sqlite_master WHERE name='sensor_readings'").fetchone()
            if exists:
                rows = source.execute("SELECT * FROM sensor_readings ORDER BY id")
                while batch := rows.fetchmany(1000):
                    sample_rows, metric_rows = [], []
                    for raw in batch:
                        row = dict(raw)
                        machine_id = row["Machine"]
                        # Keep unconfigured legacy assets visible and identifiable.
                        if machine_id not in assigned:
                            asset = {"id": machine_id, "name": machine_id, "profile": "pump", "equipment_name": "Legacy equipment — profile requires review", "location": "Unspecified legacy location", "service": "Unspecified", "manufacturer": "Unspecified", "model": "Unspecified", "data_source": "legacy"}
                            service._insert_asset(connection, asset)
                            assigned[machine_id] = asset
                        measured = legacy_time(row["Time"])
                        key = hashlib.sha256(f"legacy:{row['id']}".encode()).hexdigest()
                        sample_rows.append(dict(id=key, source="legacy", sample_id=str(row["id"]), machine_id=machine_id, measured_at=measured, received_at=measured, fingerprint=hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()))
                        profile = service.configuration["profiles"][assigned[machine_id]["profile"]]
                        for metric in set(profile["metrics"]) | {r["metric"] for r in profile["rules"]}:
                            if metric in row:
                                metric_rows.append(dict(sample_key=key, machine_id=machine_id, metric=metric, value=float(row[metric]), unit=service.configuration["metrics"][metric]["unit"], measured_at=measured, received_at=measured))
                    if sample_rows:
                        connection.execute(db.samples.insert(), sample_rows)
                    if metric_rows:
                        connection.execute(db.readings.insert(), metric_rows)
                    reading_count += len(metric_rows)
            if source.execute("SELECT 1 FROM sqlite_master WHERE name='alarm_events'").fetchone():
                for raw in source.execute("SELECT * FROM alarm_events ORDER BY id"):
                    row = dict(raw)
                    alarm_id = uuid.uuid5(uuid.NAMESPACE_URL, f"equipment-legacy-alarm:{row['id']}").hex
                    raised = legacy_time(row["raised_at"])
                    connection.execute(db.alarms.insert().values(id=alarm_id, machine_id=row["machine"], rule_id=f"legacy-{row['id']}", metric=row["parameter"], severity=row["severity"], message=f"Legacy event: {row['message']}", value=row["value"], unit="", raised_at=raised, updated_at=legacy_time(row["updated_at"]), acknowledged_at=legacy_time(row["acknowledged_at"]) if row["acknowledged_at"] else None, acknowledged_by=row["acknowledged_by"], cleared_at=legacy_time(row["cleared_at"]) if row["cleared_at"] else None))
                    connection.execute(db.transitions.insert().values(id=uuid.uuid4().hex, alarm_id=alarm_id, kind="IMPORTED", occurred_at=timestamp(service.clock()), actor="migration", details=json.dumps(row)))
                    alarm_count += 1
            connection.execute(db.state.insert().values(key=marker, value=json.dumps({"readings": reading_count, "alarms": alarm_count, "source": path.name, "naive_timestamp_timezone": str(legacy_timezone)})))
    return {"readings": reading_count, "alarms": alarm_count}


if __name__ == "__main__":
    import argparse
    from app.telemetry import TelemetryService
    parser = argparse.ArgumentParser(description="Import existing SQLite readings and alarm history into DATABASE_URL. Source is read-only.")
    parser.add_argument("source", type=Path)
    arguments = parser.parse_args()
    print(import_legacy(TelemetryService(), arguments.source))
