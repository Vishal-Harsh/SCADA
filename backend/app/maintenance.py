"""Backup and isolated restore drills for the local operator or hosting scheduler."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from sqlalchemy import inspect

from app import storage as db
from app.backup import TABLES, export_backup, restore_backup, save_snapshot, validate_backup
from app.deployment import load_environment_file
from app.telemetry import TelemetryService


def restore_drill(document, configuration=None):
    # Always opens a fresh temporary database, never DATABASE_URL or live data.
    with tempfile.TemporaryDirectory(prefix="equipment-restore-drill-") as temporary:
        engine = db.database_engine(f"sqlite:///{Path(temporary).as_posix()}/drill.sqlite3")
        service = TelemetryService(engine, configuration=configuration)
        previous_directory = os.environ.get("OPERATIONAL_BACKUP_DIR")
        os.environ["OPERATIONAL_BACKUP_DIR"] = str(Path(temporary) / "snapshots")
        try:
            payload = validate_backup(service, document)
            restore_backup(service, document)
            restored = export_backup(service)["payload"]["tables"]
            for table in TABLES:
                key_names = [column.name for column in table.primary_key]
                before = {tuple(row[key] for key in key_names): row for row in payload["tables"][table.name]}
                after = {tuple(row[key] for key in key_names): row for row in restored[table.name]}
                if before != after:
                    raise ValueError(f"Restore verification differs in {table.name}.")
            return {"restored_and_compared": True, "tables_verified": len(TABLES), "row_counts": {table.name: len(restored[table.name]) for table in TABLES}}
        finally:
            engine.dispose()
            if previous_directory is None:
                os.environ.pop("OPERATIONAL_BACKUP_DIR", None)
            else:
                os.environ["OPERATIONAL_BACKUP_DIR"] = previous_directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup", help="Write a full operational snapshot; never sends it anywhere.")
    backup.add_argument("--directory", type=Path, required=True)
    backup.add_argument("--verify", action="store_true", help="Restore the result into a temporary database and compare every table.")
    backup.add_argument("--local-demo", action="store_true", help="Explicitly select the default local SQLite demo; never use for a deployed database.")
    verify = commands.add_parser("verify-backup", help="Restore a trusted backup into an isolated temporary database.")
    verify.add_argument("file", type=Path)
    args = parser.parse_args()
    os.environ.update(load_environment_file(args.env_file))
    try:
        if args.command == "verify-backup":
            result = restore_drill(json.loads(args.file.read_text(encoding="utf-8-sig")))
        else:
            url = os.getenv("DATABASE_URL")
            if not url and (not args.local_demo or os.getenv("APP_ENV") == "production"):
                raise ValueError("Specify DATABASE_URL or explicitly choose the local demo.")
            engine = db.database_engine()
            try:
                if not {table.name for table in TABLES}.issubset(set(inspect(engine).get_table_names())):
                    raise ValueError("Target is not an initialized equipment database.")
                service = TelemetryService(engine, initialize=False)
                document = export_backup(service)
                path = save_snapshot(service, document=document, directory=args.directory)
                result = {"backup_file": str(path.resolve()), "sha256": document["sha256"]}
                if args.verify:
                    result["verification"] = restore_drill(document, configuration=service.configuration)
            finally:
                engine.dispose()
        print(json.dumps(result, indent=2))
        return 0
    except Exception:
        # Connection URLs and application payloads must not leak into scheduler logs.
        print(json.dumps({"ok": False, "message": "Maintenance failed. Set DATABASE_URL for the deployed database, or --local-demo only for the local demo. Verify initialized tables, matching profiles, trusted backup and destination permissions."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
