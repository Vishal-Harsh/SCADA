"""Versioned operational schema. Legacy SQLite tables are never dropped."""
import os
from pathlib import Path

from sqlalchemy import (JSON, Boolean, Column, Float, Index, Integer, MetaData,
                        String, Table, Text, UniqueConstraint, create_engine, event, select)
from sqlalchemy.pool import StaticPool

metadata = MetaData()
migrations = Table("schema_migrations", metadata, Column("version", Integer, primary_key=True))
assets = Table("assets", metadata, Column("id", String(80), primary_key=True),
               Column("configuration", JSON, nullable=False))
samples = Table("telemetry_samples", metadata, Column("id", String(64), primary_key=True),
                Column("source", String(80), nullable=False), Column("sample_id", String(160), nullable=False),
                Column("machine_id", String(80), nullable=False), Column("measured_at", String(40), nullable=False),
                Column("received_at", String(40), nullable=False), Column("fingerprint", String(64), nullable=False),
                UniqueConstraint("source", "machine_id", "sample_id", name="uq_source_sample"))
readings = Table("metric_readings", metadata, Column("id", Integer, primary_key=True),
                 Column("sample_key", String(64), nullable=False), Column("machine_id", String(80), nullable=False),
                 Column("metric", String(80), nullable=False), Column("value", Float, nullable=False),
                 Column("unit", String(30), nullable=False), Column("measured_at", String(40), nullable=False),
                 Column("received_at", String(40), nullable=False))
Index("ix_reading_machine_metric_time", readings.c.machine_id, readings.c.metric, readings.c.measured_at)
latest = Table("metric_latest", metadata, Column("machine_id", String(80), primary_key=True),
               Column("metric", String(80), primary_key=True), Column("value", Float, nullable=False),
               Column("unit", String(30), nullable=False), Column("measured_at", String(40), nullable=False),
               Column("received_at", String(40), nullable=False))
rules = Table("rule_state", metadata, Column("machine_id", String(80), primary_key=True),
              Column("rule_id", String(100), primary_key=True), Column("pending_since", String(40)),
              Column("recovering_since", String(40)))
alarms = Table("equipment_alarms", metadata, Column("id", String(64), primary_key=True),
               Column("machine_id", String(80), nullable=False), Column("rule_id", String(100), nullable=False),
               Column("metric", String(80), nullable=False), Column("severity", String(20), nullable=False),
               Column("message", Text, nullable=False), Column("value", Float), Column("unit", String(30)),
               Column("raised_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False),
               Column("acknowledged_at", String(40)), Column("acknowledged_by", String(160)),
               Column("cleared_at", String(40)), Column("recovery_at", String(40)))
Index("ix_equipment_alarm_time", alarms.c.raised_at)
transitions = Table("alarm_transitions", metadata, Column("id", String(64), primary_key=True),
                    Column("alarm_id", String(64), nullable=False), Column("kind", String(30), nullable=False),
                    Column("occurred_at", String(40), nullable=False), Column("actor", String(160)),
                    Column("details", Text, nullable=False))
outbox = Table("notification_outbox", metadata, Column("id", String(64), primary_key=True),
               Column("payload", JSON, nullable=False), Column("attempts", Integer, nullable=False),
               Column("next_attempt_at", String(40), nullable=False), Column("delivered_at", String(40)),
               Column("last_error", Text))
controls = Table("simulation_controls", metadata, Column("machine_id", String(80), primary_key=True),
                 Column("paused", Boolean, nullable=False), Column("scenario", String(30), nullable=False),
                 Column("sequence", Integer, nullable=False))
rejections = Table("ingestion_rejections", metadata, Column("id", String(64), primary_key=True),
                   Column("machine_id", String(80)), Column("sample_id", String(160)),
                   Column("received_at", String(40), nullable=False), Column("reason", Text, nullable=False))
state = Table("service_state", metadata, Column("key", String(100), primary_key=True), Column("value", Text))


def database_engine(url=None):
    if url is None:
        default_path = Path(__file__).resolve().parent / "data" / "equipment.sqlite3"
        url = os.getenv("DATABASE_URL") or f"sqlite:///{default_path.as_posix()}"
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    options = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if url.endswith(":memory:"):
            options["poolclass"] = StaticPool
    engine = create_engine(url, **options)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def sqlite_settings(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=30000")
    return engine


def migrate(engine):
    # Every future schema change gets its own numbered migration, not an
    # assumption that create_all modifies an existing table.
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            from sqlalchemy import text
            connection.execute(text("SELECT pg_advisory_xact_lock(7081241)"))
        metadata.create_all(connection)
        if connection.execute(select(migrations.c.version).where(migrations.c.version == 1)).first() is None:
            connection.execute(migrations.insert().values(version=1))
