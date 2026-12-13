"""Transactional ingestion and alarm state, independent of HTTP polling."""
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
import threading
import uuid

from sqlalchemy import and_, func, or_, select, text, true

from app import storage as db
from app.equipment import get_equipment_configuration
from app.monitoring import MonitoringConfiguration, monitoring_audit_key, resolve_monitoring, valid_simulation_scenario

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


def measurement_state(asset, profile, readings, now, started):
    """Use the same per-sensor timeout for the dashboard and the alarm worker."""
    timeout = profile["stale_after_seconds"]
    if not readings:
        since = datetime.fromisoformat(asset.get("monitoring_started_at", started))
        if (now - since).total_seconds() < timeout:
            return "awaiting", []
    missing = [
        metric for metric in profile["metrics"]
        if metric not in readings
        or (now - datetime.fromisoformat(readings[metric]["measured_at"])).total_seconds() >= timeout
    ]
    return ("stale" if missing else "reporting"), missing


def canonical_value(value, unit, definition, *, preserve_precision=False):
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
    value = float(value) if preserve_precision else round(float(value), 9)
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
        if "monitoring" in asset:
            if asset["profile"] != "custom":
                raise ValueError("Custom measurements require the custom equipment profile.")
            asset["monitoring"] = MonitoringConfiguration.model_validate(asset.get("monitoring")).model_dump()
            asset["monitoring_revision"] = 1
            asset["monitoring_updated_at"] = asset["monitoring_started_at"]
        elif asset["profile"] not in self.configuration["profiles"]:
            raise ValueError("Choose an existing equipment profile.")
        if not asset.get("equipment_name") or not asset.get("location"):
            raise ValueError("Equipment name and location are required.")
        connection.execute(db.assets.insert().values(id=asset["id"], configuration=asset))
        connection.execute(db.controls.insert().values(machine_id=asset["id"], paused=False, scenario="normal", sequence=0))
        return asset

    def add_asset(self, asset, actor):
        with self.transaction() as connection:
            if self.hide_builtin_demos and asset["id"] in BUILTIN_DEMO_IDS and asset["data_source"] == "simulator":
                raise ValueError("This built-in simulator ID is hidden. Choose a new machine ID.")
            if connection.execute(select(db.assets).where(db.assets.c.id == asset["id"])).first():
                raise ValueError("That machine ID already exists.")
            saved = self._insert_asset(connection, asset)
            if "monitoring" in saved:
                self._record_monitoring_change(connection, saved, actor)
            else:
                connection.execute(db.transitions.insert().values(id=new_id(), alarm_id="configuration", kind="ASSET_ADDED", occurred_at=timestamp(self.clock()), actor=actor, details=json.dumps(saved)))

    def update_monitoring(self, machine_id, monitoring, revision, actor):
        validated = MonitoringConfiguration.model_validate(monitoring).model_dump()
        with self.transaction() as connection:
            asset = self._asset(connection, machine_id, lock=True)
            if "monitoring" not in asset:
                raise ValueError("Only machines with custom measurements can be edited here.")
            if asset["monitoring_revision"] != revision:
                raise ValueError("This configuration was changed elsewhere. Reopen it before saving.")
            previous = asset["monitoring"]
            if previous == validated:
                return

            incoming = {measurement["key"]: measurement for measurement in validated["measurements"]}
            changed_rules = []
            for measurement in previous["measurements"]:
                key = measurement["key"]
                replacement = incoming.get(key)
                if replacement is None or replacement["unit"] != measurement["unit"]:
                    raise ValueError("Saved measurement keys and units must stay fixed to preserve their history.")
                if replacement["alarm"] != measurement["alarm"]:
                    changed_rules.append(key.lower())

            if changed_rules:
                active = select(db.alarms.c.id).where(
                    db.alarms.c.machine_id == machine_id,
                    db.alarms.c.rule_id.in_(changed_rules),
                    db.alarms.c.cleared_at.is_(None),
                ).limit(1)
                if connection.execute(active).first():
                    raise ValueError("Wait for the existing alarm to recover before changing its limits.")
                connection.execute(db.rules.update().where(
                    db.rules.c.machine_id == machine_id, db.rules.c.rule_id.in_(changed_rules)
                ).values(pending_since=None, recovering_since=None))

            updated = dict(asset, monitoring=validated, monitoring_revision=revision + 1,
                           monitoring_updated_at=timestamp(self.clock()))
            connection.execute(db.assets.update().where(db.assets.c.id == machine_id).values(configuration=updated))
            connection.execute(db.controls.update().where(db.controls.c.machine_id == machine_id).values(scenario="normal"))
            self._record_monitoring_change(connection, updated, actor, before=previous)

    def _record_monitoring_change(self, connection, asset, actor, before=None):
        connection.execute(db.transitions.insert().values(
            id=new_id(), alarm_id=monitoring_audit_key(asset["id"]), kind="MONITORING_SAVED",
            occurred_at=asset["monitoring_updated_at"], actor=actor,
            details=json.dumps({"revision": asset["monitoring_revision"], "before": before, "after": asset["monitoring"]}),
        ))

    def monitoring_history(self, machine_id):
        with self.read_transaction() as connection:
            asset = self._asset(connection, machine_id)
            if "monitoring" not in asset:
                raise ValueError("This machine has no custom configuration history.")
            records = connection.execute(select(db.transitions).where(
                db.transitions.c.alarm_id == monitoring_audit_key(machine_id),
                db.transitions.c.kind == "MONITORING_SAVED",
            ).order_by(db.transitions.c.occurred_at.desc()).limit(50)).mappings()
            history = [{"actor": row["actor"], "occurred_at": row["occurred_at"], **json.loads(row["details"])}
                       for row in records]
            return sorted(history, key=lambda row: row["revision"], reverse=True)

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
            profile, definitions = resolve_monitoring(self.configuration, asset)
            allowed = set(profile["metrics"]) | {r["metric"] for r in profile["rules"]}
            canonical = {}
            for metric, measurement in values.items():
                if metric not in allowed:
                    raise ValueError(f"Metric {metric!r} is not configured for this machine.")
                definition = definitions[metric]
                canonical[metric] = canonical_value(
                    measurement["value"], measurement["unit"], definition,
                    preserve_precision="monitoring" in asset,
                )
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
                definition = definitions[metric]
                payload = dict(machine_id=machine_id, metric=metric, value=value, unit=definition["unit"], measured_at=measured, received_at=now)
                connection.execute(db.readings.insert().values(sample_key=key, **payload))
                condition = and_(db.latest.c.machine_id == machine_id, db.latest.c.metric == metric)
                current = connection.execute(select(db.latest).where(condition)).mappings().first()
                if current and measured <= current["measured_at"]:
                    continue
                measured_at = datetime.fromisoformat(measured)
                timeout = profile["stale_after_seconds"]
                timely = (datetime.fromisoformat(now) - measured_at).total_seconds() < timeout
                if current and (not timely or (measured_at - datetime.fromisoformat(current["measured_at"])).total_seconds() >= timeout):
                    self._interrupt_timers(connection, machine_id, [metric])
                fresh = True
                if current:
                    connection.execute(db.latest.update().where(condition).values(**payload))
                else:
                    connection.execute(db.latest.insert().values(**payload))
                if timely and measured >= asset.get("monitoring_updated_at", measured):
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
        details = f"{message} Trigger reading: {value:g} {unit}." if value is not None else message
        self._transition(connection, alarm_id, "RAISED", now, details)

    def _clear(self, connection, alarm_id, now, measured=None):
        connection.execute(db.alarms.update().where(db.alarms.c.id == alarm_id).values(cleared_at=now, recovery_at=measured or now, updated_at=now))
        self._transition(connection, alarm_id, "CLEARED", now, "Valid readings satisfy the configured recovery rule.")

    @staticmethod
    def _interrupt_timers(connection, machine_id, metrics):
        # Each sensor shares one incident across warning and critical limits.
        connection.execute(db.rules.update().where(
            db.rules.c.machine_id == machine_id,
            db.rules.c.rule_id.in_([metric.lower() for metric in metrics]),
            or_(db.rules.c.pending_since.is_not(None), db.rules.c.recovering_since.is_not(None)),
        ).values(pending_since=None, recovering_since=None))

    def check_freshness(self):
        now = timestamp(self.clock())
        with self.transaction() as connection:
            started = connection.execute(select(db.state.c.value).where(db.state.c.key == "monitoring_started_at")).scalar_one()
            for stored_asset in connection.execute(self.monitored_assets()).mappings().all():
                asset = self._asset(connection, stored_asset["id"], lock=True)
                profile, _ = resolve_monitoring(self.configuration, asset)
                rows = {row["metric"]: row for row in connection.execute(select(db.latest).where(db.latest.c.machine_id == asset["id"])).mappings()}
                state, missing = measurement_state(asset, profile, rows, datetime.fromisoformat(now), started)
                if state == "awaiting":
                    continue
                active = connection.execute(select(db.alarms).where(and_(db.alarms.c.machine_id == asset["id"], db.alarms.c.rule_id == "telemetry-stale", db.alarms.c.cleared_at.is_(None)))).mappings().first()
                if missing:
                    self._interrupt_timers(connection, asset["id"], missing)
                    if not active:
                        self._raise(connection, asset["id"], "telemetry-stale", "Telemetry", "WARNING", "Required readings are missing or stale. Last known values are shown.", None, "", now)
                    elif (datetime.fromisoformat(now) - datetime.fromisoformat(active["raised_at"])).total_seconds() >= 300 and active["severity"] != "CRITICAL":
                        connection.execute(db.alarms.update().where(db.alarms.c.id == active["id"]).values(severity="CRITICAL", updated_at=now))
                        self._transition(connection, active["id"], "ESCALATED", now, "One or more required readings have been missing or stale for five minutes.")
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
            if not valid_simulation_scenario(asset, scenario):
                raise ValueError("Choose a test with a configured threshold for this machine.")
            connection.execute(db.controls.update().where(db.controls.c.machine_id == machine_id).values(paused=paused, scenario=scenario))
            connection.execute(db.transitions.insert().values(id=new_id(), alarm_id="simulation", kind="SIMULATION_CHANGED", occurred_at=timestamp(self.clock()), actor=actor, details=json.dumps({"machine_id": machine_id, "paused": paused, "scenario": scenario})))

    def snapshot(self):
        now = timestamp(self.clock())
        with self.read_transaction() as connection:
            asset_rows = connection.execute(self.monitored_assets()).mappings().all()
            started = connection.execute(select(db.state.c.value).where(db.state.c.key == "monitoring_started_at")).scalar_one()
            latest = defaultdict(dict)
            readings = select(db.latest).where(self.monitored_machine_filter(db.latest.c.machine_id))
            for reading in connection.execute(readings).mappings():
                latest[reading["machine_id"]][reading["metric"]] = dict(reading)
            # Limit historical events only. Read the list and counts from one query
            # so a concurrent acknowledgement or recovery cannot disagree with a badge.
            visible = self.monitored_machine_filter(db.alarms.c.machine_id)
            order = (db.alarms.c.raised_at.desc(), db.alarms.c.id.desc())
            recent = select(db.alarms.c.id).where(visible).order_by(*order).limit(500)
            unresolved = and_(db.alarms.c.cleared_at.is_(None), ~db.alarms.c.rule_id.like("legacy-%"))
            query = select(db.alarms).where(visible, or_(unresolved, db.alarms.c.id.in_(recent))).order_by(*order)
            events = [self.serialize_alarm(dict(row)) for row in connection.execute(query).mappings()]
            open_by_machine = defaultdict(list)
            for event in events:
                if event["status"] in ("ACTIVE", "ACKNOWLEDGED"):
                    open_by_machine[event["machine_id"]].append(event)
            controls = {r["machine_id"]: dict(r) for r in connection.execute(select(db.controls)).mappings()}
            result = []
            for row in asset_rows:
                asset = dict(row["configuration"])
                profile, definitions = resolve_monitoring(self.configuration, asset)
                metrics = latest[asset["id"]]
                freshness, missing = measurement_state(asset, profile, metrics, datetime.fromisoformat(now), started)
                active = open_by_machine[asset["id"]]
                custom = {"custom_profile": profile, "metric_definitions": definitions} if "monitoring" in asset else {}
                result.append({
                    **asset, **custom, "profile_label": profile["label"], "metrics": metrics,
                    "freshness": freshness, "stale_metrics": missing,
                    "last_measured_at": max((r["measured_at"] for r in metrics.values()), default=None),
                    "active_alarms": len(active),
                    "severity": "CRITICAL" if any(a["severity"] == "CRITICAL" for a in active) else "WARNING" if active else None,
                    "simulation": controls.get(asset["id"]),
                })
            site = {"name": "Equipment monitoring", "description": ""} if self.hide_builtin_demos else self.configuration["site"]
            return {
                "site": site, "profiles": self.configuration["profiles"],
                "metric_definitions": self.configuration["metrics"], "machines": result,
                "alarms": events, "active_alarm_count": sum(map(len, open_by_machine.values())), "server_time": now,
            }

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
            history = select(db.transitions).join(
                db.alarms, db.alarms.c.id == db.transitions.c.alarm_id,
            ).where(
                db.alarms.c.id == alarm_id,
                self.monitored_machine_filter(db.alarms.c.machine_id),
            ).order_by(db.transitions.c.occurred_at)
            return [dict(row) for row in connection.execute(history).mappings()]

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
