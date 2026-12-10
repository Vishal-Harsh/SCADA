"use client";

import { useRef, useState } from "react";
import {
  dateTime,
  type AlarmLimits,
  type ApiRequest,
  type Machine,
  type MachineMeasurement,
  type MonitoringChange,
  type MonitoringConfiguration,
  type Profile,
} from "@/lib/operations-types";
import { Modal } from "./machine-detail";

type Action = (path: string, options?: RequestInit) => Promise<boolean>;
type Draft = {
  row: number;
  label: string;
  key: string;
  unit: string;
  tag: string;
  direction: "off" | AlarmLimits["direction"];
  warning: string;
  critical: string;
  delay: string;
  recovery: string;
  margin: string;
  saved: boolean;
};

function draft(row: number, measurement?: MachineMeasurement): Draft {
  return {
    row,
    label: measurement?.label ?? "",
    key: measurement?.key ?? "",
    unit: measurement?.unit ?? "",
    tag: measurement?.sensor_tag ?? "",
    direction: measurement?.alarm?.direction ?? "off",
    warning: String(measurement?.alarm?.warning ?? ""),
    critical: String(measurement?.alarm?.critical ?? ""),
    delay: String(measurement?.alarm?.trigger_seconds ?? 0),
    recovery: String(measurement?.alarm?.recovery_seconds ?? 0),
    margin: String(measurement?.alarm?.clear_margin ?? 0),
    saved: !!measurement,
  };
}

function limitText(measurement: MachineMeasurement | undefined) {
  if (!measurement?.alarm) return "No thresholds";
  const { alarm, unit } = measurement;
  const thresholds = [
    alarm.warning !== null &&
      `Warning ${alarm.direction} ${alarm.warning} ${unit}`,
    alarm.critical !== null &&
      `Critical ${alarm.direction} ${alarm.critical} ${unit}`,
  ].filter(Boolean);
  if (alarm.trigger_seconds) thresholds.push(`after ${alarm.trigger_seconds}s`);
  if (alarm.recovery_seconds)
    thresholds.push(`recovery after ${alarm.recovery_seconds}s`);
  if (alarm.clear_margin)
    thresholds.push(`clear margin ${alarm.clear_margin} ${unit}`);
  return thresholds.join(" · ");
}

export function MachineEditor({
  machine,
  presets,
  allowDemo,
  action,
  request,
  close,
  busy,
  error,
}: {
  machine: Machine | null;
  presets: Record<string, Profile>;
  allowDemo: boolean;
  action: Action;
  request: ApiRequest;
  close: () => void;
  busy: boolean;
  error: string;
}) {
  const [step, setStep] = useState<"machine" | "measurements" | "review">(
    machine ? "measurements" : "machine",
  );
  const [name, setName] = useState(machine?.name ?? "");
  const [machineKey, setMachineKey] = useState(machine?.id ?? "");
  const [location, setLocation] = useState(machine?.location ?? "");
  const [presetKey, setPresetKey] = useState("");
  const [equipmentName, setEquipmentName] = useState("");
  const [service, setService] = useState("");
  const [source, setSource] = useState(
    machine?.data_source ?? (allowDemo ? "simulator" : "site-gateway"),
  );
  const [rows, setRows] = useState<Draft[]>(
    () =>
      machine?.monitoring?.measurements.map((measurement, index) =>
        draft(index, measurement),
      ) ?? [draft(0)],
  );
  const nextRow = useRef(rows.length);
  const [interval, setIntervalSeconds] = useState(
    String(machine?.monitoring?.sample_interval_seconds ?? 5),
  );
  const [stale, setStaleSeconds] = useState(
    String(machine?.monitoring?.stale_after_seconds ?? 20),
  );
  const [localError, setLocalError] = useState("");
  const [preview, setPreview] = useState<MonitoringConfiguration | null>(null);
  const [audit, setAudit] = useState<MonitoringChange[] | null>(null);
  const [auditError, setAuditError] = useState("");
  const [loadingAudit, setLoadingAudit] = useState(false);
  const isDemo = source === "simulator";
  const preset = presetKey ? presets[presetKey] : undefined;
  const editPath = `/api/machines/${encodeURIComponent(machineKey)}/monitoring`;

  function changeRow(row: number, changes: Partial<Draft>) {
    setRows((current) =>
      current.map((item) =>
        item.row === row ? { ...item, ...changes } : item,
      ),
    );
  }

  function review() {
    const keys = rows.map((item) => item.key.toLowerCase());
    if (new Set(keys).size !== keys.length) {
      setLocalError("Give each measurement a different reading key.");
      return;
    }
    if (Number(stale) <= Number(interval)) {
      setLocalError(
        "The stale timeout must be longer than the reading interval.",
      );
      return;
    }
    const measurements: MachineMeasurement[] = [];
    for (const item of rows) {
      if (!item.label.trim() || !item.unit.trim()) {
        setLocalError("Enter a name and unit for each measurement.");
        return;
      }
      const warning = item.warning === "" ? null : Number(item.warning);
      const critical = item.critical === "" ? null : Number(item.critical);
      if (item.direction !== "off") {
        if (warning === null && critical === null) {
          setLocalError(
            `Enter a warning or critical threshold for ${item.label}.`,
          );
          return;
        }
        if (
          warning !== null &&
          critical !== null &&
          (item.direction === "above"
            ? critical <= warning
            : critical >= warning)
        ) {
          setLocalError(
            `Put the critical limit for ${item.label} farther from normal than the warning limit.`,
          );
          return;
        }
      }
      measurements.push({
        key: item.key,
        label: item.label.trim(),
        unit: item.unit.trim(),
        sensor_tag: item.tag.trim() || null,
        alarm:
          item.direction === "off"
            ? null
            : {
                direction: item.direction,
                warning,
                critical,
                trigger_seconds: Number(item.delay),
                recovery_seconds: Number(item.recovery),
                clear_margin: Number(item.margin),
              },
      });
    }
    setPreview({
      measurements,
      sample_interval_seconds: Number(interval),
      stale_after_seconds: Number(stale),
    });
    setStep("review");
  }

  async function save() {
    if (!preview && !preset) return;
    const path = machine ? editPath : "/api/machines";
    const payload = machine
      ? { revision: machine.monitoring_revision, monitoring: preview }
      : {
          id: machineKey,
          name: name.trim(),
          equipment_name: preset
            ? equipmentName.trim() || name.trim()
            : name.trim(),
          service: service.trim() || "Unspecified",
          location: location.trim() || "Unspecified",
          profile: preset ? presetKey : "custom",
          data_source: source,
          ...(preset ? {} : { monitoring: preview }),
        };
    if (
      await action(path, {
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      })
    ) {
      close();
    }
  }

  async function loadAudit() {
    setLoadingAudit(true);
    setAuditError("");
    try {
      setAudit(await request<MonitoringChange[]>(editPath + "/history"));
    } catch (exception) {
      setAuditError(
        exception instanceof Error
          ? exception.message
          : "Configuration history is unavailable.",
      );
    } finally {
      setLoadingAudit(false);
    }
  }

  return (
    <Modal title={machine ? `Configure ${name}` : "Add machine"} close={close}>
      <form
        className="dialog-body form-stack machine-editor"
        onSubmit={(event) => {
          event.preventDefault();
          setLocalError("");
          if (step === "machine") {
            if (!name.trim()) setLocalError("Enter the machine name.");
            else setStep(preset ? "review" : "measurements");
          } else if (step === "measurements") review();
          else void save();
        }}
      >
        <p className="eyebrow">
          {step === "machine"
            ? "1 · Machine details"
            : step === "measurements"
              ? "2 · Measurements and limits"
              : "3 · Review configuration"}
        </p>
        {(localError || (step === "review" && error)) && (
          <p className="inline-error" role="alert">
            {localError || error}
          </p>
        )}

        {step === "machine" && (
          <>
            <label>
              Machine name
              <input
                value={name}
                required
                maxLength={80}
                onChange={(event) => {
                  const value = event.target.value;
                  setMachineKey((current) =>
                    current === assetKey(name) ? assetKey(value) : current,
                  );
                  setName(value);
                }}
                placeholder="Workshop fan"
              />
            </label>
            <div className="editor-grid">
              <label>
                Machine ID
                <input
                  value={machineKey}
                  required
                  maxLength={80}
                  pattern="[A-Za-z0-9_\x2D]{1,80}"
                  onChange={(event) => setMachineKey(event.target.value)}
                />
              </label>
              <label>
                Location{" "}
                <input
                  value={location}
                  maxLength={160}
                  onChange={(event) => setLocation(event.target.value)}
                  placeholder="Optional"
                />
              </label>
            </div>
            <label>
              Data source
              <select
                value={isDemo ? "demo" : "gateway"}
                onChange={(event) =>
                  setSource(
                    event.target.value === "demo"
                      ? "simulator"
                      : "site-gateway",
                  )
                }
              >
                {allowDemo && <option value="demo">Simulated readings</option>}
                <option value="gateway">Readings from a gateway</option>
              </select>
            </label>
            {!isDemo && (
              <label>
                Gateway source name
                <input
                  value={source}
                  required
                  pattern="[A-Za-z0-9_\x2D]{1,80}"
                  maxLength={80}
                  onChange={(event) => setSource(event.target.value)}
                />
              </label>
            )}
            <details className="editor-disclosure">
              <summary>Use an existing profile</summary>
              <label>
                Measurement setup
                <select
                  value={presetKey}
                  onChange={(event) => setPresetKey(event.target.value)}
                >
                  <option value="">Define my own measurements</option>
                  {Object.entries(presets).map(([key, profile]) => (
                    <option key={key} value={key}>
                      {profile.label}
                    </option>
                  ))}
                </select>
              </label>
              {preset && (
                <div className="editor-grid">
                  <label>
                    Equipment name{" "}
                    <input
                      value={equipmentName}
                      maxLength={160}
                      placeholder="Optional"
                      onChange={(event) => setEquipmentName(event.target.value)}
                    />
                  </label>
                  <label>
                    Service{" "}
                    <input
                      value={service}
                      maxLength={160}
                      placeholder="Optional"
                      onChange={(event) => setService(event.target.value)}
                    />
                  </label>
                </div>
              )}
            </details>
          </>
        )}

        {step === "measurements" && (
          <>
            {rows.map((item, index) => (
              <MeasurementFields
                key={item.row}
                item={item}
                number={index + 1}
                isDemo={isDemo}
                change={(changes) => changeRow(item.row, changes)}
                remove={
                  !item.saved && rows.length > 1
                    ? () =>
                        setRows((current) =>
                          current.filter((row) => row.row !== item.row),
                        )
                    : undefined
                }
              />
            ))}
            <button
              className="button"
              type="button"
              disabled={rows.length >= 20}
              onClick={() => {
                const item = draft(nextRow.current++);
                setRows((current) => [...current, item]);
              }}
            >
              Add measurement
            </button>
            <details className="editor-disclosure">
              <summary>Reading timing</summary>
              <div className="editor-grid">
                <label>
                  Expected interval (seconds)
                  <input
                    type="number"
                    min={1}
                    max={3600}
                    required
                    value={interval}
                    onChange={(event) => setIntervalSeconds(event.target.value)}
                  />
                </label>
                <label>
                  Mark stale after (seconds)
                  <input
                    type="number"
                    min={2}
                    max={86400}
                    required
                    value={stale}
                    onChange={(event) => setStaleSeconds(event.target.value)}
                  />
                </label>
              </div>
            </details>
            {machine && (
              <details
                className="editor-disclosure"
                onToggle={(event) => {
                  if (event.currentTarget.open && !audit && !loadingAudit)
                    void loadAudit();
                }}
              >
                <summary>Configuration history</summary>
                {loadingAudit && <p role="status">Loading changes…</p>}
                {auditError && (
                  <p className="inline-error" role="alert">
                    {auditError}
                  </p>
                )}
                {audit?.map((change) => (
                  <div key={change.revision} className="editor-review-row">
                    <strong>Revision {change.revision}</strong>
                    <p className="muted">
                      {dateTime(change.occurred_at)} · {change.actor}
                    </p>
                    {change.after.measurements.flatMap((measurement) => {
                      const prior = change.before?.measurements.find(
                        (item) => item.key === measurement.key,
                      );
                      return [
                        (!prior ||
                          limitText(prior) !== limitText(measurement)) && (
                          <p key={`${measurement.key}-limits`}>
                            {measurement.label} ·{" "}
                            {prior ? `${limitText(prior)} → ` : ""}
                            {limitText(measurement)}
                          </p>
                        ),
                        prior && prior.label !== measurement.label && (
                          <p key={`${measurement.key}-name`}>
                            Renamed {prior.label} to {measurement.label}
                          </p>
                        ),
                        prior &&
                          prior.sensor_tag !== measurement.sensor_tag && (
                            <p key={`${measurement.key}-tag`}>
                              {measurement.label} sensor tag ·{" "}
                              {prior.sensor_tag || prior.key} →{" "}
                              {measurement.sensor_tag || measurement.key}
                            </p>
                          ),
                      ];
                    })}
                    {change.before &&
                      change.before.sample_interval_seconds !==
                        change.after.sample_interval_seconds && (
                        <p>
                          Expected interval ·{" "}
                          {change.before.sample_interval_seconds}s →{" "}
                          {change.after.sample_interval_seconds}s
                        </p>
                      )}
                    {change.before &&
                      change.before.stale_after_seconds !==
                        change.after.stale_after_seconds && (
                        <p>
                          Stale timeout · {change.before.stale_after_seconds}s →{" "}
                          {change.after.stale_after_seconds}s
                        </p>
                      )}
                  </div>
                ))}
              </details>
            )}
          </>
        )}

        {step === "review" && preset && (
          <div className="editor-review-row">
            <h3>{name.trim()}</h3>
            <p>
              {machineKey} · {preset.label} profile
            </p>
            <p className="muted">{isDemo ? "Simulated readings" : source}</p>
            <p className="muted">{preset.metrics.join(", ")}</p>
          </div>
        )}
        {step === "review" && preview && !preset && (
          <>
            <div>
              <h3>{name.trim()}</h3>
              <p className="muted">
                {machineKey} · {isDemo ? "Simulated readings" : source}
              </p>
            </div>
            {preview.measurements.map((measurement) => (
              <div className="editor-review-row" key={measurement.key}>
                <strong>
                  {measurement.label} ({measurement.unit})
                </strong>
                <p className="muted">{limitText(measurement)}</p>
                {!isDemo && (
                  <small>
                    {measurement.sensor_tag ?? measurement.key} →{" "}
                    {measurement.key}
                  </small>
                )}
              </div>
            ))}
            <p className="muted">
              Expect readings every {preview.sample_interval_seconds}s. Mark
              stale after {preview.stale_after_seconds}s.
            </p>
            {!isDemo && (
              <details className="editor-disclosure">
                <summary>Gateway mapping</summary>
                <pre>
                  {JSON.stringify(
                    {
                      machine_id: machineKey,
                      source,
                      metrics: Object.fromEntries(
                        preview.measurements.map((measurement) => [
                          measurement.key,
                          {
                            tag: measurement.sensor_tag ?? measurement.key,
                            unit: measurement.unit,
                          },
                        ]),
                      ),
                    },
                    null,
                    2,
                  )}
                </pre>
              </details>
            )}
          </>
        )}

        <div className="settings-actions editor-actions">
          {step !== "machine" && !(machine && step === "measurements") && (
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => {
                setLocalError("");
                setStep(
                  step === "review" && !preset ? "measurements" : "machine",
                );
              }}
            >
              Back
            </button>
          )}
          <button
            type="submit"
            disabled={busy}
            className="button button-primary"
          >
            {step === "review"
              ? busy
                ? "Saving…"
                : machine
                  ? "Save changes"
                  : "Add machine"
              : step === "machine"
                ? preset
                  ? "Review configuration"
                  : "Continue to measurements"
                : "Review configuration"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function assetKey(value: string) {
  return value
    .toUpperCase()
    .trim()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 80);
}

function readingKey(value: string) {
  return assetKey(value)
    .toLowerCase()
    .replace(/^[^a-z]+/, "")
    .slice(0, 40);
}

function MeasurementFields({
  item,
  number,
  isDemo,
  change,
  remove,
}: {
  item: Draft;
  number: number;
  isDemo: boolean;
  change: (changes: Partial<Draft>) => void;
  remove?: () => void;
}) {
  return (
    <fieldset className="measurement-fieldset">
      <legend>Measurement {number}</legend>
      <div className="editor-grid">
        <label>
          Measurement name
          <input
            required
            maxLength={80}
            value={item.label}
            placeholder="Shaft speed"
            onChange={(event) => {
              const label = event.target.value;
              change({
                label,
                key:
                  !item.saved && item.key === readingKey(item.label)
                    ? readingKey(label)
                    : item.key,
              });
            }}
          />
        </label>
        <label>
          Unit{" "}
          <input
            required
            maxLength={30}
            value={item.unit}
            readOnly={item.saved}
            placeholder="RPM"
            onChange={(event) => change({ unit: event.target.value })}
          />
        </label>
        <label>
          Reading key
          <input
            required
            pattern="[A-Za-z][A-Za-z0-9_]{0,39}"
            maxLength={40}
            readOnly={item.saved}
            value={item.key}
            onChange={(event) => change({ key: event.target.value })}
            placeholder="shaft_speed"
          />
        </label>
        {!isDemo && (
          <label>
            Sensor tag{" "}
            <input
              maxLength={160}
              value={item.tag}
              onChange={(event) => change({ tag: event.target.value })}
              placeholder="Optional"
            />
          </label>
        )}
      </div>
      <label>
        Alarm direction
        <select
          value={item.direction}
          onChange={(event) =>
            change({ direction: event.target.value as Draft["direction"] })
          }
        >
          <option value="off">No threshold</option>
          <option value="above">Reading goes above the limit</option>
          <option value="below">Reading goes below the limit</option>
        </select>
      </label>
      {item.direction !== "off" && (
        <>
          <div className="editor-grid">
            <label>
              Warning threshold{" "}
              <input
                type="number"
                step="any"
                min={-1e9}
                max={1e9}
                value={item.warning}
                onChange={(event) => change({ warning: event.target.value })}
              />
            </label>
            <label>
              Critical threshold{" "}
              <input
                type="number"
                step="any"
                min={-1e9}
                max={1e9}
                value={item.critical}
                onChange={(event) => change({ critical: event.target.value })}
              />
            </label>
          </div>
          <details className="editor-disclosure">
            <summary>Alarm timing and recovery</summary>
            <div className="editor-grid">
              <label>
                Trigger delay (seconds){" "}
                <input
                  type="number"
                  required
                  min={0}
                  max={3600}
                  value={item.delay}
                  onChange={(event) => change({ delay: event.target.value })}
                />
              </label>
              <label>
                Recovery delay (seconds){" "}
                <input
                  type="number"
                  required
                  min={0}
                  max={3600}
                  value={item.recovery}
                  onChange={(event) => change({ recovery: event.target.value })}
                />
              </label>
              <label>
                Clear margin in this unit{" "}
                <input
                  type="number"
                  required
                  step="any"
                  min={0}
                  max={1e9}
                  value={item.margin}
                  onChange={(event) => change({ margin: event.target.value })}
                />
              </label>
            </div>
          </details>
        </>
      )}
      {remove && (
        <button type="button" className="button" onClick={remove}>
          Remove measurement
        </button>
      )}
    </fieldset>
  );
}
