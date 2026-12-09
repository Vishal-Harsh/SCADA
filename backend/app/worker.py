"""One leased ingestion supervisor; no browser is required for simulation or alarms."""
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import logging
import math
import os
import threading
from urllib.request import Request, urlopen
import uuid

from sqlalchemy import select
from app import storage as db
from app.telemetry import timestamp

logger = logging.getLogger("equipment.worker")


class IngestionWorker:
    def __init__(self, service):
        self.service = service
        self.owner = uuid.uuid4().hex
        self.stop_event = threading.Event()
        self.thread = None

    def _claim(self):
        service = self.service
        with service.transaction() as connection:
            query = select(db.state).where(db.state.c.key == "ingestion_lease")
            if service.engine.dialect.name == "postgresql":
                # Serializes the first creation of the lease, too.
                from sqlalchemy import text
                connection.execute(text("SELECT pg_advisory_xact_lock(7081242)"))
                query = query.with_for_update()
            row = connection.execute(query).mappings().first()
            now = timestamp(service.clock())
            if row:
                lease = json.loads(row["value"])
                if lease["owner"] != self.owner and lease["until"] > now:
                    return False
            value = json.dumps({"owner": self.owner, "until": timestamp(service.clock() + timedelta(seconds=10))})
            if row:
                connection.execute(db.state.update().where(db.state.c.key == "ingestion_lease").values(value=value))
            else:
                connection.execute(db.state.insert().values(key="ingestion_lease", value=value))
            return True

    def tick(self):
        service = self.service
        if not self._claim():
            return
        service.check_freshness()
        if os.getenv("TELEMETRY_MODE", "simulation") == "simulation":
            with service.engine.connect() as connection:
                controls = [dict(r) for r in connection.execute(select(db.controls)).mappings()]
            for control in controls:
                if control["paused"]:
                    continue
                with service.engine.connect() as connection:
                    asset = service._asset(connection, control["machine_id"])
                    last = connection.execute(select(db.latest.c.measured_at).where(db.latest.c.machine_id == asset["id"]).order_by(db.latest.c.measured_at.desc()).limit(1)).scalar_one_or_none()
                if asset["data_source"] != "simulator":
                    continue
                profile = service.configuration["profiles"][asset["profile"]]
                if last and (service.clock() - datetime.fromisoformat(last)).total_seconds() < profile["sample_interval_seconds"]:
                    continue
                sequence = control["sequence"] + 1
                with service.transaction() as connection:
                    connection.execute(db.controls.update().where(db.controls.c.machine_id == asset["id"]).values(sequence=sequence))
                offset = int(hashlib.sha256(asset["id"].encode()).hexdigest()[:4], 16)
                metrics = {}
                for index, metric in enumerate(profile["metrics"]):
                    definition = service.configuration["metrics"][metric]
                    baseline = definition["simulation_value"]
                    value = baseline + (math.sin(sequence / 7 + offset + index) * abs(baseline) * 0.025)
                    if metric == "Temperature" and control["scenario"] == "high_temperature":
                        value = 92.0
                    metrics[metric] = {"value": round(value, 3), "unit": definition["unit"]}
                service.ingest({"machine_id": asset["id"], "source": "simulator", "sample_id": f"sim-{sequence}", "measured_at": timestamp(service.clock()), "metrics": metrics})
        service.check_freshness()
        self.deliver_notifications()
        with service.transaction() as connection:
            now = timestamp(service.clock())
            row = connection.execute(select(db.state).where(db.state.c.key == "worker_heartbeat")).first()
            if row:
                connection.execute(db.state.update().where(db.state.c.key == "worker_heartbeat").values(value=now))
            else:
                connection.execute(db.state.insert().values(key="worker_heartbeat", value=now))

    def deliver_notifications(self, sender=None):
        destination = os.getenv("ALARM_WEBHOOK_URL", "")
        if not destination and sender is None:
            return
        if destination and not destination.startswith("https://"):
            raise ValueError("Alarm webhooks require HTTPS.")
        now = timestamp(self.service.clock())
        with self.service.engine.connect() as connection:
            pending = [dict(r) for r in connection.execute(select(db.outbox).where(db.outbox.c.delivered_at.is_(None), db.outbox.c.next_attempt_at <= now, db.outbox.c.attempts < 8).limit(5)).mappings()]
        for event in pending:
            error = None
            try:
                if sender:
                    sender(event)
                else:
                    body = json.dumps(event["payload"]).encode()
                    signature = hmac.new(os.getenv("ALARM_WEBHOOK_SECRET", "").encode(), body, hashlib.sha256).hexdigest()
                    request = Request(destination, data=body, headers={"Content-Type": "application/json", "Idempotency-Key": event["id"], "X-Equipment-Signature": signature}, method="POST")
                    with urlopen(request, timeout=1) as response:
                        if not 200 <= response.status < 300:
                            raise OSError("Notification receiver rejected the event.")
            except Exception as exception:
                error = type(exception).__name__
                logger.warning("alarm_notification_failed event_id=%s attempt=%s", event["id"], event["attempts"] + 1)
            with self.service.transaction() as connection:
                connection.execute(db.outbox.update().where(db.outbox.c.id == event["id"]).values(attempts=event["attempts"] + 1, last_error=error, delivered_at=now if error is None else None, next_attempt_at=timestamp(self.service.clock() + timedelta(seconds=min(3600, 2 ** (event["attempts"] + 1))))))

    def start(self):
        self.tick()
        self.thread = threading.Thread(target=self._run, name="equipment-ingestion", daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop_event.wait(1):
            try:
                self.tick()
            except Exception:
                logger.exception("ingestion_cycle_failed")

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=10)
        with self.service.transaction() as connection:
            row = connection.execute(select(db.state).where(db.state.c.key == "ingestion_lease")).mappings().first()
            if row and json.loads(row["value"])["owner"] == self.owner:
                connection.execute(db.state.delete().where(db.state.c.key == "ingestion_lease"))
