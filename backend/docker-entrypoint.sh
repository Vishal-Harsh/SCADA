#!/bin/sh
set -eu

mkdir -p "$(dirname "$SCADA_DATA_FILE")"
if [ ! -f "$SCADA_DATA_FILE" ]; then
  cp /srv/app/data/sensor_data.csv "$SCADA_DATA_FILE"
fi

exec uvicorn app.main:app --host "$HOST" --port "$PORT"
