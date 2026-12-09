FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY ml ./ml
COPY docker-entrypoint.sh ./docker-entrypoint.sh

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /srv/app app \
    && mkdir -p /data \
    && chown app:app /data

ENV PYTHONPATH=/srv \
    TELEMETRY_MODE=simulation \
    SCADA_DB_FILE=/data/pump_monitor.sqlite3 \
    DATABASE_URL=sqlite:////data/equipment.sqlite3 \
    OPERATIONAL_BACKUP_DIR=/data/operational-backups \
    HOST=0.0.0.0 \
    PORT=8000

USER 10001:10001

EXPOSE 8000
CMD ["sh", "/srv/docker-entrypoint.sh"]
