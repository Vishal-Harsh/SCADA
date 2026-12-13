"use client";
import { useEffect, useId, useRef } from "react";
import { ArrowUpRight, X } from "lucide-react";
import {
  dateTime,
  formatReading,
  isReadingStale,
  machineMonitoring,
  machineReading,
  machineStatus,
  statusTone,
  type Fleet,
  type Machine,
} from "@/lib/operations-types";

export function Modal({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: React.ReactNode;
}) {
  const reference = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = reference.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);
  return (
    <dialog
      ref={reference}
      className="ops-dialog"
      aria-labelledby={titleId}
      onClose={close}
      onClick={(event) => {
        if (event.target === event.currentTarget) close();
      }}
    >
      <div className="dialog-header">
        <h2 id={titleId}>{title}</h2>
        <button
          type="button"
          className="icon-button"
          aria-label="Close panel"
          onClick={close}
        >
          <X size={20} />
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function MachineDetail({
  machine,
  fleet,
  close,
  openHistory,
  connected,
}: {
  machine: Machine;
  fleet: Fleet;
  close: () => void;
  openHistory: () => void;
  connected: boolean;
}) {
  const { profile, definitions } = machineMonitoring(fleet, machine);
  const publicHeatPump = machine.data_source === "heatpumpmonitor-public";
  const simulated = ["simulator", "simulated-external-pump"].includes(
    machine.data_source,
  );
  return (
    <Modal title={`${machine.name} · ${machine.profile_label}`} close={close}>
      <div className="dialog-body">
        <p className="eyebrow">Equipment identity</p>
        <h3 className="detail-name">{machine.equipment_name}</h3>
        <p className="muted">
          {machine.service} · {machine.location}
        </p>
        <div className="detail-status">
          <span className={`status-pill ${statusTone(machine, connected)}`}>
            {connected ? machineStatus(machine) : "Connection lost"}
          </span>
          <span className="muted">
            {publicHeatPump
              ? "Public measured readings"
              : simulated
                ? "Generated demo readings"
                : machine.data_source}
          </span>
        </div>
        {(!connected || machine.freshness === "stale") && (
          <p className="inline-warning">
            {!connected
              ? "Connection lost. All values are from the last successful sync."
              : machine.last_measured_at
                ? "Some readings are overdue. Check the times below."
                : "The first reading is overdue. Check the data source."}
          </p>
        )}
        <div className="detail-metrics">
          {profile.metrics.map((metric) => {
            const definition = definitions[metric];
            const value = machineReading(machine, metric);
            const stale = !connected || isReadingStale(machine, metric);
            return (
              <div className="metric-block" data-stale={stale} key={metric}>
                <span>{definition.label}</span>
                <strong>
                  {value
                    ? formatReading(value.value, definition.decimals)
                    : "—"}
                  <small>{definition.unit}</small>
                </strong>
                <p>
                  {value ? (
                    <>
                      {stale && <b>Last known · </b>}
                      <time dateTime={value.measured_at}>
                        {dateTime(value.measured_at)}
                      </time>
                    </>
                  ) : stale ? (
                    "Reading overdue"
                  ) : (
                    "Awaiting first reading"
                  )}
                </p>
              </div>
            );
          })}
        </div>
        <button
          type="button"
          className="button button-primary"
          onClick={openHistory}
        >
          Explore readings <ArrowUpRight size={16} />
        </button>
        <dl className="identity-list">
          {publicHeatPump && (
            <div>
              <dt>Data source</dt>
              <dd>
                <a
                  className="underline"
                  href="https://heatpumpmonitor.org/dashboard?id=2"
                  target="_blank"
                  rel="noreferrer"
                >
                  HeatpumpMonitor.org system #2
                </a>{" "}
                ·{" "}
                <a
                  className="underline"
                  href="https://creativecommons.org/licenses/by/4.0/"
                  target="_blank"
                  rel="noreferrer"
                >
                  CC BY 4.0
                </a>
              </dd>
            </div>
          )}
          <div>
            <dt>Equipment type</dt>
            <dd>{profile.description}</dd>
          </div>
          <div>
            <dt>Manufacturer</dt>
            <dd>{machine.manufacturer || "Unspecified"}</dd>
          </div>
          <div>
            <dt>Model</dt>
            <dd>{machine.model || "Unspecified"}</dd>
          </div>
          <div>
            <dt>Expected interval</dt>
            <dd>Every {profile.sample_interval_seconds} seconds</dd>
          </div>
          <div>
            <dt>Stale after</dt>
            <dd>{profile.stale_after_seconds} seconds</dd>
          </div>
        </dl>
        <details className="profile-rules">
          <summary>Configured alarm limits</summary>
          {!profile.rules.length && <p>No alarm limits are configured.</p>}
          {profile.rules.map((rule) => (
            <p key={rule.id}>
              {definitions[rule.metric].label}:{" "}
              {rule.operator === "outside"
                ? `outside ${rule.low}–${rule.high}`
                : `${rule.operator === "gt" ? ">" : rule.operator === "lt" ? "<" : "="} ${rule.threshold}`}{" "}
              {definitions[rule.metric].unit} · {rule.severity.toLowerCase()}{" "}
              after {rule.trigger_seconds}s
            </p>
          ))}
        </details>
      </div>
    </Modal>
  );
}
