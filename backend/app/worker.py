"""Leased ingestion, public telemetry and notification delivery supervisors."""
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import logging
import math
import os
import threading
from urllib.error import HTTPError
from urllib.request import Request, HTTPRedirectHandler, build_opener
import uuid

from sqlalchemy import select, text
from app import storage as db
from app.deployment import https_url, usable_secret
from app.monitoring import resolve_monitoring, simulated_measurements
from app.public_heatpump import MACHINE_ID as PUBLIC_HEATPUMP_ID, POLL_SECONDS, PublicHeatPumpFeed, retry_after_seconds
from app.telemetry import timestamp

logger = logging.getLogger("equipment.worker")

LEASE_LOCKS = {
    "ingestion_lease": 7081242,
    "notification_lease": 7081244,
    "public_heatpump_lease": 7081246,
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        # A redirect must not forward signed equipment data to another receiver
        # or downgrade transport encryption.
        return None


class IngestionWorker:
    def __init__(self, service):
        self.service = service
        self.owner = uuid.uuid4().hex
        self.stop_event = threading.Event()
        self.thread = None
        self.notification_thread = None
        self.public_heatpump_thread = None

    def _lease_row(self, connection, key):
        query = select(db.state).where(db.state.c.key == key)
        if self.service.engine.dialect.name == "postgresql":
            query = query.with_for_update()
        return connection.execute(query).mappings().first()

    def _claim(self, key="ingestion_lease", lease_seconds=10, *, renew=True):
        service = self.service
        with service.transaction() as connection:
            if service.engine.dialect.name == "postgresql":
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LEASE_LOCKS[key]})
            row = self._lease_row(connection, key)
            now = timestamp(service.clock())
            if row:
                lease = json.loads(row["value"])
                if lease["until"] > now and (not renew or lease["owner"] != self.owner):
                    return False
            value = self._lease_value(lease_seconds)
            if row:
                connection.execute(db.state.update().where(db.state.c.key == key).values(value=value))
            else:
                connection.execute(db.state.insert().values(key=key, value=value))
            return True

    def _lease_value(self, lease_seconds=10):
        return json.dumps({"owner": self.owner, "until": timestamp(self.service.clock() + timedelta(seconds=lease_seconds))})

    def _owns_ingestion(self, connection):
        row = self._lease_row(connection, "ingestion_lease")
        if not row:
            return False
        lease = json.loads(row["value"])
        if lease["owner"] != self.owner or lease["until"] <= timestamp(self.service.clock()):
            return False
        connection.execute(db.state.update().where(db.state.c.key == "ingestion_lease").values(value=self._lease_value()))
        return True

    def _produce_sample(self, machine_id):
        service = self.service
        # Ownership check, sequence allocation and sample insertion share one
        # transaction. A resumed expired worker cannot commit an old sequence.
        with service.transaction() as connection:
            if not self._owns_ingestion(connection):
                return False
            asset = service._asset(connection, machine_id, lock=True)
            control = connection.execute(select(db.controls).where(db.controls.c.machine_id == machine_id)).mappings().first()
            if not control or control["paused"] or asset["data_source"] != "simulator":
                return True
            last = connection.execute(select(db.latest.c.measured_at).where(db.latest.c.machine_id == machine_id).order_by(db.latest.c.measured_at.desc()).limit(1)).scalar_one_or_none()
            profile, definitions = resolve_monitoring(service.configuration, asset)
            if last and (service.clock() - datetime.fromisoformat(last)).total_seconds() < profile["sample_interval_seconds"]:
                return True
            sequence = control["sequence"] + 1
            if "monitoring" in asset:
                metrics = simulated_measurements(asset, control["scenario"])
            else:
                offset = int(hashlib.sha256(machine_id.encode()).hexdigest()[:4], 16)
                metrics = {}
                for index, metric in enumerate(profile["metrics"]):
                    definition = definitions[metric]
                    baseline = definition["simulation_value"]
                    value = baseline + math.sin(sequence / 7 + offset + index) * abs(baseline) * 0.025
                    if metric == "Temperature" and control["scenario"] == "high_temperature":
                        value = 92.0
                    metrics[metric] = {"value": round(value, 3), "unit": definition["unit"]}
            now = timestamp(service.clock())
            service._ingest({"machine_id": machine_id, "source": "simulator", "sample_id": f"sim-{sequence}", "measured_at": now, "metrics": metrics}, now, connection=connection)
            connection.execute(db.controls.update().where(db.controls.c.machine_id == machine_id).values(sequence=sequence))
        return True

    def tick(self):
        service = self.service
        if not self._claim():
            return
        service.check_freshness()
        if os.getenv("TELEMETRY_MODE", "simulation") == "simulation":
            with service.read_transaction() as connection:
                machine_ids = connection.execute(service.monitored_assets().with_only_columns(db.assets.c.id)).scalars().all()
            for machine_id in machine_ids:
                if not self._produce_sample(machine_id):
                    return
        service.check_freshness()
        with service.transaction() as connection:
            if not self._owns_ingestion(connection):
                return
            now = timestamp(service.clock())
            row = connection.execute(select(db.state).where(db.state.c.key == "worker_heartbeat")).first()
            if row:
                connection.execute(db.state.update().where(db.state.c.key == "worker_heartbeat").values(value=now))
            else:
                connection.execute(db.state.insert().values(key="worker_heartbeat", value=now))

    def deliver_notifications(self, sender=None, enforce_lease=False):
        destination = os.getenv("ALARM_WEBHOOK_URL", "")
        if not destination and sender is None:
            return
        if sender is None and (not https_url(destination) or not usable_secret(os.getenv("ALARM_WEBHOOK_SECRET", ""))):
            raise ValueError("Alarm webhooks require an HTTPS receiver and a configured signing secret.")
        now = timestamp(self.service.clock())
        with self.service.read_transaction() as connection:
            due = select(db.outbox).where(
                db.outbox.c.delivered_at.is_(None),
                db.outbox.c.next_attempt_at <= now,
                db.outbox.c.attempts < 8,
                self.service.monitored_notifications(),
            ).order_by(db.outbox.c.next_attempt_at, db.outbox.c.id).limit(5)
            pending = [dict(row) for row in connection.execute(due).mappings()]
        for event in pending:
            if enforce_lease and not self._claim("notification_lease"):
                return
            error = None
            try:
                if sender:
                    sender(event)
                else:
                    body = json.dumps(event["payload"]).encode()
                    signature = hmac.new(os.environ["ALARM_WEBHOOK_SECRET"].encode(), body, hashlib.sha256).hexdigest()
                    request = Request(destination, data=body, headers={"Content-Type": "application/json", "Idempotency-Key": event["id"], "X-Equipment-Signature": signature}, method="POST")
                    with build_opener(NoRedirect()).open(request, timeout=3) as response:
                        if not 200 <= response.status < 300:
                            raise OSError("Notification receiver rejected the event.")
            except Exception as exception:
                error = type(exception).__name__
                logger.warning("alarm_notification_failed event_id=%s attempt=%s", event["id"], event["attempts"] + 1)
            with self.service.transaction() as connection:
                connection.execute(db.outbox.update().where(db.outbox.c.id == event["id"], db.outbox.c.delivered_at.is_(None), db.outbox.c.attempts == event["attempts"]).values(attempts=event["attempts"] + 1, last_error=error, delivered_at=timestamp(self.service.clock()) if error is None else None, next_attempt_at=timestamp(self.service.clock() + timedelta(seconds=min(3600, 2 ** (event["attempts"] + 1))))))

    def start(self):
        self.tick()
        self.thread = threading.Thread(target=self._run, name="equipment-ingestion", daemon=True)
        self.thread.start()
        if os.getenv("ALARM_WEBHOOK_URL"):
            self.notification_thread = threading.Thread(target=self._run_notifications, name="equipment-notifications", daemon=True)
            self.notification_thread.start()
        if os.getenv("PUBLIC_HEATPUMP_ENABLED", "false").lower() == "true":
            self.public_heatpump_thread = threading.Thread(target=self._run_public_heatpump, name="equipment-public-heatpump", daemon=True)
            self.public_heatpump_thread.start()

    def _run(self):
        while not self.stop_event.wait(1):
            try:
                self.tick()
            except Exception:
                logger.exception("ingestion_cycle_failed")

    def _run_notifications(self):
        while not self.stop_event.wait(1):
            try:
                if self._claim("notification_lease"):
                    self.deliver_notifications(enforce_lease=True)
            except Exception:
                logger.exception("notification_cycle_failed")

    def _run_public_heatpump(self):
        feed = PublicHeatPumpFeed(self.service)
        key = "public_heatpump_lease"
        delay = 0
        while not self.stop_event.wait(min(delay, 86400)):
            delay = POLL_SECONDS
            try:
                if not self._claim(key, lease_seconds=POLL_SECONDS, renew=False):
                    delay = 15
                    continue
            except Exception:
                logger.exception("public_heatpump_lease_failed")
                continue

            try:
                imported = feed.poll()
                if imported:
                    logger.info("public_heatpump_imported machine_id=%s samples=%s", PUBLIC_HEATPUMP_ID, imported)
            except Exception as error:
                delay = POLL_SECONDS * 2
                if isinstance(error, HTTPError):
                    delay = max(delay, retry_after_seconds(error, self.service.clock()))
                    error.close()
                    logger.warning("public_heatpump_http_failed status=%s retry_seconds=%s", error.code, delay)
                else:
                    logger.exception("public_heatpump_cycle_failed")
                try:
                    self._claim(key, lease_seconds=delay)
                except Exception:
                    logger.exception("public_heatpump_backoff_lease_failed")

    def stop(self):
        self.stop_event.set()
        for thread in (self.thread, self.notification_thread, self.public_heatpump_thread):
            if thread:
                thread.join(timeout=20)
        # Keep the public poll lease until expiry so a redeploy cannot reset its cooldown.
        with self.service.transaction() as connection:
            for key in ("ingestion_lease", "notification_lease"):
                row = self._lease_row(connection, key)
                if row and json.loads(row["value"])["owner"] == self.owner:
                    connection.execute(db.state.delete().where(db.state.c.key == key))
