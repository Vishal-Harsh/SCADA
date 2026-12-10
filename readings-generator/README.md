# External pump readings

The generator runs as a separate Python process. It sends five measurements about every five seconds to SCADA's existing ingestion API. SCADA uses its pump profile to validate units, store readings and evaluate alarms. The external demo asset has its own machine ID and source, so the built-in fleet simulator never supplies its readings.

## Run the local demo

Start SCADA with `./start.ps1` if it is down. Then run the following in another PowerShell window from the repository root. The first run registers **External Demo Pump** in Fleet using the local demo settings. Repeating registration checks that the same asset already exists.

```powershell
python .\backend\app\readings_generator.py simulate --register
```

The process keeps sending normal readings until you press Ctrl+C. Start only one generator for this asset. Add `--scenario exercise` to demonstrate high temperature, normal recovery, a 22-second gap in readings and a return to normal. Add `--scenario high-temperature` to sustain the high-temperature condition, or `--once` to send a single sample. The simulation command targets the local API on port 8000. If your local API uses a custom ingestion key, set `INGESTION_API_KEY` in the generator's environment to match.

## Connect an actual pump

1. In SCADA, use **Settings → Add machine** to register the real pump with the pump profile, a new machine ID and a source name for the approved gateway. The example uses `PUMP_SITE_01` and `site-pump-gateway`. A separate asset keeps its alarms and readings apart from the demo.
2. Copy [pump-mapping.example.json](pump-mapping.example.json) and set its machine ID, source, device tag names and their actual units. The example maps the tag `PT_101` to SCADA's Pressure metric in kPa. The example pump profile expects all five listed metrics for a healthy feed. Review the alarm limits and expected cadence for the real machine.
3. Feed the gateway command one JSON object per line from an approved read-only collector. Each line carries the original measurement time with its timezone, a stable sample ID and numeric tags. Omit unavailable tags or send them as `null`. Missing metrics stay missing and can raise a telemetry alarm. Set `INGESTION_API_KEY` outside the mapping file and use the actual SCADA API origin.

```json
{"sample_id":"pump-sequence-42","measured_at":"2026-12-10T06:00:00Z","tags":{"TT_101":59,"PT_101":275.79,"VT_101":2.2,"V_101":220,"I_101":10}}
```

Use the actual measurement time in place of the example timestamp. For a saved test stream, run:

```powershell
Get-Content -Encoding utf8 .\pump-readings.jsonl |
  python .\backend\app\readings_generator.py gateway --mapping .\pump-mapping.json --api https://your-scada-api.example
```

The collector can pipe its output directly using the same format. This adapter does not discover machine tags or read hardware protocols. Choose the collector after the machine interface is known. Requests retry transient failures twice with the same sample ID and payload. If retries run out, the process exits with an error. A production collector should retain unacknowledged samples for replay.

## Hosted demo

Set `HOSTED_PUMP_DEMO=true` on the existing backend in simulation mode. The API registers the dedicated demo pump and starts a separate publisher process in the same container. The process sends only normal demo readings to the loopback ingestion endpoint and uses the backend's existing ingestion key. The Vercel fleet already lists machines returned by that API.

Set `SCADA_HIDE_BUILTIN_DEMOS=true` for the one-machine prototype. This omits the six built-in simulators from monitoring, history selection and alarms. Their saved records remain in backups. The external demo and machines added by an administrator remain visible. Set the flag to `false` and redeploy to show the built-in defaults again.

The publisher runs while the backend is awake. After the host sleeps, the next dashboard visit can take time to wake the backend and receive fresh readings. Setting `HOSTED_PUMP_DEMO=false` stops publication on the next deployment. Previous readings and the pump record stay in the database.

## Public heat pump readings

Set `PUBLIC_HEATPUMP_ENABLED=true` on the backend with the ingestion worker enabled. SCADA adds Public Heat Pump #2 and reads the published electrical power in watts from [HeatpumpMonitor.org system #2](https://heatpumpmonitor.org/dashboard?id=2). The [source data is licensed CC BY 4.0](https://heatpumpmonitor.org/about).

The connector requests one-minute readings every two minutes while the backend is awake. It keeps the published timestamps, skips missing values, and imports each timestamp once. SCADA marks the readings stale after ten minutes without a new measured value. Setting the flag to `false` stops future requests and keeps the stored readings.
