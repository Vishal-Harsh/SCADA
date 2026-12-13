"use client";
import { useEffect, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import {
  dateTime,
  type Alarm,
  type ApiRequest,
  type Fleet,
  type Transition,
} from "@/lib/operations-types";

export function AlarmsView({
  fleet,
  request,
  acknowledge,
  busy,
  canAcknowledge,
}: {
  fleet: Fleet;
  request: ApiRequest;
  acknowledge: (id: string) => void;
  busy: boolean;
  canAcknowledge: boolean;
}) {
  const [filter, setFilter] = useState("active");
  const [machine, setMachine] = useState("");
  const [search, setSearch] = useState("");
  const names = new Map(fleet.machines.map((asset) => [asset.id, asset.name]));
  const query = search.trim().toLowerCase();
  const visible = fleet.alarms.filter(
    (alarm) =>
      (filter === "all" ||
        (filter === "active"
          ? alarm.status === "ACTIVE" || alarm.status === "ACKNOWLEDGED"
          : alarm.status === "CLEARED")) &&
      (!machine || machine === alarm.machine_id) &&
      `${names.get(alarm.machine_id) || ""} ${alarm.machine_id} ${alarm.metric} ${alarm.message}`
        .toLowerCase()
        .includes(query),
  );
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>Alarms</h1>
          <p className="muted">
            Acknowledgement records a response. Valid readings confirm recovery.
          </p>
        </div>
      </div>
      <div className="filter-bar">
        <div className="segmented" aria-label="Alarm status">
          {[
            ["active", "Active"],
            ["cleared", "Cleared"],
            ["all", "All events"],
          ].map(([value, label]) => (
            <button
              key={value}
              aria-pressed={filter === value}
              onClick={() => setFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <label>
          <span className="sr-only">Filter by machine</span>
          <select
            value={machine}
            onChange={(event) => setMachine(event.target.value)}
          >
            <option value="">All machines</option>
            {fleet.machines.map((asset) => (
              <option key={asset.id} value={asset.id}>
                {asset.name}
              </option>
            ))}
          </select>
        </label>
        <label className="search-field">
          <span className="sr-only">Search alarms</span>
          <input
            placeholder="Search events…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
      </div>
      <div className="alarm-list">
        {visible.map((alarm) => (
          <AlarmRow
            key={alarm.id}
            alarm={alarm}
            now={fleet.server_time}
            label={names.get(alarm.machine_id) || alarm.machine_id}
            request={request}
            acknowledge={acknowledge}
            busy={busy}
            canAcknowledge={canAcknowledge}
          />
        ))}
      </div>
      {!visible.length && (
        <div className="empty-state">
          <Check size={24} />
          <h2>
            {filter === "active"
              ? "No active alarms in this view"
              : "No matching events"}
          </h2>
          <p>Machine freshness is shown separately on the fleet page.</p>
        </div>
      )}
      <p className="demo-caption">
        Includes all open alarms and the 500 most recent events.
      </p>
    </>
  );
}

function AlarmRow({
  alarm,
  now,
  label,
  request,
  acknowledge,
  busy,
  canAcknowledge,
}: {
  alarm: Alarm;
  now: string;
  label: string;
  request: ApiRequest;
  acknowledge: (id: string) => void;
  busy: boolean;
  canAcknowledge: boolean;
}) {
  const durationSeconds = Math.max(
    0,
    Math.floor(
      (new Date(alarm.cleared_at || now).getTime() -
        new Date(alarm.raised_at).getTime()) /
        1000,
    ),
  );
  const duration =
    durationSeconds >= 3600
      ? `${Math.floor(durationSeconds / 3600)}h ${Math.floor((durationSeconds % 3600) / 60)}m`
      : `${Math.floor(durationSeconds / 60)}m ${durationSeconds % 60}s`;
  const [expanded, setExpanded] = useState(false);
  const [events, setEvents] = useState<Transition[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!expanded) return;
    const abort = new AbortController();
    void request<Transition[]>(`/api/alarms/${alarm.id}/history`, {
      signal: abort.signal,
    })
      .then((history) => {
        if (abort.signal.aborted) return;
        setEvents(history);
        setError("");
      })
      .catch(() => {
        if (!abort.signal.aborted)
          setError("Could not load event details. Close and reopen to retry.");
      });
    return () => abort.abort();
  }, [expanded, alarm.id, alarm.status, alarm.severity, request]);
  return (
    <article
      className={`alarm-row ${alarm.status === "CLEARED" ? "alarm-cleared" : ""}`}
    >
      <div className="alarm-row-main">
        <span
          className={`severity-marker ${alarm.severity === "CRITICAL" ? "severity-critical" : ""}`}
          aria-label={alarm.severity}
        />
        <div className="alarm-description">
          <div className="alarm-title">
            <strong>
              {label} · {alarm.metric}
            </strong>
            <span
              className={`status-pill ${alarm.status === "CLEARED" ? "status-good" : "status-alert"}`}
            >
              {alarm.status === "IMPORTED"
                ? "Imported history"
                : alarm.status === "CLEARED"
                  ? "Cleared"
                  : alarm.severity === "CRITICAL"
                    ? "Critical"
                    : "Warning"}
            </span>
          </div>
          <p>{alarm.message}</p>
          <span className="muted">
            Raised {dateTime(alarm.raised_at)} · Duration {duration}
            {alarm.acknowledged_by
              ? ` · Acknowledged by ${alarm.acknowledged_by}`
              : ""}
            {alarm.cleared_at ? ` · Cleared ${dateTime(alarm.cleared_at)}` : ""}
          </span>
        </div>
        <div className="alarm-actions">
          {alarm.status === "ACTIVE" && canAcknowledge && (
            <button
              className="button"
              disabled={busy}
              onClick={() => acknowledge(alarm.id)}
            >
              Acknowledge
            </button>
          )}
          {alarm.status === "ACKNOWLEDGED" && (
            <span className="muted">Acknowledged</span>
          )}
          <button
            className="icon-button"
            aria-label={`Event history for ${label} ${alarm.metric}`}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            <ChevronDown size={18} />
          </button>
        </div>
      </div>
      {expanded && (
        <div className="event-timeline">
          {error ? (
            <p role="alert">{error}</p>
          ) : !events.length ? (
            <p>Loading event history…</p>
          ) : (
            events.map((event) => (
              <div key={event.id}>
                <span className="timeline-dot" />
                <div>
                  <strong>
                    {event.kind.toLowerCase().replaceAll("_", " ")}
                  </strong>
                  <time>
                    {dateTime(event.occurred_at)}
                    {event.actor ? ` · ${event.actor}` : ""}
                  </time>
                  <p>
                    {event.kind === "IMPORTED"
                      ? "Preserved from the previous application's event history."
                      : event.details}
                  </p>
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </article>
  );
}
