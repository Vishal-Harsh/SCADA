"""Import public metered electrical power from HeatpumpMonitor.org system 2."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from sqlalchemy import select

from app import storage as db
from app.readings_generator import NoRedirect


MACHINE_ID = "HEATPUMP_PUBLIC_02"
SOURCE = "heatpumpmonitor-public"
METRIC = "power_w"
PUBLISHED_FEED = "heatpump_elec"
POLL_SECONDS = 120
SOURCE_INTERVAL_SECONDS = 60
WINDOW_SECONDS = 480
MAX_RESPONSE_BYTES = 65536

PUBLIC_ASSET = {
    "id": MACHINE_ID,
    "name": "Public Heat Pump #2",
    "profile": "custom",
    "equipment_name": "Public metered heat pump",
    "service": "Electrical power monitoring",
    "location": "HeatpumpMonitor.org · System #2",
    "data_source": SOURCE,
    "monitoring": {
        "measurements": [
            {"key": METRIC, "label": "Electrical power", "unit": "W", "sensor_tag": PUBLISHED_FEED},
        ],
        "sample_interval_seconds": SOURCE_INTERVAL_SECONDS,
        "stale_after_seconds": 600,
    },
}


class PublicHeatPumpFeed:
    def __init__(self, service, open_source=None):
        self.service = service
        self.open_source = open_source or build_opener(NoRedirect()).open

    def _ensure_asset(self):
        with self.service.read_transaction() as connection:
            asset = connection.execute(select(db.assets.c.configuration).where(
                db.assets.c.id == MACHINE_ID,
            )).scalar_one_or_none()
        if asset is None:
            self.service.add_asset(PUBLIC_ASSET, SOURCE)
            return
        measurements = asset.get("monitoring", {}).get("measurements", [])
        if asset["data_source"] != SOURCE or not any(
            item["key"] == METRIC and item["unit"] == "W" for item in measurements
        ):
            raise ValueError("The public feed ID belongs to a different machine configuration.")

    def poll(self):
        self._ensure_asset()
        # Align the buckets across polls and give the publisher time to fill recent gaps.
        now = int(self.service.clock().timestamp())
        end_ms = (now // SOURCE_INTERVAL_SECONDS - 1) * SOURCE_INTERVAL_SECONDS * 1000
        start_ms = end_ms - WINDOW_SECONDS * 1000
        query = urlencode({
            "id": 2, "feeds": PUBLISHED_FEED, "start": start_ms, "end": end_ms,
            "interval": SOURCE_INTERVAL_SECONDS, "average": 0,
        })
        request = Request(
            f"https://heatpumpmonitor.org/timeseries/data?{query}",
            headers={"Accept": "application/json", "User-Agent": "SCADA Equipment Operations/2.0"},
        )
        with self.open_source(request, timeout=8) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("Public heat pump response exceeds the size limit.")
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(data.get(PUBLISHED_FEED), list):
            raise ValueError("Public heat pump response does not contain the configured feed.")

        values = {}
        for row in data[PUBLISHED_FEED]:
            if not isinstance(row, list) or len(row) != 2:
                continue
            measured_ms, power = row
            if type(measured_ms) is not int or not start_ms <= measured_ms <= end_ms:
                continue
            if type(power) not in (int, float) or not -1e12 <= power <= 1e12:
                continue
            values.setdefault(measured_ms, power)
        if not values:
            return 0

        sample_ids = {measured_ms: f"heatpumpmonitor-2-{measured_ms}" for measured_ms in values}
        with self.service.read_transaction() as connection:
            saved = set(connection.execute(select(db.samples.c.sample_id).where(
                db.samples.c.source == SOURCE, db.samples.c.machine_id == MACHINE_ID,
                db.samples.c.sample_id.in_(sample_ids.values()),
            )).scalars())

        imported = 0
        for measured_ms, power in sorted(values.items()):
            sample_id = sample_ids[measured_ms]
            if sample_id in saved:
                continue
            result = self.service.ingest({
                "machine_id": MACHINE_ID,
                "source": SOURCE,
                "sample_id": sample_id,
                "measured_at": datetime.fromtimestamp(measured_ms / 1000, timezone.utc),
                "metrics": {METRIC: {"value": power, "unit": "W"}},
            })
            imported += int(result["status"] != "duplicate")
        return imported


def retry_after_seconds(error, now):
    value = error.headers.get("Retry-After", "").strip() if error.headers else ""
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        return int(value)
    try:
        retry_at = parsedate_to_datetime(value)
        return max(0, math.ceil((retry_at - now).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 0
