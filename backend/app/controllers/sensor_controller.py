from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from typing import List, Dict, Any
import logging
import os
import pickle
import numpy as np
import pandas as pd
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from app.models import schemas
from app import security
from app.services.data_service import SCADADataService
from app.equipment import get_equipment_configuration

router = APIRouter()
data_service = SCADADataService()
logger = logging.getLogger("pump_monitor.data")
MAX_BACKUP_UPLOAD_BYTES = int(os.getenv("SCADA_MAX_BACKUP_UPLOAD_BYTES", str(512 * 1024 * 1024)))

@router.post("/auth/login", response_model=schemas.LoginResponse)
def login(request: schemas.LoginRequest, http_request: Request):
    return security.login(request.username, request.password, security.client_address(http_request))

# Global variable to cache the ML model
ML_MODEL = None
APP_DIR = Path(__file__).resolve().parents[1]
MODEL_PATH = Path(os.getenv("SCADA_MODEL_FILE", APP_DIR / "models" / "model.pkl"))

_model_status = "not_started"


def _load_ml_model():
    global ML_MODEL, _model_status
    try:
        if not MODEL_PATH.is_file():
            _model_status = "missing"
            logger.warning("advisory_model_missing")
            return
        with MODEL_PATH.open("rb") as model_file:
            ML_MODEL = pickle.load(model_file)
        _model_status = "ready"
    except Exception:
        _model_status = "failed"
        logger.exception("advisory_model_load_failed")


def start_ml_model_load():
    global _model_status
    if _model_status == "not_started":
        _model_status = "loading"
        Thread(target=_load_ml_model, name="scada-advisory-model", daemon=True).start()


def get_ml_status():
    return _model_status


def get_ml_model():
    return ML_MODEL

@router.get("/sensors/current", response_model=List[schemas.SensorReading])
def get_current_sensors(_user: dict = Depends(security.current_user)):
    readings = data_service.get_current_readings()
    if not readings:
        raise HTTPException(status_code=404, detail="No sensor data found. Ensure CSV is generated.")
    return readings

@router.get("/sensors/history", response_model=List[schemas.SensorReading])
def get_sensor_history(limit: int = 50, _user: dict = Depends(security.current_user)):
    limit = max(1, min(limit, 500))
    readings = data_service.get_historical_readings(limit)
    if not readings:
        raise HTTPException(status_code=404, detail="No historical sensor data found.")
    return readings

@router.get("/analytics", response_model=schemas.DashboardStats)
def get_dashboard_analytics(_user: dict = Depends(security.current_user)):
    return data_service.get_analytics()

@router.get("/alerts", response_model=List[schemas.AlertLog])
def get_active_alerts(_user: dict = Depends(security.current_user)):
    return data_service.get_alerts()

@router.post("/alerts/{alarm_id}/acknowledge")
def acknowledge_alert(alarm_id: int, user: dict = Depends(security.current_user)):
    if not data_service.acknowledge_alarm(alarm_id, user["username"]):
        raise HTTPException(status_code=409, detail="This alarm is already acknowledged or cleared.")
    return {"message": "Alarm acknowledged.", "alarm_id": alarm_id, "acknowledged_by": user["username"]}

@router.get("/equipment/configuration")
def equipment_configuration(_user: dict = Depends(security.current_user)):
    return get_equipment_configuration()

@router.get("/telemetry/status")
def telemetry_status(_user: dict = Depends(security.current_user)):
    status = data_service.get_telemetry_status()
    data_service.sync_alarm_events(data_service._last_current_readings)
    return status

@router.post("/telemetry/simulation/pause")
def pause_simulated_telemetry(_user: dict = Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        raise HTTPException(status_code=409, detail="Feed controls are only available in simulation mode.")
    data_service.set_feed_paused(True)
    return {"message": "Simulated telemetry paused.", **data_service.get_telemetry_status()}

@router.post("/telemetry/simulation/resume")
def resume_simulated_telemetry(_user: dict = Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        raise HTTPException(status_code=409, detail="Feed controls are only available in simulation mode.")
    data_service.set_feed_paused(False)
    readings = data_service.get_current_readings()
    return {"message": "Simulated telemetry resumed.", **data_service.get_telemetry_status(), "machines_reporting": len(readings)}

@router.post("/demo/alarms")
def trigger_demo_alarm(_user: dict = Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        raise HTTPException(status_code=409, detail="Demo alarms are only available in simulation mode.")
    return {"message": "A test alarm was added to event history.", "alarm_id": data_service.create_demo_alarm()}

@router.post("/demo/alarms/{alarm_id}/clear")
def clear_demo_alarm(alarm_id: int, _user: dict = Depends(security.admin_user)):
    if os.getenv("TELEMETRY_MODE", "simulation") != "simulation":
        raise HTTPException(status_code=409, detail="Demo alarms are only available in simulation mode.")
    try:
        data_service.clear_demo_alarm(alarm_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"message": "The simulated condition was cleared. The event remains in history."}

@router.post("/predict", response_model=schemas.PredictResponse)
def predict_failure(request: schemas.PredictRequest, _user: dict = Depends(security.current_user)):
    model = get_ml_model()
    if model is None:
        detail = (
            "The advisory model is still loading. Try again shortly."
            if get_ml_status() == "loading"
            else "The advisory model is unavailable."
        )
        raise HTTPException(status_code=503, detail=detail)
        
    # Input data array for prediction
    features = np.array([[
        request.Temperature,
        request.Pressure,
        request.Vibration,
        request.Voltage,
        request.Current
    ]])
    
    try:
        # Get probability of class 1 (Fault)
        class_labels = list(model.classes_)
        fault_index = class_labels.index(1) if 1 in class_labels else None
        if fault_index is None:
            raise ValueError("The configured model has no fault class (1).")
        prob = model.predict_proba(features)[0][fault_index]
        
        # Round failure probability to percent
        failure_prob_pct = round(float(prob) * 100, 2)
        
        # Determine status and recommendation
        if failure_prob_pct < 20.0:
            status = "Healthy"
            rec = "No elevated model score for this reading. Continue routine checks and use the equipment manufacturer's limits."
        elif failure_prob_pct < 60.0:
            status = "Warning"
            rec = "Review the recent trend and inspect the pump during the next planned maintenance window."
        else:
            status = "Critical"
            rec = "Elevated model score. Verify the sensor readings and follow your site's approved operating and maintenance procedure. This estimate does not control or certify the equipment."
            
        return schemas.PredictResponse(
            failure_probability=failure_prob_pct,
            status=status,
            recommendation=rec
        )
    except Exception:
        logger.exception("prediction_failed")
        raise HTTPException(status_code=500, detail="Prediction could not be completed.")

@router.post("/upload")
async def upload_csv(file: UploadFile = File(...), user: dict = Depends(security.admin_user)):
    if not file.filename or not file.filename.lower().endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are accepted.")

    content = await file.read(20 * 1024 * 1024 + 1)
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CSV file must be 20 MB or smaller.")

    required_columns = ["Time", "Machine", "Temperature", "Pressure", "Vibration", "Voltage", "Current", "Fault"]
    try:
        uploaded_df = pd.read_csv(BytesIO(content))
        missing_columns = sorted(set(required_columns) - set(uploaded_df.columns))
        if missing_columns:
            raise HTTPException(status_code=400, detail=f"CSV is missing required columns: {', '.join(missing_columns)}")
        if len(uploaded_df) > 500_000:
            raise HTTPException(status_code=413, detail="CSV may contain no more than 500,000 readings.")
        uploaded_df = uploaded_df[required_columns].copy()
        uploaded_df["Time"] = pd.to_datetime(uploaded_df["Time"], errors="coerce")
        numeric_columns = ["Temperature", "Pressure", "Vibration", "Voltage", "Current", "Fault"]
        for column in numeric_columns:
            uploaded_df[column] = pd.to_numeric(uploaded_df[column], errors="coerce")
        if uploaded_df.empty or uploaded_df.isna().any().any():
            raise HTTPException(status_code=400, detail="CSV must contain rows with valid timestamps and numeric sensor values.")
        if not np.isfinite(uploaded_df[numeric_columns].to_numpy(dtype=float)).all():
            raise HTTPException(status_code=400, detail="CSV sensor values must be finite numbers.")
        if not uploaded_df["Fault"].isin([0, 1]).all():
            raise HTTPException(status_code=400, detail="Fault values must be 0 or 1.")
        uploaded_df["Time"] = uploaded_df["Time"].dt.strftime("%Y-%m-%d %H:%M:%S")
        uploaded_df["Machine"] = uploaded_df["Machine"].astype(str).str.strip()
        if (uploaded_df["Machine"] == "").any():
            raise HTTPException(status_code=400, detail="Machine names cannot be empty.")
    except HTTPException:
        raise
    except Exception:
        logger.exception("csv_parse_failed filename=%s", file.filename)
        raise HTTPException(status_code=400, detail="Unable to parse CSV. Check the file format and required columns.")

    try:
        data_service.replace_dataset(uploaded_df)
        logger.info(
            "dataset_imported actor=%s rows=%s machines=%s",
            user["username"],
            len(uploaded_df),
            uploaded_df["Machine"].nunique(),
        )
        return {"message": f"Successfully imported sensor CSV: {file.filename}. Stored readings updated."}
    except Exception:
        logger.exception("dataset_import_failed")
        raise HTTPException(status_code=500, detail="The dataset update failed. Check the application log before retrying.")

@router.post("/admin/backup")
def download_database_backup(user: dict = Depends(security.admin_user)):
    try:
        backup = data_service.create_backup()
        path = data_service.get_backup_path(backup["filename"])
        if path is None:
            raise OSError("Created backup could not be found.")
        logger.info("database_backup_created actor=%s filename=%s bytes=%s", user["username"], backup["filename"], backup["size_bytes"])
        return FileResponse(
            path,
            media_type="application/vnd.sqlite3",
            filename=backup["filename"],
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.exception("database_backup_failed")
        raise HTTPException(status_code=500, detail="A database backup could not be created.")

@router.post("/admin/restore")
async def restore_database_backup(file: UploadFile = File(...), user: dict = Depends(security.admin_user)):
    if not file.filename or not file.filename.lower().endswith((".sqlite3", ".db")):
        raise HTTPException(status_code=400, detail="Choose a Pump Monitor SQLite backup (.sqlite3 or .db).")

    try:
        with TemporaryDirectory() as temp_dir:
            snapshot_path = Path(temp_dir) / "uploaded-backup.sqlite3"
            uploaded_bytes = 0
            with snapshot_path.open("wb") as destination:
                while chunk := await file.read(1024 * 1024):
                    uploaded_bytes += len(chunk)
                    if uploaded_bytes > MAX_BACKUP_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Backup file must be {MAX_BACKUP_UPLOAD_BYTES // (1024 * 1024)} MB or smaller.",
                        )
                    destination.write(chunk)
            restored = data_service.restore_from_backup(snapshot_path)
        logger.info(
            "database_backup_restored actor=%s rows=%s machines=%s",
            user["username"],
            restored["row_count"],
            restored["machine_count"],
        )
        return {
            "message": "Backup restored. A snapshot of the previous dataset was saved first.",
            **restored,
        }
    except HTTPException:
        raise
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception:
        logger.exception("database_restore_failed")
        raise HTTPException(status_code=500, detail="The backup restore failed. Check the application log before retrying.")

@router.post("/reset")
def reset_data(user: dict = Depends(security.admin_user)):
    # If the user wants to trigger regeneration
    try:
        from ml.generate_data import generate_scada_data
        with TemporaryDirectory() as temp_dir:
            generated_file = Path(temp_dir) / "simulated_sensor_data.csv"
            generate_scada_data(filepath=generated_file)
            generated_data = pd.read_csv(generated_file)
            data_service.replace_dataset(generated_data)
        logger.info("simulation_dataset_reset actor=%s rows=%s", user["username"], len(generated_data))
        return {"message": "Simulated SCADA dataset reset to default successfully."}
    except Exception:
        logger.exception("simulation_reset_failed")
        raise HTTPException(status_code=500, detail="Reset failed. Check the application log before retrying.")
