# Equipment Operations

A configurable monitoring application for a **fictional cooling-water circulation plant**. MC 1–MC 5 represent centrifugal water pumps with electric drives; Motor 1 represents an auxiliary drive motor. No manufacturer or equipment model is implied. All default readings are generated; all limits are examples requiring site validation.

## Start locally without Docker

From PowerShell in the project directory:

```powershell
.\start.ps1
```

To run the optimized frontend locally, without the Next.js development toolbar:

```powershell
.\start.ps1 -Optimized
```

This builds the frontend and runs `next start` while retaining your local demo backend and accounts. It does not configure public hosting. Startup validates its configuration, checks both services, and stops the processes it started if readiness fails.

For the first installation or after dependency changes:

```powershell
.\start.ps1 -Install
```

Open <http://127.0.0.1:3000>. Local demo accounts are `admin / PumpDemo2026!`, `operator / OperatorDemo2026!`, and `viewer / ViewerDemo2026!`. The script keeps its local secret and settings in ignored `.local/demo-settings.json`; supplied environment variables or a root `.env` take precedence. These accounts are for your own computer. Production mode refuses local authentication.

Stop the background services with `./stop.ps1`. Logs are in `.local/`. Existing processes on ports 3000 or 8000 must be stopped before using the startup script. Python 3.12+, Node.js 22+, and npm are required. Installing dependencies needs internet access. Local operation uses a separate normalized SQLite database (`backend/app/data/equipment.sqlite3`) when `DATABASE_URL` is unset.

To run the services in your own terminals instead:

```powershell
cd backend
$env:SCADA_AUTH_SECRET = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
$env:SCADA_ADMIN_USERNAME = "admin"
$env:SCADA_ADMIN_PASSWORD = "PumpDemo2026!"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In another terminal: `cd frontend` and `npm run dev`.

## What changed in v2

- **Fleet first:** readable machine cards, shared equipment details, and separate Fleet, Alarms, History, and Settings navigation. Every machine has an equipment name, service, location, profile, and source.
- **Defined measurements:** motor bearing temperature (°C), pump discharge pressure (PSI), motor housing vibration (mm/s), supply voltage (V), and line current (A). A motor does not store a dummy pressure reading.
- **Normalized storage:** equipment, samples, metric readings, latest values, alarm state, transitions, and notification delivery are stored independently. PostgreSQL and local SQLite use the same SQLAlchemy schema.
- **Continuous ingestion:** a background supervisor runs even with no dashboard open. A database lease and ownership checks prevent an expired supervisor from generating samples after another worker takes over. Sequence allocation and sample insertion commit together. Notification delivery runs separately so a slow receiver does not delay measurements or heartbeat updates. Independent deployment can be split later; this release runs the supervisors alongside the API.
- **Integrity:** timestamped samples require a machine, configured source, unique source/machine/sample ID, metric values and units. Duplicate retries are idempotent. A reused ID with changed data is rejected. Explicit supported conversions normalize values. Invalid and conflicting samples are recorded as rejections. Late readings are retained but cannot overwrite newer values or recover alarms.
- **Freshness:** expected metrics are checked for each asset. Missing or old data leaves last known values visible and raises a separate telemetry incident. Duplicate or partial samples cannot conceal missing required metrics.
- **Alarm lifecycle:** one incident per metric, a recorded severity escalation, separate acknowledgement, configurable sustained trigger and recovery durations, and recovery hysteresis. Missing samples interrupt continuity and never clear equipment incidents. Prolonged telemetry loss escalates after five minutes.
- **Roles:** viewers read; operators read and acknowledge; administrators also configure machines, operate the simulator and restore backups. API permissions enforce the same rules as the UI.
- **Production identity:** optional OpenID Connect code flow with PKCE (`oidc-client-ts`) and verified RS256 access tokens (`PyJWT`). Local demo tokens also use the standard JWT library.
- **Operations:** JSON request logs with request IDs, a worker-aware health endpoint, opt-in OTLP HTTP traces/request metrics, a durable HTTPS notification outbox and portable full-state backups.

The synthetic ML diagnosis, destructive dataset reset, and raw CSV replacement are removed from the operational UI and API. Their old implementation remains in Git history and legacy source files for reference. The new ingestion API is the supported path for incoming data.

Legacy ML/data-processing dependencies are separated into `backend/requirements-legacy-ml.txt`. The operational service does not load pickle models or require pandas/scikit-learn. Docker build contexts exclude local databases, snapshots, model files and virtual environments. The previously tracked Python environment was removed from Git tracking; local installed files remain intact.

## Configure and add equipment

In **Settings → Add machine**, name the machine, choose simulated or gateway readings, and define the measurements and their units. You can set high or low warning and critical thresholds, review the result, then save it. The same form also offers an existing profile. For a gateway, the review shows the tag mapping to use with the [readings adapter](readings-generator/README.md).

For a custom simulated machine, choose a measurement's alarm test in **Settings → Simulation controls**, inspect the alarm, then select **Normal readings** to confirm recovery. To update the configuration, open **Settings → Machine configuration → Edit measurements**. Saved reading keys and units stay fixed so historical values retain their meaning. An active alarm must recover before its limit can change. Each save records the account, time and prior values in **Configuration history**. Backups that include custom machines use format 2. Existing format 1 backups can still be restored.

`backend/app/equipment_config.json` defines the site, metric labels, canonical units and valid ranges, equipment profiles, and seed assets. Add an asset through **Settings → Add machine**, or add a seed entry before startup. Machines reuse the same views; no new dashboard page is needed. Profile definitions are validated on startup. Changes to rules or definitions require restarting the backend and reviewing their effect on active incidents.

Each profile declares metrics, sample interval, stale timeout, rule IDs, severities, trigger duration, recovery duration and recovery thresholds. For a metric with warning and critical rules, one incident is raised and escalated; it remains active until the lower recovery boundary is satisfied. Existing acknowledgements survive escalation and restart. Machine commands and setpoints are not supported.

## Try the complete alarm workflow

1. Sign in as admin. In Settings, set MC 3 to **High temperature**.
2. Wait approximately 10 seconds: readings arrive every five seconds and must sustain the trigger for five seconds.
3. Open Alarms and acknowledge the incident. Operators can do this; viewers cannot.
4. Set MC 3 back to **Normal readings**. After sustained recovery readings, the same incident is marked cleared and remains in history.
5. Pause readings for MC 3 for at least 15 seconds. Its fleet card becomes stale and a separate telemetry alarm appears. Other machines continue reporting.
6. Resume readings. The telemetry event clears when all required metrics are fresh. Expand an event to inspect its transition history.

Simulation settings and sequences persist. Restarting the API retains readings, alarms, acknowledgements and a paused feed. A worker takes over an abandoned lease after ten seconds. Real telemetry can only be piloted after an approved source and site-specific rules are supplied.

## Send readings

For a working external source, run the [standalone pump readings generator](readings-generator/README.md). Its local simulation and configurable gateway adapter both use the ingestion API below.

Set a random `INGESTION_API_KEY` of at least 32 characters. An approved gateway sends `POST /api/ingest` with `X-Ingestion-Key`. Its source must match the configured asset source. Example payload:

```json
{
  "machine_id": "MC_01",
  "source": "simulator",
  "sample_id": "unique-source-sequence-123",
  "measured_at": "2026-12-09T12:00:00Z",
  "metrics": {
    "Temperature": {"value": 140, "unit": "°F"},
    "Pressure": {"value": 275.79, "unit": "kPa"}
  }
}
```

Replace the example time with the actual measurement time. Supported conversions are °F/K to °C, kPa/bar to PSI, in/s to mm/s, mV to V and mA to A. Unknown units are rejected. Timezones are required, and timestamps more than 60 seconds ahead are rejected. All required profile metrics must arrive within the freshness window. Integration credentials are separate from operator sessions. Rotate and scope them at the gateway/network boundary for a site deployment.

## Existing data and migration

The old `pump_monitor.sqlite3` is opened read-only on first startup. Readings and original alarm records are imported into the operational database exactly once. The source file and its snapshots remain untouched. Unsupported legacy machine IDs are retained with a profile-needs-review label. Legacy timestamps without timezone information are interpreted using `LEGACY_TIMEZONE` (default `Asia/Kolkata`); review that assumption before importing site data.

Imported events are labeled **Imported history**, rather than being treated as current sensor incidents. Original raised/acknowledged/cleared fields and the original event payload remain available in history and backups. Migration does not mark old measurements as freshly received.

For PostgreSQL, set `DATABASE_URL` and explicitly import an existing source when necessary:

```powershell
cd backend
$env:DATABASE_URL = "postgresql+psycopg://user:password@host:5432/equipment"
.\.venv\Scripts\python.exe -m app.migration "C:\path\pump_monitor.sqlite3"
```

Schema versions live in `schema_migrations`. The v1 migration creates the normalized schema; future structural changes must add numbered migrations. Moving an already running v2 database from SQLite to PostgreSQL can use an exported operational JSON backup and restore against a matching profile configuration.

## Backup and recovery

Admin backup downloads include assets, readings, latest values, rule state, alarm lifecycle, acknowledgements, simulation controls, and notification state. JSON files include a checksum and compatible profile definitions. Restore validates the format and saves a local snapshot before replacing state in a transaction. Invalid restore attempts roll back. The latest 14 pre-restore snapshots are kept in `OPERATIONAL_BACKUP_DIR`.

Restoration holds the same maintenance boundary as the pre-change snapshot. Concurrent application writes wait until replacement finishes, so an incoming reading cannot disappear between snapshot creation and restoration. Backup validation checks field types, identifiers, sample references, units, control sequences and incident relationships in addition to the checksum. PostgreSQL exports use a consistent repeatable-read snapshot.

Create and verify a backup of your current operational database:

```powershell
.\backup.ps1 -LocalDemo -Verify
```

The command above explicitly selects the local SQLite demo. For a deployed database, set its exact `DATABASE_URL` and omit `-LocalDemo`; an ambiguous target is rejected. Maintenance reads existing tables without initializing or seeding equipment. For Compose, run inside the backend container where the correct URL is already set:

```text
docker compose exec -T backend python -m app.maintenance backup --directory /data/operational-backups --verify
```

Include the production override files when that is how you started the stack. Container snapshots remain on the host's volume until copied to approved off-site storage. The PowerShell default destination is ignored `.local/backups`. Use `-Destination "D:\approved-backup-folder"` for a destination you control. Verification restores into a temporary SQLite database and compares all ten tables; it never restores over the live database. This can be used as a host scheduler command once a schedule and off-site destination are approved. No scheduled task or external upload is created automatically. The portable JSON size/row limits below still apply; use native PostgreSQL recovery for larger datasets.

The checksum detects accidental corruption; it is not a digital signature. Only restore files from trusted storage. Login configuration and credentials are never exported. The HTTP restore limit is 64 MB and one million total rows. Larger deployments need native database backups and recovery. Configure managed PostgreSQL backups with point-in-time recovery and an off-site destination; a local snapshot is not protection against losing the host. Practice a restore in a separate environment before relying on the system.

## PostgreSQL deployment

Copy `.env.example` to `.env`, replace the sample passwords and secrets, then run `docker compose up --build`. Compose includes PostgreSQL 17, the backend and the frontend. The `equipment_database` volume stores operational data; the original `pump_data` volume remains available for legacy import and local snapshots. Generate a URL-safe PostgreSQL password because Compose interpolates it into the connection URL.

For public hosting, set `APP_ENV=production`, `AUTH_MODE=oidc`, an approved telemetry mode/source, and the OIDC settings. Register the frontend's exact origin plus `/` as the provider callback and logout URL. Configure an API audience and a browser public client using authorization code plus PKCE. The configured roles claim is an array: `equipment-admin`, `equipment-operator`; all other authenticated users are viewers. The default is the top-level `roles` claim; map your provider's claims accordingly. The API verifies issuer, audience, expiry, required claims and an RS256 signing key from the configured HTTPS JWKS endpoint. Account recovery and MFA belong to the chosen provider.

`deploy/production.env.example` lists the settings the selected hosting and identity accounts must supply. Check a private root `.env` offline before deployment:

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.deployment --env-file ../.env --production --compose
```

The check reports setting names without printing secret values. It rejects placeholder credentials, local sign-in, missing PostgreSQL, non-HTTPS public URLs, wildcard/incorrect CORS origins, exposed raw ports, and an unsigned webhook receiver. Passing validates configuration only; it does not prove DNS, TLS or an identity provider works. The production Compose override forces production mode and OIDC rather than inheriting a permissive local mode.

Set the exact `CORS_ALLOWED_ORIGINS` and build `NEXT_PUBLIC_API_URL` for the public HTTPS API. `deploy/Caddyfile` and `docker-compose.production.yml` provide a TLS reverse proxy:

```text
docker compose -f docker-compose.yml -f docker-compose.production.yml up --build
```

This needs a real `PUBLIC_DOMAIN` pointed at the host and inbound ports 80/443. Keep database access private. Compose binds raw API/web ports to loopback. Ingestion permits read-only measurements, never control outputs.

This release is a single API deployment with a leased ingestion supervisor, not a complete high-availability installation. The request limiter and local demo login limiter are process-local; configure a shared edge rate limit before running API replicas. Database retention/partitioning, high-volume downsampling, external gateway buffering, shared rate limiting, managed recovery and on-call procedures depend on the pilot workload and host.

## Notifications and monitoring

`ALARM_WEBHOOK_URL` enables an HTTPS receiver. Set `ALARM_WEBHOOK_SECRET` for HMAC-SHA256 verification of the exact request body (`X-Equipment-Signature`). Delivery is at least once: receivers must deduplicate `Idempotency-Key`. State transitions are queued transactionally, retry with exponential delay up to eight attempts, and remain recorded if delivery fails. If no receiver is configured, events stay queued; the app does not claim they were delivered. Configure receiver-side routing/escalation, credentials, and alerting for a non-empty/dead-letter queue before operational use.

Delivery does not follow redirects, so an HTTP redirect cannot forward signed equipment data to an unintended receiver or downgrade HTTPS. Notification and ingestion supervisor leases are separate.

`/health` returns 503 when the database, authentication configuration or ingestion heartbeat is unavailable. Stale machines remain visible independently of app health. Standard output contains structured request/error logs. `OTEL_EXPORTER_OTLP_ENDPOINT` enables OTLP HTTP traces and request metrics; `OTEL_EXPORTER_OTLP_HEADERS` supplies collector authentication where needed. No external collector is contacted when unset. Hosting must retain logs, monitor readiness and notify someone when the app fails.

## Verification

Run the repeatable local verification command from the project root:

```powershell
.\verify.ps1
```

It runs isolated backend tests, dependency checks, frontend lint, formatting and a production build. Logs and a status report are saved under ignored `.local/verification/`; unavailable services are marked **pending**, never passed. Install `backend/requirements-dev.txt` first if the API test client is missing. `-SkipFrontendBuild` explicitly records a skipped build. With a running optimized local demo, check the actual HTTP workflow:

```powershell
.\backend\.venv\Scripts\python.exe backend/tools/smoke.py --settings .local/demo-settings.json --exercise-alarms --report .local/verification/optimized-smoke.json
```

This verifies readiness, sign-in/role boundaries, an alarm's raise/acknowledge/clear history, per-machine stale readings and recovery. It changes only MC 3's simulator and restores its original controls. It refuses to exercise a live source or a simulator that is already paused/flagged.

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests cover duplicate/conflicting samples, conversion/rejection, late data, partial metrics, per-machine stale state, trigger/recovery continuity, severity escalation, restart persistence, legacy import, backup recovery, notification retries, ingestion lease ownership, API permissions and identity-token validation. Additional checks cover concurrent duplicates, expired-worker fencing, sequence rollback, slow notification receivers, logically invalid backups, concurrent restoration, snapshot failures and safe deployment settings.

For PostgreSQL verification, supply a **dedicated test database** in `TEST_DATABASE_URL` and run `./verify.ps1 -Postgres`. Each test creates and later drops its own randomly named schema; existing application tables are never dropped. Use a test account with schema creation permission, not production credentials. On a Docker-enabled machine, `./verify.ps1 -Containers` also builds both images. GitHub Actions is prepared to build and start a disposable PostgreSQL stack, run the complete HTTP simulation check, upload diagnostics, and remove its test volumes. Push to `main` or a `codex/` branch to start the workflow. Manual dispatch is also configured once the workflow is available on the default branch. Remote/container verification remains pending until it has actually run successfully.

Frontend checks: `npm run lint` and `npm run build`. History currently returns at most the latest 2,000 readings in the selected period; the UI labels that limit. Alarm views show the latest 500 events; all events remain stored and included in backups.

## Pilot boundary

Choose a real site, machine and approved read-only gateway/historian/API. Validate sensor locations, units, sample timing, network access and alarm responses with the site's engineer. Commands, setpoints and safety functions remain in the existing control system. The generated data and example rules do not validate physical equipment. Reference: [NIST Guide to Operational Technology Security](https://csrc.nist.gov/pubs/sp/800/82/r3/final).
