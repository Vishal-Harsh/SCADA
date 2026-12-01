# Equipment Condition Monitor

A deployable demonstration app for monitoring a small equipment fleet. It helps a maintenance user review readings, spot profile-based threshold violations, compare recent trends, acknowledge alarms, and explore an illustrative condition score.

> **Data mode: simulation.** The app currently starts from generated readings stored in SQLite. It does not connect to physical equipment or a PLC, and its sample limits and model scores are not validated for operational decisions. Treat alarms and predictions as demonstrations only; follow equipment manufacturers' limits and site procedures.

## What it does

- Shows a configurable fleet view with five pump profiles (`MC_01`–`MC_05`) and one motor profile (`MT_01`).
- Reads equipment types, visible metrics, and alarm rules from `backend/app/equipment_config.json`; adding another configured asset does not require a new dashboard page.
- Plots recent temperature, pressure, and vibration history.
- Raises profile-based alarms, supports operator acknowledgement, records condition clearing, and keeps the event history in SQLite.
- In simulation mode, administrators can pause/resume the feed to demonstrate stale-data warnings and create/clear a clearly labeled test alarm.
- Offers a model sandbox trained on generated values, clearly labeled as illustrative.
- Allows CSV upload and simulation reset through the API.
- Provides admin and read-only viewer sign-in, request logs, an API traffic limit, and a health endpoint.
- Keeps readings in SQLite across restarts in the Compose deployment and creates recoverable snapshots before replacing them.

The five generated pump IDs `MC_01`–`MC_05` are presented in the UI as MC 1–MC 5. `MT_01` is presented as Motor 1. Existing machine IDs remain unchanged.

### Machine profiles and alarm workflow

Edit `backend/app/equipment_config.json` to add a machine ID, assign an equipment profile, list the metrics that apply, and define that profile's warning/critical rules. The current motor record is synthetic and exists to demonstrate the shared fleet UI; its zero pressure field is a placeholder required by the legacy CSV format and is hidden by the motor profile. Do not treat these example rules as approved limits.

The alarm list shows active, acknowledged, and cleared events. Any signed-in operator can acknowledge an active alarm; admin users can use **Simulate alarm** and **Clear test** to walk through the workflow. In simulation mode, **Pause feed** freezes the last received sample; after 15 seconds the UI marks telemetry stale and records a fleet telemetry alarm. **Resume feed** restores the heartbeat. These controls demonstrate the UI and event flow only; they do not connect to or control a real machine.

The existing role split remains: administrators manage sample data and simulation controls, while viewers inspect the fleet and acknowledge alarms. An optional assistant can be added later to explain recorded events and draft shift handovers for human review; it is not part of this milestone.

## Run with Docker Compose

1. Install Docker Desktop with Compose support.
2. Copy `.env.example` to `.env` in the project root.
3. In `.env`, replace the example secret and passwords. Generate a secret with `python -c "import secrets; print(secrets.token_hex(32))"`. Choose passwords with at least 12 characters. Keep `.env` private and out of source control. The admin account can reset simulated data; the optional viewer account can view readings and run predictions.
4. From the project root, run:

   ```powershell
   docker compose up --build
   ```

5. Open `http://localhost:3000` and sign in with the configured account. The API is available at `http://localhost:8000`; its health status is at `/health` and interactive API documentation is at `/docs`.

Compose keeps the SQLite database and its automatic snapshots in a named `pump_data` volume. The first start imports the sample CSV into the database. CSV uploads replace stored readings; reset regenerates the simulation data. A verified snapshot is made before and after each replacement. If the post-change snapshot fails, the app attempts to revert the change and reports failure. The newest 14 snapshots are retained by default (`SCADA_BACKUP_RETENTION_COUNT`).

### Backup and recovery

- In the dashboard, an admin can select **Backup** to create and download a consistent SQLite snapshot. Keep a copy outside this machine or Compose volume; a backup stored only beside the database will not survive disk or volume loss.
- Select **Restore** and choose a previously downloaded Pump Monitor `.sqlite3` or `.db` snapshot. The server checks the SQLite integrity, schema, and reading values before replacing the current dataset. It snapshots the current dataset first, so an incorrect restore can be reversed from the automatic snapshots.
- Automatic snapshots protect against accidental CSV replacement, reset, restore, and local database corruption. On startup, the app attempts recovery from the newest valid snapshot. They are not off-site backups. Configure your host/cloud provider to back up the `pump_data` volume to a separate account or storage location and periodically practice restoring it.
- A backup restore brings back readings only; login accounts and passwords still come from deployment environment variables.
- API request and dataset-management events are written to container stdout. Connect container logs to the host's log service if you need retention after container replacement.

If you already have a `pump_data` volume created by an older root-running container, transfer ownership once before upgrading:

```powershell
docker compose run --rm --no-deps --user 0:0 --cap-add CHOWN --entrypoint sh backend -c "chown -R 10001:10001 /data"
```

To stop the app, run `docker compose down`. The named data volume remains. To remove the volume and its dataset, run `docker compose down --volumes`.

## Run without Docker

### Backend

```powershell
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python ml/generate_data.py
python ml/train_model.py
# Set SCADA_AUTH_SECRET, SCADA_ADMIN_USERNAME, and SCADA_ADMIN_PASSWORD in this shell first.
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend

In a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Open `http://localhost:3000`. The frontend defaults to the local API URL. For another API host, set `NEXT_PUBLIC_API_URL` before building the frontend. The backend's `CORS_ALLOWED_ORIGINS` must include the frontend's origin.

## Configuration

| Variable | Purpose | Default |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | API URL used by the browser; set this to the hosted API URL for a remote deployment | `http://localhost:8000` |
| `CORS_ALLOWED_ORIGINS` | Comma-separated browser origins allowed by FastAPI | local frontend origins |
| `SCADA_AUTH_SECRET` | Random secret for signing short-lived access tokens; at least 32 characters | required for sign-in |
| `SCADA_ADMIN_USERNAME`, `SCADA_ADMIN_PASSWORD` | Administrator account; admin can reset simulated data | required for sign-in |
| `SCADA_VIEWER_USERNAME`, `SCADA_VIEWER_PASSWORD` | Optional read-only dashboard account | unset |
| `SCADA_DATA_FILE` | CSV dataset path | `backend/app/data/sensor_data.csv` |
| `SCADA_DB_FILE` | SQLite database path | next to the CSV locally; `/data/pump_monitor.sqlite3` in Compose |
| `SCADA_MODEL_FILE` | Trained model path | `backend/app/models/model.pkl` |
| `SCADA_BACKUP_RETENTION_COUNT` | Newest automatic database snapshots to keep | `14` |
| `SCADA_MAX_BACKUP_UPLOAD_BYTES` | Maximum backup file accepted by the restore screen | `536870912` (512 MiB) |
| `TELEMETRY_MODE` | Health endpoint's declared data mode | `simulation` |
| `API_PORT`, `WEB_PORT` | Host ports used by Compose | `8000`, `3000` |
| `API_BIND_ADDRESS`, `WEB_BIND_ADDRESS` | Host interfaces that publish Compose ports; defaults to loopback so they are not directly exposed to the public internet | `127.0.0.1` |

For a hosted deployment, build the frontend with its public HTTPS API URL, and configure the backend's CORS allowlist to the frontend's HTTPS origin. The Compose ports bind to loopback by default; put a TLS reverse proxy in front and route only the required public traffic through it. Store secrets in the host's secret manager. This Compose setup is a **single-backend-instance starter**, not a horizontally scalable or high-availability production architecture: SQLite and the in-memory rate limiter are local to one instance. Multiple replicas need a shared production database, migrations, shared rate limiting, and a tested backup plan. The application has no real equipment/PLC connector, external identity provider, alert delivery, or off-site backup scheduler; those need to be selected and configured for the deployment.

### Deployment readiness limits

This repository can be built and run as a secured **simulation application**. It is not yet suitable for operational decisions about physical equipment. Telemetry is synthetic, limits are examples, and the model is trained on synthetic data. Before using real equipment data, a qualified controls/maintenance engineer must approve the sensor units, connection method, network boundary, alarm limits, and response procedure. Do not connect control outputs or use the model score for safety decisions.

Before public deployment, set unique production credentials and a random auth secret, set the frontend API URL and exact CORS origin, terminate TLS, configure off-site volume backups and monitoring, and verify a restore in the target host. Your hosting account, domain, TLS, secret values, and backup destination cannot be provisioned from this repository; deployment is not literally one click until those are supplied.

## CSV format

Uploads must be CSV files at most 20 MB with these columns:

```text
Time,Machine,Temperature,Pressure,Vibration,Voltage,Current,Fault
```

`Time` must be parseable as a date/time. Sensor columns must be finite numeric values. `Fault` must be `0` or `1`. Upload replaces the current dataset in SQLite. The sample model is not retrained on uploaded files.

## Project structure

```text
backend/app/       FastAPI API, validation, analytics, alarms, and model inference
backend/ml/        Synthetic data generator and model training script
frontend/app/      Next.js dashboard and visual styles
docker-compose.yml Local deployable frontend + backend stack
```

## Before connecting real equipment

When a pilot site is available, select one machine and an approved read-only source such as a historian export or isolated gateway. Confirm units and sample timing, and have a qualified controls/maintenance engineer validate the profile rules. Keep commands, setpoints, and safety functions in the site's existing control system. Before operational use, review the network boundary, audit requirements, backup recovery, HTTPS, and monitoring. Do not use the synthetic model score for safety decisions. OT systems have distinct safety, reliability, and cybersecurity needs; see [NIST SP 800-82](https://csrc.nist.gov/pubs/sp/800/82/r3/final).
