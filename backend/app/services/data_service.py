import os
import re
import sqlite3
import threading
import time
import logging
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Dict, Any
import numpy as np
import pandas as pd
from app.equipment import get_equipment_configuration

# Dynamically calculate path to the data folder
APP_DIR = Path(__file__).resolve().parents[1]
DATA_FILE = Path(os.getenv("SCADA_DATA_FILE", APP_DIR / "data" / "sensor_data.csv"))
DATABASE_FILE = Path(os.getenv("SCADA_DB_FILE", DATA_FILE.with_name("pump_monitor.sqlite3")))
BACKUP_DIR = Path(os.getenv("SCADA_BACKUP_DIR", DATABASE_FILE.parent / "backups"))
BACKUP_RETENTION_COUNT = max(1, int(os.getenv("SCADA_BACKUP_RETENTION_COUNT", "14")))
SENSOR_COLUMNS = ["Time", "Machine", "Temperature", "Pressure", "Vibration", "Voltage", "Current", "Fault"]
BACKUP_NAME_PATTERN = re.compile(r"^pump-monitor-\d{8}T\d{12}Z\.sqlite3$")
logger = logging.getLogger("pump_monitor.storage")

class SCADADataService:
    def __init__(self, filepath: str | Path = DATA_FILE, db_path: str | Path = DATABASE_FILE):
        self.filepath = Path(filepath)
        self.db_path = Path(db_path)
        self._df = None
        self._write_lock = threading.RLock()
        self.feed_paused = False
        self.last_data_received_at: datetime | None = None
        self._last_current_readings: List[Dict[str, Any]] = []
        self._load_data()

    def _create_table(self, connection: sqlite3.Connection):
        connection.execute("""
            CREATE TABLE IF NOT EXISTS sensor_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                Time TEXT NOT NULL,
                Machine TEXT NOT NULL,
                Temperature REAL NOT NULL,
                Pressure REAL NOT NULL,
                Vibration REAL NOT NULL,
                Voltage REAL NOT NULL,
                Current REAL NOT NULL,
                Fault INTEGER NOT NULL
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_sensor_machine_time ON sensor_readings (Machine, Time)")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS alarm_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                machine TEXT NOT NULL,
                parameter TEXT NOT NULL,
                value REAL NOT NULL,
                threshold REAL NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                raised_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                acknowledged_at TEXT,
                acknowledged_by TEXT,
                cleared_at TEXT,
                simulated INTEGER NOT NULL DEFAULT 0
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_alarm_events_history ON alarm_events (raised_at DESC)")
        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_alarm_events_active
            ON alarm_events (machine, parameter) WHERE cleared_at IS NULL
        """)
        connection.execute("CREATE TABLE IF NOT EXISTS app_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        
    def _load_data(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        try:
            stored_data = self._read_stored_data(seed_if_empty=True)
        except sqlite3.Error:
            logger.exception("database_read_failed; attempting recovery from local snapshots")
            if not self._recover_from_local_snapshot():
                raise RuntimeError(
                    "The SQLite database is damaged and no valid local snapshot was found. "
                    "Restore the pump_data volume from an off-site backup and restart."
                )
            stored_data = self._read_stored_data(seed_if_empty=False)
        self._df = stored_data if not stored_data.empty else None

    def _read_stored_data(self, seed_if_empty: bool) -> pd.DataFrame:
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                self._create_table(connection)
                row_count = connection.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0]
                if seed_if_empty and row_count == 0 and self.filepath.exists():
                    seed_data = pd.read_csv(self.filepath)
                    if not seed_data.empty:
                        self._replace_rows(connection, seed_data)
                if os.getenv("TELEMETRY_MODE", "simulation") == "simulation":
                    migration = connection.execute(
                        "SELECT value FROM app_metadata WHERE key='fleet_profiles_v1'"
                    ).fetchone()
                    if migration is None and self.filepath.exists():
                        configuration = get_equipment_configuration()
                        configured_ids = {machine["id"] for machine in configuration["machines"]}
                        stored_ids = {row[0] for row in connection.execute("SELECT DISTINCT Machine FROM sensor_readings")}
                        missing_ids = configured_ids - stored_ids
                        if missing_ids:
                            sample_data = pd.read_csv(self.filepath)
                            additional_rows = sample_data[sample_data["Machine"].isin(missing_ids)]
                            if not additional_rows.empty:
                                self._append_rows(connection, additional_rows)
                        connection.execute("INSERT INTO app_metadata (key, value) VALUES ('fleet_profiles_v1', 'complete')")
                    timeline_migration = connection.execute(
                        "SELECT value FROM app_metadata WHERE key='fleet_timeline_v2'"
                    ).fetchone()
                    if timeline_migration is None and self.filepath.exists():
                        configuration = get_equipment_configuration()
                        configured_ids = {machine["id"] for machine in configuration["machines"]}
                        sample_data = pd.read_csv(self.filepath)
                        sample_data = sample_data[sample_data["Machine"].isin(configured_ids)]
                        stored_pairs = {
                            (str(row[0]), str(row[1]))
                            for row in connection.execute("SELECT Time, Machine FROM sensor_readings")
                        }
                        missing_rows = sample_data[
                            [
                                (str(timestamp), str(machine)) not in stored_pairs
                                for timestamp, machine in sample_data[["Time", "Machine"]].itertuples(index=False, name=None)
                            ]
                        ]
                        if not missing_rows.empty:
                            self._append_rows(connection, missing_rows)
                        connection.execute("INSERT INTO app_metadata (key, value) VALUES ('fleet_timeline_v2', 'complete')")
                return pd.read_sql_query(
                    f"SELECT {', '.join(SENSOR_COLUMNS)} FROM sensor_readings ORDER BY id",
                    connection,
                )

    def _recover_from_local_snapshot(self) -> bool:
        for backup in self.list_backups():
            snapshot = self.get_backup_path(backup["filename"])
            if snapshot is None:
                continue
            temporary = self.db_path.with_name(f".{self.db_path.name}.recovery.tmp")
            temporary.unlink(missing_ok=True)
            try:
                uri = f"file:{snapshot.resolve().as_posix()}?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as source:
                    integrity = source.execute("PRAGMA quick_check").fetchone()
                    columns = {row[1] for row in source.execute("PRAGMA table_info(sensor_readings)")}
                    if not integrity or integrity[0] != "ok" or not (set(SENSOR_COLUMNS) | {"id"}).issubset(columns):
                        continue
                    with closing(sqlite3.connect(temporary)) as target:
                        source.backup(target)
                        target.commit()
                        restored_integrity = target.execute("PRAGMA quick_check").fetchone()
                        if not restored_integrity or restored_integrity[0] != "ok":
                            continue
                os.replace(temporary, self.db_path)
                logger.warning("database_recovered_from_snapshot filename=%s", backup["filename"])
                return True
            except sqlite3.Error:
                logger.exception("snapshot_recovery_failed filename=%s", backup["filename"])
            finally:
                temporary.unlink(missing_ok=True)
        return False

    def _replace_rows(self, connection: sqlite3.Connection, dataframe: pd.DataFrame):
        clean_data = dataframe[SENSOR_COLUMNS].copy()
        records = [
            (str(row[0]), str(row[1]), *(float(value) for value in row[2:7]), int(row[7]))
            for row in clean_data.itertuples(index=False, name=None)
        ]
        connection.execute("DELETE FROM sensor_readings")
        connection.executemany(
            """INSERT INTO sensor_readings
            (Time, Machine, Temperature, Pressure, Vibration, Voltage, Current, Fault)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            records,
        )

    @staticmethod
    def _append_rows(connection: sqlite3.Connection, dataframe: pd.DataFrame):
        clean_data = dataframe[SENSOR_COLUMNS].copy()
        records = [
            (str(row[0]), str(row[1]), *(float(value) for value in row[2:7]), int(row[7]))
            for row in clean_data.itertuples(index=False, name=None)
        ]
        connection.executemany(
            "INSERT INTO sensor_readings (Time, Machine, Temperature, Pressure, Vibration, Voltage, Current, Fault) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            records,
        )

    def replace_dataset(self, dataframe: pd.DataFrame):
        """Replace all stored readings in one SQLite transaction."""
        if dataframe.empty:
            raise ValueError("The dataset must contain at least one reading.")
        with self._write_lock:
            previous_data = self._df.copy() if self._df is not None else None
            replacement_data = dataframe[SENSOR_COLUMNS].copy()
            self.create_backup()
            self._persist_dataset(dataframe)
            self._df = replacement_data
            try:
                self.create_backup()
            except Exception:
                logger.exception("post_write_backup_failed; reverting dataset replacement")
                if previous_data is not None:
                    try:
                        self._persist_dataset(previous_data)
                        self._df = previous_data
                    except Exception as rollback_error:
                        self._df = replacement_data
                        logger.exception("dataset_rollback_failed")
                        raise RuntimeError(
                            "The post-change backup failed and automatic rollback failed. "
                            "Restore from the latest available backup before continuing."
                        ) from rollback_error
                raise RuntimeError("A verified post-change backup could not be created; the previous dataset was restored.")

    def _persist_dataset(self, dataframe: pd.DataFrame):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                self._create_table(connection)
                self._replace_rows(connection, dataframe)

    def create_backup(self) -> Dict[str, Any]:
        """Create a consistent SQLite snapshot and retain the newest configured copies."""
        with self._write_lock:
            return self._create_backup()

    def _create_backup(self) -> Dict[str, Any]:
        if not self.db_path.exists():
            self._load_data()
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        filename = f"pump-monitor-{timestamp}.sqlite3"
        destination = BACKUP_DIR / filename
        temporary = BACKUP_DIR / f".{filename}.tmp"
        try:
            with closing(sqlite3.connect(self.db_path)) as source:
                with closing(sqlite3.connect(temporary)) as target:
                    source.backup(target)
                    target.commit()
                    result = target.execute("PRAGMA quick_check").fetchone()
                    if not result or result[0] != "ok":
                        raise sqlite3.DatabaseError("Backup integrity check failed.")
            os.replace(temporary, destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

        backups = self.list_backups()
        for old_backup in backups[BACKUP_RETENTION_COUNT:]:
            (BACKUP_DIR / old_backup["filename"]).unlink(missing_ok=True)
        return self.get_backup_metadata(destination)

    def list_backups(self) -> List[Dict[str, Any]]:
        if not BACKUP_DIR.exists():
            return []
        files = sorted(
            (path for path in BACKUP_DIR.iterdir() if path.is_file() and BACKUP_NAME_PATTERN.fullmatch(path.name)),
            key=lambda path: path.name,
            reverse=True,
        )
        return [self.get_backup_metadata(path) for path in files]

    @staticmethod
    def get_backup_metadata(path: Path) -> Dict[str, Any]:
        return {
            "filename": path.name,
            "created_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
            "size_bytes": path.stat().st_size,
        }

    def get_backup_path(self, filename: str) -> Path | None:
        if not BACKUP_NAME_PATTERN.fullmatch(filename):
            return None
        path = BACKUP_DIR / filename
        return path if path.is_file() else None

    def restore_from_backup(self, snapshot_path: Path) -> Dict[str, int]:
        """Validate a SQLite snapshot, then restore its readings transactionally."""
        required_columns = set(SENSOR_COLUMNS)
        try:
            uri = f"file:{snapshot_path.resolve().as_posix()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                integrity = connection.execute("PRAGMA quick_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    raise ValueError("The backup failed its SQLite integrity check.")
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(sensor_readings)").fetchall()
                }
                if not required_columns.issubset(columns):
                    raise ValueError("The backup does not contain a compatible sensor_readings table.")
                dataframe = pd.read_sql_query(
                    f"SELECT {', '.join(SENSOR_COLUMNS)} FROM sensor_readings ORDER BY id",
                    connection,
                )
        except (sqlite3.Error, OSError) as error:
            raise ValueError("The uploaded file is not a readable Pump Monitor backup.") from error

        if dataframe.empty:
            raise ValueError("The backup contains no readings.")
        dataframe["Time"] = pd.to_datetime(dataframe["Time"], errors="coerce")
        numeric_columns = ["Temperature", "Pressure", "Vibration", "Voltage", "Current", "Fault"]
        for column in numeric_columns:
            dataframe[column] = pd.to_numeric(dataframe[column], errors="coerce")
        if dataframe.isna().any().any() or not np.isfinite(dataframe[numeric_columns].to_numpy(dtype=float)).all():
            raise ValueError("The backup contains invalid timestamps or sensor readings.")
        if not dataframe["Fault"].isin([0, 1]).all():
            raise ValueError("The backup contains invalid fault values.")
        dataframe["Machine"] = dataframe["Machine"].astype(str).str.strip()
        if (dataframe["Machine"] == "").any():
            raise ValueError("The backup contains an empty machine name.")
        dataframe["Time"] = dataframe["Time"].dt.strftime("%Y-%m-%d %H:%M:%S")
        row_count = len(dataframe)
        machine_count = int(dataframe["Machine"].nunique())
        self.replace_dataset(dataframe)
        return {"row_count": row_count, "machine_count": machine_count}

    @property
    def df(self) -> pd.DataFrame:
        if self._df is None:
            self._load_data()
        return self._df

    def reload(self):
        self._load_data()

    def get_health(self) -> Dict[str, Any]:
        df = self.df
        try:
            with closing(sqlite3.connect(self.db_path)) as connection:
                database_integrity = connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            backup_storage_ready = BACKUP_DIR.is_dir() and os.access(BACKUP_DIR, os.W_OK)
        except (sqlite3.Error, OSError):
            database_integrity = False
            backup_storage_ready = False
        return {
            "dataset_loaded": df is not None and not df.empty,
            "row_count": int(len(df)) if df is not None else 0,
            "machine_count": int(df["Machine"].nunique()) if df is not None and not df.empty else 0,
            "database_integrity": database_integrity,
            "backup_storage_ready": backup_storage_ready,
        }

    def get_current_time_index(self) -> int:
        if self.df is None or len(self.df) == 0:
            return 0
        time_indices = self._get_feed_time_indices()
        # Advance index every 5 seconds
        return int(time.time() / 5) % len(time_indices)

    def _get_feed_time_indices(self):
        dataframe = self.df
        time_counts = dataframe.groupby("Time")["Machine"].nunique()
        shared_times = time_counts[time_counts == dataframe["Machine"].nunique()].index.to_numpy()
        return shared_times if len(shared_times) else dataframe["Time"].unique()

    def get_current_readings(self) -> List[Dict[str, Any]]:
        if self.feed_paused:
            return self._last_current_readings
        df = self.df
        if df is None or len(df) == 0:
            return []
        
        time_indices = self._get_feed_time_indices()
        idx = self.get_current_time_index()
        target_time = time_indices[idx]
        
        current_df = df[df['Time'] == target_time]
        self._last_current_readings = current_df.to_dict(orient="records")
        self.last_data_received_at = datetime.now(timezone.utc)
        return self._last_current_readings

    def get_historical_readings(self, limit: int = 50) -> List[Dict[str, Any]]:
        df = self.df
        if df is None or len(df) == 0:
            return []
        
        time_indices = self._get_feed_time_indices()
        idx = self.get_current_time_index()
        
        # Select the last N time indices up to the current index
        start_idx = max(0, idx - limit + 1)
        target_times = time_indices[start_idx:idx + 1]
        
        hist_df = df[df['Time'].isin(target_times)]
        return hist_df.to_dict(orient="records")

    def get_analytics(self) -> Dict[str, Any]:
        df = self.df
        if df is None or len(df) == 0:
            return {
                "avg_temp": 0.0,
                "max_temp": 0.0,
                "avg_vibration": 0.0,
                "avg_power_kw": 0.0,
                "max_power_machine": "N/A",
                "machine_averages": {}
            }
        
        # Work with data up to current time index to simulate "what is known so far"
        time_indices = self._get_feed_time_indices()
        idx = self.get_current_time_index()
        known_times = time_indices[:idx + 1]
        sub_df = df[df['Time'].isin(known_times)].copy()
        
        # Calculate Power (kW) = Voltage * Current / 1000
        sub_df['Power_kW'] = (sub_df['Voltage'] * sub_df['Current']) / 1000.0
        
        # Compute global stats
        avg_temp = float(sub_df['Temperature'].mean())
        max_temp = float(sub_df['Temperature'].max())
        avg_vib = float(sub_df['Vibration'].mean())
        avg_power = float(sub_df['Power_kW'].mean())
        
        # Highest power consuming machine (cumulative/average energy consumption)
        machine_power = sub_df.groupby('Machine')['Power_kW'].mean()
        max_power_machine = str(machine_power.idxmax()) if not machine_power.empty else "N/A"
        
        # Compute stats per machine
        machine_stats = {}
        for mach in sub_df['Machine'].unique():
            mach_df = sub_df[sub_df['Machine'] == mach]
            machine_stats[mach] = {
                "avg_temp": float(mach_df['Temperature'].mean()),
                "max_temp": float(mach_df['Temperature'].max()),
                "avg_vibration": float(mach_df['Vibration'].mean()),
                "max_vibration": float(mach_df['Vibration'].max()),
                "avg_power_kw": float((mach_df['Voltage'] * mach_df['Current']).mean() / 1000.0)
            }
            
        return {
            "avg_temp": round(avg_temp, 2),
            "max_temp": round(max_temp, 2),
            "avg_vibration": round(avg_vib, 2),
            "avg_power_kw": round(avg_power, 2),
            "max_power_machine": max_power_machine,
            "machine_averages": machine_stats
        }

    def get_alerts(self) -> List[Dict[str, Any]]:
        self.sync_alarm_events(self._last_current_readings)
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            events = [dict(row) for row in connection.execute(
                "SELECT * FROM alarm_events ORDER BY id DESC LIMIT 100"
            ).fetchall()]
        for event in events:
            event["time"] = event["raised_at"]
            event["status"] = "CLEARED" if event["cleared_at"] else "ACKNOWLEDGED" if event["acknowledged_at"] else "ACTIVE"
            event["simulated"] = bool(event["simulated"])
        return events

    def acknowledge_alarm(self, alarm_id: int, username: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                updated = connection.execute(
                    "UPDATE alarm_events SET acknowledged_at=?, acknowledged_by=?, updated_at=? WHERE id=? AND cleared_at IS NULL AND acknowledged_at IS NULL",
                    (now, username, now, alarm_id),
                ).rowcount
        return bool(updated)

    @staticmethod
    def _rule_matches(value: float, rule: Dict[str, Any]) -> bool:
        if rule["operator"] == "gt":
            return value > float(rule["threshold"])
        if rule["operator"] == "lt":
            return value < float(rule["threshold"])
        if rule["operator"] == "eq":
            return value == float(rule["threshold"])
        if rule["operator"] == "outside":
            return value < float(rule["low"]) or value > float(rule["high"])
        return False

    def sync_alarm_events(self, readings: List[Dict[str, Any]] | None = None):
        if self.feed_paused:
            self._sync_stale_alarm()
            return
        readings = readings if readings is not None else self._last_current_readings
        configuration = get_equipment_configuration()
        profiles = configuration["profiles"]
        assignments = {item["id"]: item["profile"] for item in configuration["machines"]}
        active: dict[tuple[str, str], Dict[str, Any]] = {}
        for row in readings:
            profile = profiles.get(assignments.get(row["Machine"], ""), {})
            for rule in profile.get("rules", []):
                metric = rule["metric"]
                if metric not in row or not self._rule_matches(float(row[metric]), rule):
                    continue
                threshold = rule.get("threshold")
                if rule["operator"] == "outside":
                    threshold = rule["low"] if float(row[metric]) < float(rule["low"]) else rule["high"]
                key = (row["Machine"], metric)
                active[key] = {
                    "value": float(row[metric]), "threshold": float(threshold),
                    "severity": rule["severity"], "message": rule["message"],
                }

        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                current_rows = connection.execute(
                    "SELECT id, machine, parameter, simulated FROM alarm_events WHERE cleared_at IS NULL"
                ).fetchall()
                current = {(item["machine"], item["parameter"]): item["id"] for item in current_rows}
                simulated_keys = {(item["machine"], item["parameter"]) for item in current_rows if item["simulated"]}
                for key, condition in active.items():
                    if key in current:
                        connection.execute(
                            "UPDATE alarm_events SET value=?, threshold=?, severity=?, message=?, updated_at=? WHERE id=?",
                            (condition["value"], condition["threshold"], condition["severity"], condition["message"], now, current[key]),
                        )
                    else:
                        connection.execute(
                            "INSERT INTO alarm_events (machine, parameter, value, threshold, severity, message, raised_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (key[0], key[1], condition["value"], condition["threshold"], condition["severity"], condition["message"], now, now),
                        )
                present_machines = {row["Machine"] for row in readings}
                for key, alarm_id in current.items():
                    if key not in active and key not in simulated_keys and (key[0] in present_machines or key[0] == "Fleet"):
                        connection.execute(
                            "UPDATE alarm_events SET cleared_at=?, updated_at=? WHERE id=? AND cleared_at IS NULL",
                            (now, now, alarm_id),
                        )
        self._sync_stale_alarm()

    def _sync_stale_alarm(self):
        status = self.get_telemetry_status()
        key = ("Fleet", "Telemetry")
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                active = connection.execute(
                    "SELECT id FROM alarm_events WHERE machine=? AND parameter=? AND cleared_at IS NULL",
                    key,
                ).fetchone()
                if status["status"] == "stale" and not active:
                    connection.execute(
                        "INSERT INTO alarm_events (machine, parameter, value, threshold, severity, message, raised_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        ("Fleet", "Telemetry", status["seconds_since_reading"], status["stale_after_seconds"], "WARNING", "Telemetry has stopped arriving. Readings shown are the last received values.", now, now),
                    )
                elif status["status"] == "online" and active:
                    connection.execute(
                        "UPDATE alarm_events SET cleared_at=?, updated_at=? WHERE id=?",
                        (now, now, active[0]),
                    )

    def get_telemetry_status(self) -> Dict[str, Any]:
        stale_after = 15
        received = self.last_data_received_at
        age = max(0, int((datetime.now(timezone.utc) - received).total_seconds())) if received else None
        status = "unknown" if age is None else "stale" if age >= stale_after else "online"
        return {
            "status": status,
            "last_received_at": received.isoformat() if received else None,
            "seconds_since_reading": age,
            "stale_after_seconds": stale_after,
            "simulation_paused": self.feed_paused,
            "mode": os.getenv("TELEMETRY_MODE", "simulation"),
        }

    def set_feed_paused(self, paused: bool):
        self.feed_paused = paused

    def create_demo_alarm(self, machine: str = "MC_03") -> int:
        if machine not in {item["id"] for item in get_equipment_configuration()["machines"]}:
            raise ValueError("Choose a configured machine for the demo alarm.")
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                active = connection.execute(
                    "SELECT id FROM alarm_events WHERE machine=? AND parameter='Demo alarm' AND cleared_at IS NULL",
                    (machine,),
                ).fetchone()
                if active:
                    return int(active[0])
                cursor = connection.execute(
                    "INSERT INTO alarm_events (machine, parameter, value, threshold, severity, message, raised_at, updated_at, simulated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (machine, "Demo alarm", 86.0, 80.0, "CRITICAL", "Simulated high-temperature alarm for operator workflow demonstration.", now, now),
                )
                return int(cursor.lastrowid)

    def clear_demo_alarm(self, alarm_id: int):
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path)) as connection:
            with connection:
                updated = connection.execute(
                    "UPDATE alarm_events SET cleared_at=?, updated_at=? WHERE id=? AND simulated=1 AND cleared_at IS NULL",
                    (now, now, alarm_id),
                ).rowcount
        if not updated:
            raise ValueError("No active demo alarm was found for that event.")
