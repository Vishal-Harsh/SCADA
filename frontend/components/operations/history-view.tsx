"use client";
import { useEffect, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  dateTime,
  formatReading,
  machineMonitoring,
  type ApiRequest,
  type Fleet,
  type HistoryPoint,
} from "@/lib/operations-types";

export function HistoryView({
  fleet,
  request,
  machineId,
  setMachineId,
}: {
  fleet: Fleet;
  request: ApiRequest;
  machineId: string;
  setMachineId: (id: string) => void;
}) {
  const machine =
    fleet.machines.find((asset) => asset.id === machineId) || fleet.machines[0];
  const { profile, definitions } = machineMonitoring(fleet, machine);
  const [metricChoice, setMetricChoice] = useState("");
  const metric = profile.metrics.includes(metricChoice)
    ? metricChoice
    : profile.metrics[0];
  const [revision, setRevision] = useState(0);
  const [hours, setHours] = useState(24);
  const [points, setPoints] = useState<HistoryPoint[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const definition = definitions[metric];
  useEffect(() => {
    let stopped = false;
    const abort = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoading(true);
      setError("");
      try {
        const data = await request<HistoryPoint[]>(
          `/api/machines/${encodeURIComponent(machine.id)}/history?metric=${encodeURIComponent(metric)}&hours=${hours}`,
          { signal: abort.signal },
        );
        if (!stopped) setPoints(data);
      } catch {
        if (!stopped)
          setError("Readings could not be loaded. Change the range to retry.");
      } finally {
        if (!stopped) setLoading(false);
      }
    }, 0);
    return () => {
      stopped = true;
      clearTimeout(timer);
      abort.abort();
    };
  }, [machine.id, metric, hours, request, revision]);
  const chartData = points.map((point) => ({
    time: new Date(point.measured_at).getTime(),
    value: point.value,
  }));
  const rules = profile.rules.filter((rule) => rule.metric === metric);
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">Measurements over time</p>
          <h1>Reading history</h1>
          <p className="muted">
            Inspect one measurement with its units and configured alarm limits.
          </p>
        </div>
        <button
          className="button"
          disabled={loading}
          onClick={() => setRevision((value) => value + 1)}
        >
          Refresh readings
        </button>
      </div>
      <div className="filter-bar">
        <label>
          Machine
          <select
            value={machine.id}
            onChange={(event) => setMachineId(event.target.value)}
          >
            {fleet.machines.map((asset) => (
              <option key={asset.id} value={asset.id}>
                {asset.name} · {asset.equipment_name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Measurement
          <select
            value={metric}
            onChange={(event) => setMetricChoice(event.target.value)}
          >
            {profile.metrics.map((key) => (
              <option key={key} value={key}>
                {definitions[key].label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Range
          <select
            value={hours}
            onChange={(event) => setHours(Number(event.target.value))}
          >
            <option value={1}>Last hour</option>
            <option value={24}>Last 24 hours</option>
            <option value={168}>Last 7 days</option>
            <option value={8760}>Last year · includes imported readings</option>
          </select>
        </label>
      </div>
      <section className="panel chart-panel">
        <div className="panel-heading">
          <div>
            <h2>
              {machine.name} · {definition.label}
            </h2>
            <p className="muted">
              {definition.unit} · {machine.location}
            </p>
          </div>
        </div>
        {loading ? (
          <div className="empty-state">Loading readings…</div>
        ) : error ? (
          <div className="empty-state" role="alert">
            {error}
          </div>
        ) : !points.length ? (
          <div className="empty-state">
            No readings for this measurement in the selected range.
          </div>
        ) : (
          <>
            <div
              className="chart-container"
              role="img"
              aria-label={`${definition.label} history in ${definition.unit}. ${points.length} readings from ${dateTime(points[0].measured_at)} to ${dateTime(points[points.length - 1].measured_at)}.`}
            >
              <ResponsiveContainer width="100%" height="100%">
                <LineChart
                  data={chartData}
                  margin={{ top: 20, right: 22, bottom: 12, left: 5 }}
                >
                  <CartesianGrid
                    vertical={false}
                    stroke="var(--ops-border)"
                    strokeDasharray="3 5"
                  />
                  <XAxis
                    dataKey="time"
                    type="number"
                    domain={["dataMin", "dataMax"]}
                    tickFormatter={(value) =>
                      new Date(value).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })
                    }
                    tickLine={false}
                    axisLine={false}
                    fontSize={12}
                    minTickGap={40}
                  />
                  <YAxis
                    domain={["auto", "auto"]}
                    tickLine={false}
                    axisLine={false}
                    fontSize={12}
                  />
                  <Tooltip
                    labelFormatter={(value) =>
                      new Date(Number(value)).toLocaleString()
                    }
                    formatter={(value) => [
                      `${formatReading(Number(value), definition.decimals)} ${definition.unit}`,
                      definition.label,
                    ]}
                    contentStyle={{
                      background: "var(--ops-panel)",
                      color: "var(--ops-ink)",
                      border: "1px solid var(--ops-border)",
                      borderRadius: 10,
                    }}
                  />
                  {rules
                    .filter((rule) => rule.threshold !== undefined)
                    .map((rule) => (
                      <ReferenceLine
                        key={rule.id}
                        y={rule.threshold}
                        stroke={
                          rule.severity === "CRITICAL" ? "#b4473b" : "#a67823"
                        }
                        strokeDasharray="4 5"
                        label={{
                          value: `${rule.severity.toLowerCase()} ${rule.threshold}`,
                          position: "insideTopRight",
                          fontSize: 11,
                        }}
                      />
                    ))}
                  {rules
                    .filter((rule) => rule.operator === "outside")
                    .flatMap((rule) =>
                      [rule.low, rule.high].map((value, index) => (
                        <ReferenceLine
                          key={`${rule.id}-${index}`}
                          y={value}
                          stroke="#a67823"
                          strokeDasharray="4 5"
                        />
                      )),
                    )}
                  <Line
                    type="linear"
                    dataKey="value"
                    stroke="var(--ops-green)"
                    strokeWidth={2}
                    dot={false}
                    isAnimationActive={false}
                  />
                  {fleet.alarms
                    .filter(
                      (alarm) =>
                        alarm.machine_id === machine.id &&
                        alarm.metric === metric &&
                        new Date(alarm.raised_at).getTime() >=
                          chartData[0].time &&
                        new Date(alarm.raised_at).getTime() <=
                          chartData[chartData.length - 1].time,
                    )
                    .slice(0, 20)
                    .map((alarm) => (
                      <ReferenceLine
                        key={alarm.id}
                        x={new Date(alarm.raised_at).getTime()}
                        stroke="#b4473b"
                        strokeDasharray="2 4"
                      />
                    ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            <div className="chart-caption">
              <span>
                {dateTime(points[0].measured_at)} —{" "}
                {dateTime(points[points.length - 1].measured_at)}
              </span>
              <span>
                {points.length.toLocaleString()} readings · maximum latest 2,000
              </span>
            </div>
            <details className="data-table-disclosure">
              <summary>Read recent values as a table</summary>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Measured at</th>
                      <th>Value ({definition.unit})</th>
                    </tr>
                  </thead>
                  <tbody>
                    {points
                      .slice(-30)
                      .reverse()
                      .map((point, index) => (
                        <tr key={`${point.measured_at}-${index}`}>
                          <td>{dateTime(point.measured_at)}</td>
                          <td>
                            {formatReading(point.value, definition.decimals)}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </details>
          </>
        )}
      </section>
    </>
  );
}
