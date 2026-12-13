import test from "node:test";
import assert from "node:assert/strict";
import {
  historyChartData,
  isReadingStale,
  machineStatus,
  primaryMetric,
  statusTone,
} from "../lib/operations-types.ts";

test("a gap at the configured timeout breaks the line without changing the source", () => {
  const points = [0, 14, 29, 49].map((second, value) => ({
    measured_at: new Date(second * 1000).toISOString(),
    value,
    unit: "bar",
  }));
  const chart = historyChartData(points, 15);
  assert.deepEqual(
    chart.map((row) => row.value),
    [0, 1, null, 2, null, 3],
  );
  assert.equal(chart[2].time, 21500);
  assert.equal(points.length, 4);
  assert.deepEqual(historyChartData([], 15), []);
});

test("one overdue sensor does not mark other readings stale", () => {
  const machine = { freshness: "stale", stale_metrics: ["Pressure"] };
  assert.equal(isReadingStale(machine, "Temperature"), false);
  assert.equal(isReadingStale(machine, "Pressure"), true);
  assert.equal(isReadingStale({ freshness: "stale" }, "Pressure"), true);
});

test("lost connections and critical alarms never use the normal status color", () => {
  const machine = { freshness: "reporting", active_alarms: 0 };
  assert.equal(statusTone(machine, false), "status-alert");
  assert.equal(statusTone(machine, true), "status-good");
  assert.equal(
    statusTone({ ...machine, active_alarms: 1 }, true),
    "status-alert",
  );
  assert.match(
    machineStatus({ freshness: "stale", severity: "CRITICAL" }),
    /Critical/,
  );
});

test("pressure is the pump summary only for profiles that provide it", () => {
  const profile = { metrics: ["Temperature", "Pressure"] };
  assert.equal(primaryMetric({ profile: "pump" }, profile), "Pressure");
  assert.equal(primaryMetric({ profile: "custom" }, profile), "Temperature");
  assert.equal(
    primaryMetric({ profile: "pump" }, { metrics: ["Flow"] }),
    "Flow",
  );
});
