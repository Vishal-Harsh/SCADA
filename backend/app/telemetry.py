"""Transactional ingestion and alarm state, independent of HTTP polling."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
import threading
import uuid

from sqlalchemy import and_, func, select, text, true

from app import storage as db
from app.equipment import get_equipment_configuration

BUILTIN_DEMO_IDS = ("MC_01", "MC_02", "MC_03", "MC_04", "MC_05", "MT_01")


def utcnow():
    return datetime.now(timezone.utc)


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("Measurement timestamps must include a timezone.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def new_id():
    return uuid.uuid4().hex


def canonical_value(value, unit, definition):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("A reading must be a finite number.")
    target = definition["unit"]
    converters = {
        ("°F", "°C"): lambda v: (v - 32) * 5 / 9,
        ("K", "°C"): lambda v: v - 273.15,
        ("kPa", "PSI"): lambda v: v / 6.894757293168,
        ("bar", "PSI"): lambda v: v * 14.503773773,
        ("in/s", "mm/s"): lambda v: v * 25.4,
        ("mV", "V"): lambda v: v / 1000,
        ("mA", "A"): lambda v: v / 1000,
    }
    if unit != target:
        converter = converters.get((unit, target))
        if converter is None:
            raise ValueError(f"Unit {unit!r} cannot be converted to {target!r}.")
        value = converter(value)
    value = round(float(value), 9)
    if not definition["minimum"] <= value <= definition["maximum"]:
        raise ValueError(f"Value is outside the configured valid range for {definition['label']}.")
    if target == "boolean" and value not in (0, 1):
        raise ValueError("Fault must be 0 or 1.")
    return value


class TelemetryService:
    def __init__(self, engine=None, configuration=None, clock=utcnow, initialize=True):
        self.engine = engine or db.database_engine()
        self.configuration = configuration or get_equipment_configuration()
        self.clock = clock
        self.lock = threading.RLock()
        self.hide_builtin_demos = os.getenv("SCADA_HIDE_BUILTIN_DEMOS", "false").lower() == "true"
        if not initialize:
            return
        db.migrate(self.engine)
        with self.transaction() as connection:
            if self.engine.dialect.name == "postgresql":
                connection.execute(text("SELECT pg_advisory_xact_lock(7081241)"))
            for asset in self.configuration["machines"]:
                if self.hide_builtin_demos and asset["id"] in BUILTIN_DEMO_IDS and asset["data_source"] == "simulator":
                    continue
                if connection.execute(select(db.assets).where(db.assets.c.id == asset["id"])).first() is None:
                    self._insert_asset(connection, asset)
            if connection.execute(select(db.state).where(db.state.c.key == "monitoring_started_at")).first() is None:
                connection.execute(db.state.insert().values(key="monitoring_started_at", value=timestamp(clock())))

    @contextmanager
    def transaction(self, exclusive=False):
        with self.lock, self.engine.connect() as connection:
            if self.engine.dialect.name == "sqlite":
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                connection.begin()
                lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
                connection.execute(text(f"SELECT {lock}(7081243)"))
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @contextmanager
    def read_transaction(self):
        with self.lock, self.engine.connect() as connection:
            if self.engine.dialect.name == "postgresql":
                connection = connection.execution_options(isolation_level="REPEATABLE READ")
                connection.begin()
            else:
                connection.exec_driver_sql("BEGIN")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _insert_asset(self, connection, asset):
        asset = dict(asset, monitoring_started_at=timestamp(self.clock()))
        if asset["profile"] not in self.configuration["profiles"]:
            raise ValueError("Choose an existing equipment profile.")
        if not asset.get("equipment_name") or not asset.get("location"):
            raise ValueError("Equipment name and location are required.")
        connection.execute(db.assets.insert().values(id=asset["id"], configuration=asset))
        connection.execute(db.controls.insert().values(machine_id=asset["id"], paused=False, scenario="normal", sequence=0))

    def add_asset(self, asset, actor):
        with self.transaction() as connection:
            if self.hide_builtin_demos and asset["id"] in BUILTIN_DEMO_IDS and asset["data_source"] == "simulator":
                raise ValueError("This built-in simulator ID is hidden. Choose a new machine ID.")
            if connection.execute(select(db.assets).where(db.assets.c.id == asset["id"])).first():
                raise ValueError("That machine ID already exists.")
            self._insert_asset(connection, asset)
            connection.execute(db.transitions.insert().values(id=new_id(), alarm_id="configuration", kind="ASSET_ADDED", occurred_at=timestamp(self.clock()), actor=actor, details=json.dumps(asset)))

    def monitored_assets(self):
        query = select(db.assets)
        if self.hide_builtin_demos:
            builtin = and_(db.assets.c.id.in_(BUILTIN_DEMO_IDS),
                           db.assets.c.configuration["data_source"].as_string() == "simulator")
            query = query.where(~builtin)
        return query

    def monitored_machine_filter(self, column):
        if not self.hide_builtin_demos:
            return true()
        return column.in_(self.monitored_assets().with_only_columns(db.assets.c.id))

    def _asset(self, connection, machine_id, lock=False):
        query = self.monitored_assets().where(db.assets.c.id == machine_id)
        if lock and self.engine.dialect.name == "postgresql":
            query = query.with_for_update()
        row = connection.execute(query).mappings().first()
        if row is None:
            raise ValueError("Unknown machine ID. Configure the machine before sending readings.")
        return row["configuration"]

    def ingest(self, sample):
        now = timestamp(self.clock())
        try:
            return self._ingest(sample, now)
        except (ValueError, KeyError, TypeError) as error:
            with self.transaction() as connection:
                connection.execute(db.rejections.insert().values(id=new_id(), machine_id=str(sample.get("machine_id", ""))[:80], sample_id=str(sample.get("sample_id", ""))[:160], received_at=now, reason=str(error)[:2000]))
            raise ValueError(str(error)) from error

    def _ingest(self, sample, now, connection=None):
        measured = timestamp(sample["measured_at"])
        if datetime.fromisoformat(measured) > datetime.fromisoformat(now) + timedelta(seconds=60):
            raise ValueError("Measurement time is too far in the future.")
        machine_id, sample_id, source = sample["machine_id"], sample["sample_id"], sample["source"]
        if not all(isinstance(v, str) and 0 < len(v) <= limit for v, limit in ((machine_id, 80), (sample_id, 160), (source, 80))):
            raise ValueError("Machine ID, sample ID, and source must be non-empty identifiers.")
        values = sample["metrics"]
        if not isinstance(values, dict) or not values or len(values) > 100:
            raise ValueError("A sample must contain between 1 and 100 metrics.")
        with (self.transaction() if connection is None else nullcontext(connection)) as connection:
            asset = self._asset(connection, machine_id, lock=True)
            if source != asset["data_source"]:
                raise ValueError("Sample source does not match this machine's configured data source.")
            profile = self.configuration["profiles"][asset["profile"]]
            allowed = set(profile["metrics"]) | {r["metric"] for r in profile["rules"]}
            canonical = {}
            for metric, measurement in values.items():
                if metric not in allowed:
                    raise ValueError(f"Metric {metric!r} is not configured for this machine.")
                definition = self.configuration["metrics"][metric]
                canonical[metric] = canonical_value(measurement["value"], measurement["unit"], definition)
            fingerprint = hashlib.sha256(json.dumps({"time": measured, "metrics": canonical}, sort_keys=True).encode()).hexdigest()
            key = hashlib.sha256(json.dumps([source, machine_id, sample_id]).encode()).hexdigest()
            previous = connection.execute(select(db.samples).where(db.samples.c.id == key)).mappings().first()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise ValueError("Sample ID was reused with different timestamp or values.")
                return {"status": "duplicate", "sample_id": sample_id}
            connection.execute(db.samples.insert().values(id=key, source=source, sample_id=sample_id, machine_id=machine_id, measured_at=measured, received_at=now, fingerprint=fingerprint))
            fresh = False
            for metric, value in canonical.items():
                definition = self.configuration["metrics"][metric]
                payload = dict(machine_id=machine_id, metric=metric, value=value, unit=definition["unit"], measured_at=measured, received_at=now)
                connection.execute(db.readings.insert().values(sample_key=key, **payload))
                condition = and_(db.latest.c.machine_id == machine_id, db.latest.c.metric == metric)
                current = connection.execute(select(db.latest).where(condition)).mappings().first()
                if current and measured <= current["measured_at"]:
                    continue
                if current and (datetime.fromisoformat(measured) - datetime.fromisoformat(current["measured_at"])).total_seconds() >= profile["stale_after_seconds"]:
                    rule_ids = [metric.lower()]
                    connection.execute(db.rules.update().where(and_(db.rules.c.machine_id == machine_id, db.rules.c.rule_id.in_(rule_ids))).values(pending_since=None, recovering_since=None))
                fresh = True
                if current:
                    connection.execute(db.latest.update().where(condition).values(**payload))
                else:
                    connection.execute(db.latest.insert().values(**payload))
                timely = (datetime.fromisoformat(now) - datetime.fromisoformat(measured)).total_seconds() <= profile["stale_after_seconds"]
                if timely:
                    metric_rules = [rule for rule in profile["rules"] if rule["metric"] == metric]
                    if metric_rules:
                        # One incident per metric; severity changes are recorded
                        # on that incident instead of creating duplicate alarms.
                        ordered = sorted(metric_rules, key=lambda rule: rule["severity"] == "CRITICAL")
                        combined = dict(ordered[0], id=metric.lower())
                        matched = [rule for rule in ordered if self._matches(rule, value)]
                        if matched:
                            combined.update(severity=matched[-1]["severity"], message=matched[-1]["message"])
                        self._evaluate_rule(connection, machine_id, combined, value, measured, now)
            return {"status": "accepted" if fresh else "historical", "sample_id": sample_id}

    @staticmethod
    def _matches(rule, value, recovering=False):
        operator = rule["operator"]
        threshold = rule.get("recovery_threshold", rule.get("threshold")) if recovering else rule.get("threshold")
        if operator == "gt":
            return value > threshold
        if operator == "lt":
            return value < threshold
        if operator == "eq":
            return value == threshold
        low = rule.get("recovery_low", rule["low"]) if recovering else rule["low"]
        high = rule.get("recovery_high", rule["high"]) if recovering else rule["high"]
        return value < low or value > high

    def _evaluate_rule(self, connection, machine_id, rule, value, measured, now):
        condition = and_(db.rules.c.machine_id == machine_id, db.rules.c.rule_id == rule["id"])
        state = connection.execute(select(db.rules).where(condition)).mappings().first()
        if state is None:
            connection.execute(db.rules.insert().values(machine_id=machine_id, rule_id=rule["id"]))
            state = {"pending_since": None, "recovering_since": None}
        active = connection.execute(select(db.alarms).where(and_(db.alarms.c.machine_id == machine_id, db.alarms.c.rule_id == rule["id"], db.alarms.c.cleared_at.is_(None)))).mappings().first()
        triggered = self._matches(rule, value)
        pending, recovering = state["pending_since"], state["recovering_since"]
        if active:
            connection.execute(db.alarms.update().where(db.alarms.c.id == active["id"]).values(value=value, updated_at=now))
            if rule["severity"] == "CRITICAL" and active["severity"] != "CRITICAL" and triggered:
                connection.execute(db.alarms.update().where(db.alarms.c.id == active["id"]).values(severity="CRITICAL", message=rule["message"]))
                self._transition(connection, active["id"], "ESCALATED", now, rule["message"])
            if self._matches(rule, value, recovering=True):
                recovering = None
            else:
                recovering = recovering or measured
                if (datetime.fromisoformat(measured) - datetime.fromisoformat(recovering)).total_seconds() >= rule.get("recovery_seconds", 0):
                    self._clear(connection, active["id"], now, measured)
                    pending = recovering = None
        elif triggered:
            pending = pending or measured
            if (datetime.fromisoformat(measured) - datetime.fromisoformat(pending)).total_seconds() >= rule.get("trigger_seconds", 0):
                self._raise(connection, machine_id, rule["id"], rule["metric"], rule["severity"], rule["message"], value, rule["unit"], now)
                pending = None
        else:
            pending = None
        connection.execute(db.rules.update().where(condition).values(pending_since=pending, recovering_since=recovering))

    def _transition(self, connection, alarm_id, kind, now, details, actor=None):
        event = dict(id=new_id(), alarm_id=alarm_id, kind=kind, occurred_at=now, actor=actor, details=details)
        connection.execute(db.transitions.insert().values(**event))
        alarm = connection.execute(select(db.alarms).where(db.alarms.c.id == alarm_id)).mappings().first()
        if alarm:
            connection.execute(db.outbox.insert().values(id=event["id"], payload={**event, "alarm": dict(alarm)}, attempts=0, next_attempt_at=now))

    def _raise(self, connection, machine_id, rule_id, metric, severity, message, value, unit, now):
        alarm_id = new_id()
        connection.execute(db.alarms.insert().values(id=alarm_id, machine_id=machine_id, rule_id=rule_id, metric=metric, severity=severity, message=message, value=value, unit=unit, raised_at=now, updated_at=now))
        self._transition(connection, alarm_id, "RAISED", now, message)

    def _clear(self, connection, alarm_id, now, measured=None):
        connection.execute(db.alarms.update().where(db.alarms.c.id == alarm_id).values(cleared_at=now, recovery_at=measured or now, updated_at=now))
        self._transition(connection, alarm_id, "CLEARED", now, "Valid readings satisfy the configured recovery rule.")

    def check_freshness(self):
        now = timestamp(self.clock())
        with self.transaction() as connection:
            started = connection.execute(select(db.state.c.value).where(db.state.c.key == "monitoring_started_at")).scalar_one()
            for stored_asset in connection.execute(self.monitored_assets()).mappings().all():
                asset = self._asset(connection, stored_asset["id"], lock=True)
                profile = self.configuration["profiles"][asset["profile"]]
                rows = {row["metric"]: row for row in connection.execute(select(db.latest).where(db.latest.c.machine_id == asset["id"])).mappings()}
                stale = any(metric not in rows or (datetime.fromisoformat(now) - datetime.fromisoformat(rows[metric]["measured_at"])).total_seconds() >= profile["stale_after_seconds"] for metric in profile["metrics"])
                if not rows and (datetime.fromisoformat(now) - datetime.fromisoformat(asset.get("monitoring_started_at", started))).total_seconds() < profile["stale_after_seconds"]:
                    continue
                active = connection.execute(select(db.alarms).where(and_(db.alarms.c.machine_id == asset["id"], db.alarms.c.rule_id == "telemetry-stale", db.alarms.c.cleared_at.is_(None)))).mappings().first()
                if stale:
                    # Missing samples interrupt trigger/recovery continuity.
                    connection.execute(db.rules.update().where(db.rules.c.machine_id == asset["id"]).values(pending_since=None, recovering_since=None))
                    if not active:
                        self._raise(connection, asset["id"], "telemetry-stale", "Telemetry", "WARNING", "Required readings are missing or stale. Last known values are shown.", None, "", now)
                    elif (datetime.fromisoformat(now) - datetime.fromisoformat(active["raised_at"])).total_seconds() >= 300 and active["severity"] != "CRITICAL":
                        connection.execute(db.alarms.update().where(db.alarms.c.id == active["id"]).values(severity="CRITICAL", updated_at=now))
                        self._transition(connection, active["id"], "ESCALATED", now, "No fresh required readings for five minutes.")
                elif active:
                    self._clear(connection, active["id"], now)

    def acknowledge(self, alarm_id, actor):
        with self.transaction() as connection:
            query = select(db.alarms).where(db.alarms.c.id == alarm_id)
            if self.engine.dialect.name == "postgresql":
                query = query.with_for_update()
            alarm = connection.execute(query).mappings().first()
            if alarm is None or alarm["cleared_at"] or alarm["acknowledged_at"]:
                raise ValueError("The alarm is already acknowledged, cleared, or does not exist.")
            if alarm["rule_id"].startswith("legacy-"):
                raise ValueError("Imported events are preserved historical records, not current equipment incidents.")
            if self.hide_builtin_demos:
                self._asset(connection, alarm["machine_id"])
            now = timestamp(self.clock())
            connection.execute(db.alarms.update().where(db.alarms.c.id == alarm_id).values(acknowledged_at=now, acknowledged_by=actor))
            self._transition(connection, alarm_id, "ACKNOWLEDGED", now, "Operator acknowledged this event.", actor)

    def set_simulation(self, machine_id, paused, scenario, actor):
        with self.transaction() as connection:
            asset = self._asset(connection, machine_id, lock=True)
            if asset["data_source"] != "simulator":
                raise ValueError("Simulation controls only apply to simulated equipment.")
            connection.execute(db.controls.update().where(db.controls.c.machine_id == machine_id).values(paused=paused, scenario=scenario))
            connection.execute(db.transitions.insert().values(id=new_id(), alarm_id="simulation", kind="SIMULATION_CHANGED", occurred_at=timestamp(self.clock()), actor=actor, details=json.dumps({"machine_id": machine_id, "paused": paused, "scenario": scenario})))

    def snapshot(self):
        now = timestamp(self.clock())
        with self.read_transaction() as connection:
            asset_rows = connection.execute(self.monitored_assets()).mappings().all()
            latest_rows = connection.execute(select(db.latest)).mappings().all()
            alarms_query = select(db.alarms).where(self.monitored_machine_filter(db.alarms.c.machine_id))
            events = connection.execute(alarms_query.order_by(db.alarms.c.raised_at.desc()).limit(500)).mappings().all()
            active_rows = connection.execute(alarms_query.where(db.alarms.c.cleared_at.is_(None), ~db.alarms.c.rule_id.like("legacy-%"))).mappings().all()
            controls = {r["machine_id"]: dict(r) for r in connection.execute(select(db.controls)).mappings()}
            result = []
            for row in asset_rows:
                asset = dict(row["configuration"])
                profile = self.configuration["profiles"][asset["profile"]]
                metrics = {r["metric"]: dict(r) for r in latest_rows if r["machine_id"] == asset["id"]}
                ages = [(datetime.fromisoformat(now) - datetime.fromisoformat(metrics[m]["measured_at"])).total_seconds() for m in profile["metrics"] if m in metrics]
                complete = all(m in metrics for m in profile["metrics"])
                freshness = "awaiting" if not metrics else "stale" if not complete or max(ages, default=0) >= profile["stale_after_seconds"] else "reporting"
                active = [dict(r) for r in active_rows if r["machine_id"] == asset["id"]]
                result.append({**asset, "profile_label": profile["label"], "metrics": metrics, "freshness": freshness, "last_measured_at": max((r["measured_at"] for r in metrics.values()), default=None), "active_alarms": len(active), "severity": "CRITICAL" if any(a["severity"] == "CRITICAL" for a in active) else "WARNING" if active else None, "simulation": controls.get(asset["id"])})
            site = {"name": "Equipment monitoring", "description": ""} if self.hide_builtin_demos else self.configuration["site"]
            return {"site": site, "profiles": self.configuration["profiles"], "metric_definitions": self.configuration["metrics"], "machines": result, "alarms": [self.serialize_alarm(dict(a)) for a in events], "active_alarm_count": len(active_rows), "server_time": now}

    @staticmethod
    def serialize_alarm(alarm):
        alarm["status"] = "IMPORTED" if alarm["rule_id"].startswith("legacy-") else "CLEARED" if alarm["cleared_at"] else "ACKNOWLEDGED" if alarm["acknowledged_at"] else "ACTIVE"
        return alarm

    def history(self, machine_id, metric, hours=24):
        since = timestamp(self.clock() - timedelta(hours=hours))
        with self.engine.connect() as connection:
            self._asset(connection, machine_id)
            # Return most recent bounded samples in chronological order.
            rows = connection.execute(select(db.readings.c.value, db.readings.c.unit, db.readings.c.measured_at).where(and_(db.readings.c.machine_id == machine_id, db.readings.c.metric == metric, db.readings.c.measured_at >= since)).order_by(db.readings.c.measured_at.desc()).limit(2000)).mappings().all()
            return [dict(row) for row in reversed(rows)]

    def alarm_history(self, alarm_id):
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(select(db.transitions).where(db.transitions.c.alarm_id == alarm_id).order_by(db.transitions.c.occurred_at)).mappings()]

    def health(self):
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            heartbeat = connection.execute(select(db.state.c.value).where(db.state.c.key == "worker_heartbeat")).scalar_one_or_none()
            pending = select(func.count()).select_from(db.outbox).where(db.outbox.c.delivered_at.is_(None), self.monitored_notifications())
            queued = connection.execute(pending).scalar_one()
            failed = connection.execute(pending.where(db.outbox.c.attempts >= 8)).scalar_one()
        age = (self.clock() - datetime.fromisoformat(heartbeat)).total_seconds() if heartbeat else None
        return {"database": self.engine.dialect.name, "worker": "running" if age is not None and age < 15 else "stopped", "notification_queue": queued, "notification_dead_letters": failed}

    def monitored_notifications(self):
        return self.monitored_machine_filter(db.outbox.c.payload["alarm"]["machine_id"].as_string())
