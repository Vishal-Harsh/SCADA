from collections import defaultdict, deque
from contextlib import asynccontextmanager
import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
import time
import uuid

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import security
from app.api import router
from app.deployment import deployment_issues, usable_secret
from app.migration import import_legacy
from app.observability import configure_observability
from app.readings_generator import DEMO_ASSET
from app.telemetry import TelemetryService
from app.worker import IngestionWorker


class StructuredFormatter(logging.Formatter):
    def format(self, record):
        entry = {"level": record.levelname, "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


handler = logging.StreamHandler()
handler.setFormatter(StructuredFormatter())
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), handlers=[handler], force=True)
logger = logging.getLogger("equipment.http")


def start_hosted_pump_demo(telemetry):
    if os.getenv("HOSTED_PUMP_DEMO") != "true":
        return None
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        logger.warning("hosted_pump_demo_disabled: telemetry mode must be simulation")
        return None
    if not usable_secret(os.getenv("INGESTION_API_KEY", "")):
        logger.error("hosted_pump_demo_disabled: ingestion key is missing or invalid")
        return None
    try:
        telemetry.add_asset(DEMO_ASSET, "hosted-pump-demo")
    except ValueError:
        with telemetry.read_transaction() as connection:
            existing = telemetry._asset(connection, DEMO_ASSET["id"])
        if any(existing.get(key) != value for key, value in DEMO_ASSET.items()):
            logger.error("hosted_pump_demo_disabled: demo machine ID already belongs to a different asset")
            return None
    return subprocess.Popen(
        [sys.executable, "-m", "app.readings_generator", "hosted-demo"],
        env={key: os.environ[key] for key in (
            "HOSTED_PUMP_DEMO", "TELEMETRY_MODE", "PORT", "INGESTION_API_KEY",
            "PATH", "PYTHONPATH", "SYSTEMROOT", "WINDIR",
        ) if key in os.environ},
    )


def stop_hosted_pump_demo(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@asynccontextmanager
async def lifespan(app):
    issues = deployment_issues()
    if issues:
        raise RuntimeError("Invalid deployment configuration: " + "; ".join(f"{item.setting}: {item.message}" for item in issues))
    telemetry = await asyncio.to_thread(TelemetryService)
    app.state.telemetry = telemetry
    legacy = Path(os.getenv("SCADA_DB_FILE", Path(__file__).resolve().parent / "data" / "pump_monitor.sqlite3"))
    result = await asyncio.to_thread(import_legacy, telemetry, legacy)
    logger.info("legacy_import %s", result)
    worker = IngestionWorker(telemetry)
    app.state.worker = worker
    if os.getenv("INGESTION_WORKER_ENABLED", "true") == "true":
        await asyncio.to_thread(worker.start)
    demo_process = None
    try:
        demo_process = await asyncio.to_thread(start_hosted_pump_demo, telemetry)
        yield
    finally:
        await asyncio.to_thread(stop_hosted_pump_demo, demo_process)
        await asyncio.to_thread(worker.stop)
        telemetry.engine.dispose()


app = FastAPI(title="Equipment Operations API", version="2.0.0", lifespan=lifespan,
              description="Read-only equipment monitoring, validated ingestion and persistent alarm workflows.")
origins = [origin.strip() for origin in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if origin.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type", "X-Ingestion-Key"],
                   expose_headers=["Content-Disposition", "X-Request-ID"])
windows = defaultdict(deque)


@app.middleware("http")
async def request_context(request, call_next):
    request_id = uuid.uuid4().hex
    started = time.monotonic()
    client = request.client.host if request.client else "unknown"
    if request.url.path.startswith("/api/"):
        window = windows[client]
        while window and started - window[0] >= 60:
            window.popleft()
        if len(window) >= 600:
            return JSONResponse({"detail": "Request limit reached. Try again shortly."}, status_code=429, headers={"Retry-After": "60", "X-Request-ID": request_id})
        window.append(started)
        if len(windows) > 5000:
            for address, entries in list(windows.items()):
                if not entries or started - entries[-1] >= 60:
                    windows.pop(address, None)
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed request_id=%s", request_id)
        response = JSONResponse({"detail": "The operation failed. Use the request ID to locate the server log.", "request_id": request_id}, status_code=500)
    response.headers.update({"X-Request-ID": request_id, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "strict-origin-when-cross-origin", "Cache-Control": "no-store"})
    logger.info("request_complete request_id=%s method=%s path=%s status=%s duration_ms=%.1f", request_id, request.method, request.url.path, response.status_code, (time.monotonic() - started) * 1000)
    return response


app.include_router(router, prefix="/api")
configure_observability(app)


@app.get("/")
def root():
    return {"application": "Equipment Operations", "version": "2.0.0", "docs": "/docs"}


@app.get("/health")
def health():
    try:
        status = app.state.telemetry.health()
        ready = status["worker"] == "running" and security.authentication_is_configured()
        return JSONResponse({"status": "ok" if ready else "degraded", **status}, status_code=200 if ready else 503)
    except Exception:
        logger.exception("health_check_failed")
        return JSONResponse({"status": "unavailable"}, status_code=503)
