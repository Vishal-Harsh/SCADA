export type Role = "admin" | "operator" | "viewer";
export type Session = { access_token: string; username: string; role: Role };
export type AuthConfiguration = {
  mode: "local" | "oidc";
  authority: string;
  client_id: string;
  scope: string;
  audience: string;
};
export type MetricDefinition = {
  label: string;
  unit: string;
  minimum: number;
  maximum: number;
  decimals: number;
};
export type MetricValue = {
  value: number;
  unit: string;
  measured_at: string;
  received_at: string;
};
export type Rule = {
  id: string;
  metric: string;
  severity: string;
  operator: string;
  threshold?: number;
  low?: number;
  high?: number;
  trigger_seconds: number;
  recovery_seconds: number;
};
export type Profile = {
  label: string;
  description: string;
  metrics: string[];
  rules: Rule[];
  sample_interval_seconds: number;
  stale_after_seconds: number;
};
export type AlarmLimits = {
  direction: "above" | "below";
  warning: number | null;
  critical: number | null;
  trigger_seconds: number;
  recovery_seconds: number;
  clear_margin: number;
};
export type MachineMeasurement = {
  key: string;
  label: string;
  unit: string;
  sensor_tag: string | null;
  alarm: AlarmLimits | null;
};
export type MonitoringConfiguration = {
  measurements: MachineMeasurement[];
  sample_interval_seconds: number;
  stale_after_seconds: number;
};
export type MonitoringChange = {
  actor: string;
  occurred_at: string;
  revision: number;
  before: MonitoringConfiguration | null;
  after: MonitoringConfiguration;
};
export type Machine = {
  id: string;
  name: string;
  equipment_name: string;
  profile: string;
  profile_label: string;
  service: string;
  location: string;
  manufacturer: string;
  model: string;
  data_source: string;
  freshness: "reporting" | "stale" | "awaiting";
  stale_metrics?: string[];
  last_measured_at: string | null;
  active_alarms: number;
  severity: "WARNING" | "CRITICAL" | null;
  metrics: Record<string, MetricValue>;
  monitoring?: MonitoringConfiguration;
  monitoring_revision?: number;
  custom_profile?: Profile;
  metric_definitions?: Record<string, MetricDefinition>;
  simulation?: { paused: boolean; scenario: string };
};
export type Alarm = {
  id: string;
  machine_id: string;
  rule_id: string;
  metric: string;
  severity: "WARNING" | "CRITICAL";
  message: string;
  value: number | null;
  unit: string;
  raised_at: string;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  cleared_at: string | null;
  recovery_at: string | null;
  status: "ACTIVE" | "ACKNOWLEDGED" | "CLEARED" | "IMPORTED";
};
export type Fleet = {
  simulation_enabled?: boolean;
  site: { name: string; description: string };
  profiles: Record<string, Profile>;
  metric_definitions: Record<string, MetricDefinition>;
  machines: Machine[];
  alarms: Alarm[];
  active_alarm_count: number;
  server_time: string;
};
export type HistoryPoint = { value: number; unit: string; measured_at: string };
export type Transition = {
  id: string;
  kind: string;
  occurred_at: string;
  actor: string | null;
  details: string;
};
export type ApiRequest = <T>(path: string, options?: RequestInit) => Promise<T>;

export function machineMonitoring(fleet: Fleet, machine: Machine) {
  return {
    profile: machine.custom_profile ?? fleet.profiles[machine.profile],
    definitions: machine.metric_definitions ?? fleet.metric_definitions,
  };
}

export function machineReading(machine: Machine, metric: string) {
  return Object.hasOwn(machine.metrics, metric)
    ? machine.metrics[metric]
    : undefined;
}

export function isReadingStale(machine: Machine, metric: string) {
  return (
    machine.stale_metrics?.includes(metric) ?? machine.freshness === "stale"
  );
}

export function primaryMetric(machine: Machine, profile: Profile) {
  return machine.profile === "pump" && profile.metrics.includes("Pressure")
    ? "Pressure"
    : profile.metrics[0];
}

export function statusTone(machine: Machine, connected: boolean) {
  if (!connected || machine.freshness === "stale" || machine.active_alarms)
    return "status-alert";
  return machine.freshness === "awaiting" ? "status-stale" : "status-good";
}

export function historyChartData(
  points: HistoryPoint[],
  timeoutSeconds: number,
) {
  // Null breaks the plotted line without fabricating samples for the table or export.
  const data: { time: number; value: number | null }[] = [];
  for (const point of points) {
    const time = Date.parse(point.measured_at);
    const previous = data.at(-1);
    if (previous && time - previous.time >= timeoutSeconds * 1000) {
      data.push({ time: (previous.time + time) / 2, value: null });
    }
    data.push({ time, value: point.value });
  }
  return data;
}

export function formatReading(value: number, decimals: number) {
  return value !== 0 && Math.abs(value) < 10 ** -decimals
    ? value.toExponential(decimals)
    : value.toFixed(decimals);
}

export function dateTime(value: string | null) {
  return value
    ? new Date(value).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "medium",
      })
    : "Awaiting first reading";
}

export function machineStatus(machine: Machine) {
  if (machine.freshness === "stale")
    return machine.severity === "CRITICAL"
      ? "Critical · Stale readings"
      : "Stale readings";
  if (machine.freshness === "awaiting") return "Awaiting data";
  if (machine.severity === "CRITICAL") return "Critical alarm";
  if (machine.active_alarms) return "Needs attention";
  return "Reporting";
}
