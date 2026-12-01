from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.controllers import sensor_controller
from app import security
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import logging
import os
import time
import uuid

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("pump_monitor.http")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    sensor_controller.start_ml_model_load()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Equipment Condition Monitor API",
    description="Configuration-driven equipment telemetry, condition trends, threshold alarms, and advisory predictions.",
    version="1.2.0"
)

allowed_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if origin.strip()
]

# Enable CORS for Next.js frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-Request-ID"],
)

# Per-process request guard for the single-container starter deployment.
_request_windows: dict[str, deque[float]] = defaultdict(deque)
_RATE_WINDOW_SECONDS = 60
_RATE_LIMIT_PER_CLIENT = 600

@app.middleware("http")
async def operational_middleware(request, call_next):
    request_id = uuid.uuid4().hex
    started = time.perf_counter()
    client = request.client.host if request.client else "unknown"
    if request.url.path.startswith("/api/"):
        now = time.monotonic()
        if request.url.path == "/api/upload":
            rate_key, rate_limit = f"{client}:upload", 5
        else:
            rate_key, rate_limit = f"{client}:api", _RATE_LIMIT_PER_CLIENT
        requests = _request_windows[rate_key]
        while requests and now - requests[0] >= _RATE_WINDOW_SECONDS:
            requests.popleft()
        if len(requests) >= rate_limit:
            return JSONResponse(
                status_code=429,
                content={"detail": "Request limit reached. Try again shortly.", "request_id": request_id},
                headers={
                    "X-Request-ID": request_id,
                    "Retry-After": "60",
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Referrer-Policy": "strict-origin-when-cross-origin",
                },
            )
        requests.append(now)
        if len(_request_windows) > 5000:
            for address, window in list(_request_windows.items()):
                while window and now - window[0] >= _RATE_WINDOW_SECONDS:
                    window.popleft()
                if not window:
                    _request_windows.pop(address, None)
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
        raise
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path in {"/api/auth/login", "/api/admin/backup", "/api/admin/restore"}:
        response.headers["Cache-Control"] = "no-store"
    logger.info(
        "request_complete request_id=%s method=%s path=%s status=%s duration_ms=%.1f client=%s",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - started) * 1000,
        client,
    )
    return response

# Include the API router
app.include_router(sensor_controller.router, prefix="/api")
data_service = sensor_controller.data_service

@app.get("/")
def read_root():
    return {
        "status": "Online",
        "description": "Equipment monitoring API using simulated telemetry unless connected to an approved read-only data source.",
        "endpoints": {
            "docs": "/docs",
            "current_telemetry": "/api/sensors/current",
            "historical_telemetry": "/api/sensors/history",
            "dashboard_analytics": "/api/analytics",
            "alerts": "/api/alerts",
            "ml_prediction": "/api/predict"
        }
    }

@app.get("/health")
def health_check():
    dataset = data_service.get_health()
    model_state = sensor_controller.get_ml_status()
    authentication_configured = security.authentication_is_configured()
    ready = (
        dataset["dataset_loaded"]
        and dataset["database_integrity"]
        and dataset["backup_storage_ready"]
        and authentication_configured
    )
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ok" if ready else "degraded",
            "mode": os.getenv("TELEMETRY_MODE", "simulation"),
            "dataset": dataset,
            "model_ready": model_state == "ready",
            "model_state": model_state,
            "authentication_configured": authentication_configured,
        },
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=os.getenv("RELOAD", "false").lower() == "true",
    )
