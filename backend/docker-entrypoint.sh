#!/bin/sh
set -eu

exec uvicorn app.main:app --host "$HOST" --port "$PORT"
