"""Fleet API. Reads never advance the simulator or evaluate alarm rules."""
import hmac
import asyncio
import json
import os
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from sqlalchemy.exc import SQLAlchemyError

from app import security
from app.backup import export_backup, restore_backup, save_snapshot
from app.deployment import usable_secret
from app.monitoring import MonitoringConfiguration

router = APIRouter()


def service(request: Request):
    return request.app.state.telemetry


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Login(StrictModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class Measurement(StrictModel):
    value: FiniteFloat
    unit: str = Field(min_length=1, max_length=30)


class Sample(StrictModel):
    machine_id: str = Field(min_length=1, max_length=80)
    source: str = Field(min_length=1, max_length=80)
    sample_id: str = Field(min_length=1, max_length=160)
    measured_at: str = Field(min_length=10, max_length=40)
    metrics: dict[str, Measurement] = Field(min_length=1, max_length=100)


class SimulationChange(StrictModel):
    paused: bool
    scenario: str = Field(pattern=r"^(normal|high_temperature|threshold-(?:[0-9]|1[0-9]))$")


class Asset(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    name: str = Field(min_length=1, max_length=80)
    profile: str = Field(min_length=1, max_length=80)
    equipment_name: str = Field(min_length=1, max_length=160)
    location: str = Field(min_length=1, max_length=160)
    service: str = Field(default="Unspecified", max_length=160)
    manufacturer: str = Field(default="Unspecified", max_length=160)
    model: str = Field(default="Unspecified", max_length=160)
    data_source: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$", default="simulator")
    monitoring: MonitoringConfiguration | None = None


class MonitoringUpdate(StrictModel):
    revision: int = Field(ge=1)
    monitoring: MonitoringConfiguration


@router.get("/auth/config")
def auth_configuration():
    return {"mode": os.getenv("AUTH_MODE", "local"), "authority": os.getenv("OIDC_ISSUER", ""),
            "client_id": os.getenv("OIDC_CLIENT_ID", ""), "scope": os.getenv("OIDC_SCOPE", "openid profile"),
            "audience": os.getenv("OIDC_AUDIENCE", "")}


@router.post("/auth/login")
def login(body: Login, request: Request):
    return security.login(body.username, body.password, security.client_address(request))


@router.get("/auth/me")
def me(user=Depends(security.current_user)):
    return user


@router.get("/fleet")
def fleet(request: Request, _user=Depends(security.current_user)):
    return {**service(request).snapshot(), "simulation_enabled": os.getenv("TELEMETRY_MODE", "simulation") == "simulation"}


@router.get("/machines/{machine_id}/history")
def history(machine_id: str, request: Request, metric: str = Query(max_length=80), hours: int = Query(default=24, ge=1, le=8760), _user=Depends(security.current_user)):
    try:
        return service(request).history(machine_id, metric, hours)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/alarms/{alarm_id}/history")
def alarm_history(alarm_id: str, request: Request, _user=Depends(security.current_user)):
    return service(request).alarm_history(alarm_id)


@router.post("/alarms/{alarm_id}/acknowledge")
def acknowledge(alarm_id: str, request: Request, user=Depends(security.operator_user)):
    try:
        service(request).acknowledge(alarm_id, user["username"])
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"message": "Alarm acknowledged. Its condition remains active until valid readings confirm recovery."}


@router.post("/ingest")
def ingest(body: Sample, request: Request, x_ingestion_key: Annotated[str | None, Header()] = None):
    expected = os.getenv("INGESTION_API_KEY", "")
    if not usable_secret(expected) or not x_ingestion_key or not hmac.compare_digest(expected, x_ingestion_key):
        raise HTTPException(401, "A configured ingestion credential is required.")
    try:
        return service(request).ingest(body.model_dump())
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/machines")
def add_machine(body: Asset, request: Request, user=Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation" and body.data_source == "simulator":
        raise HTTPException(409, "A live deployment requires an approved data source.")
    try:
        service(request).add_asset(body.model_dump(exclude={"monitoring"} if body.monitoring is None else None), user["username"])
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"message": "Machine added to the shared fleet view."}


@router.post("/machines/{machine_id}/monitoring")
def update_monitoring(machine_id: str, body: MonitoringUpdate, request: Request, user=Depends(security.admin_user)):
    try:
        service(request).update_monitoring(machine_id, body.monitoring.model_dump(), body.revision, user["username"])
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"message": "Measurements and alarm limits saved."}


@router.get("/machines/{machine_id}/monitoring/history")
def monitoring_history(machine_id: str, request: Request, _user=Depends(security.admin_user)):
    try:
        return service(request).monitoring_history(machine_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/machines/{machine_id}/simulation")
def simulation(machine_id: str, body: SimulationChange, request: Request, user=Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        raise HTTPException(403, "Simulation is disabled for this deployment.")
    try:
        service(request).set_simulation(machine_id, body.paused, body.scenario, user["username"])
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"message": "Simulation updated. Allow the configured trigger or recovery duration for alarms to change."}


@router.get("/admin/status")
def admin_status(request: Request, _user=Depends(security.admin_user)):
    return {**service(request).health(), "mode": os.getenv("TELEMETRY_MODE", "simulation"),
            "authentication": os.getenv("AUTH_MODE", "local"), "webhook_configured": bool(os.getenv("ALARM_WEBHOOK_URL"))}


@router.get("/admin/backup")
def backup(request: Request, _user=Depends(security.admin_user)):
    document = export_backup(service(request))
    return JSONResponse(document, headers={"Content-Disposition": 'attachment; filename="equipment-backup.json"', "Cache-Control": "no-store"})


@router.post("/admin/snapshot")
def snapshot(request: Request, _user=Depends(security.admin_user)):
    path = save_snapshot(service(request))
    return {"message": f"Snapshot saved: {path.name}. Keep a copy outside this machine."}


@router.post("/admin/restore")
async def restore(request: Request, file: UploadFile, _user=Depends(security.admin_user)):
    content = await file.read(64 * 1024 * 1024 + 1)
    if len(content) > 64 * 1024 * 1024:
        raise HTTPException(413, "Backup exceeds the 64 MB upload limit. Use database-native recovery for larger datasets.")
    try:
        document = json.loads(content)
        if not isinstance(document, dict):
            raise ValueError("Choose an equipment JSON backup.")
        return await asyncio.to_thread(restore_backup, service(request), document)
    except (ValueError, TypeError, KeyError, SQLAlchemyError) as error:
        raise HTTPException(422, "Backup validation failed. The operational state was not replaced.") from error
