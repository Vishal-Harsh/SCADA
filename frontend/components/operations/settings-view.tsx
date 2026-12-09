"use client";
import { useEffect, useState } from "react";
import { Download, Plus, Upload } from "lucide-react";
import { API_URL } from "@/lib/use-operations";
import type { ApiRequest, Fleet, Session } from "@/lib/operations-types";
import { Modal } from "./machine-detail";

type Action = (path: string, options?: RequestInit) => Promise<boolean>;
type Status = {
  database: string;
  worker: string;
  notification_queue: number;
  notification_dead_letters: number;
  mode: string;
  authentication: string;
  webhook_configured: boolean;
};

export function SettingsView({
  fleet,
  session,
  request,
  action,
  busy,
  error,
  setError,
}: {
  fleet: Fleet;
  session: Session;
  request: ApiRequest;
  action: Action;
  busy: boolean;
  error: string;
  setError: (error: string) => void;
}) {
  const [status, setStatus] = useState<Status | null>(null);
  const [add, setAdd] = useState(false);
  const [restoreFile, setRestoreFile] = useState<File | null>(null);
  const [downloading, setDownloading] = useState(false);
  useEffect(() => {
    let stopped = false;
    void request<Status>("/api/admin/status")
      .then((value) => {
        if (!stopped) setStatus(value);
      })
      .catch(() => {});
    return () => {
      stopped = true;
    };
  }, [request]);
  const post = (body: unknown): RequestInit => ({
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

  async function download() {
    setDownloading(true);
    try {
      const response = await fetch(`${API_URL}/api/admin/backup`, {
        headers: { Authorization: `Bearer ${session.access_token}` },
        signal: AbortSignal.timeout(60000),
      });
      if (!response.ok)
        throw new Error("Backup download failed. Please retry.");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `equipment-backup-${new Date().toISOString().slice(0, 10)}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (exception) {
      setError(
        exception instanceof Error ? exception.message : "Backup failed.",
      );
    } finally {
      setDownloading(false);
    }
  }
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">Administrator workspace</p>
          <h1>Settings</h1>
          <p className="muted">
            Manage equipment, recovery and simulation away from the daily fleet
            view.
          </p>
        </div>
        <button
          className="button button-primary"
          onClick={() => {
            setError("");
            setAdd(true);
          }}
        >
          <Plus size={16} />
          Add machine
        </button>
      </div>
      {status && status.notification_dead_letters > 0 && (
        <p className="inline-warning" role="alert">
          {status.notification_dead_letters} notification events exhausted their
          delivery retries. Review the receiver and server logs.
        </p>
      )}
      <section className="panel">
        <div className="panel-heading">
          <h2>Service status</h2>
        </div>
        <div className="settings-stats">
          <div>
            <span>Storage</span>
            <strong>{status?.database || "Loading…"}</strong>
          </div>
          <div>
            <span>Ingestion service</span>
            <strong>{status?.worker || "Loading…"}</strong>
          </div>
          <div>
            <span>Sign-in</span>
            <strong>
              {status?.authentication === "local"
                ? "Local demo accounts"
                : status?.authentication || "Loading…"}
            </strong>
          </div>
          <div>
            <span>Notifications</span>
            <strong>
              {status
                ? status.webhook_configured
                  ? "Webhook configured"
                  : "No destination configured"
                : "Loading…"}
            </strong>
          </div>
        </div>
        {status && !status.webhook_configured && (
          <p className="settings-note">
            Alarms remain available in the app. External notifications require a
            configured destination; {status.notification_queue} events are
            queued.
          </p>
        )}
      </section>
      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>Backup and recovery</h2>
            <p className="muted">
              Includes equipment, readings, alarms and acknowledgements.
            </p>
          </div>
        </div>
        <div className="settings-actions">
          <button
            className="button"
            disabled={downloading || busy}
            onClick={() => void download()}
          >
            <Download size={16} />
            {downloading ? "Preparing backup…" : "Download backup"}
          </button>
          <label className="button upload-button">
            <Upload size={16} />
            Choose backup to restore
            <input
              type="file"
              accept=".json,application/json"
              disabled={busy}
              onChange={(event) => {
                setRestoreFile(event.target.files?.[0] || null);
                event.target.value = "";
              }}
            />
          </label>
        </div>
        <p className="settings-note">
          Store a copy outside this computer. An automatic local snapshot is
          made before a restore. Hosting backups must be configured separately.
        </p>
      </section>
      {status?.mode === "simulation" && (
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2>Simulation controls</h2>
              <p className="muted">
                Fictional equipment and generated readings. These controls never
                send machine commands.
              </p>
            </div>
          </div>
          <div className="simulation-list">
            {fleet.machines
              .filter((machine) => machine.data_source === "simulator")
              .map((machine) => (
                <div key={machine.id}>
                  <div>
                    <strong>{machine.name}</strong>
                    <p className="muted">{machine.equipment_name}</p>
                  </div>
                  <div className="simulation-controls">
                    <label>
                      <span className="sr-only">
                        Scenario for {machine.name}
                      </span>
                      <select
                        value={machine.simulation?.scenario || "normal"}
                        disabled={busy}
                        onChange={(event) =>
                          void action(
                            `/api/machines/${machine.id}/simulation`,
                            post({
                              paused: machine.simulation?.paused || false,
                              scenario: event.target.value,
                            }),
                          )
                        }
                      >
                        <option value="normal">Normal readings</option>
                        <option value="high_temperature">
                          High temperature
                        </option>
                      </select>
                    </label>
                    <button
                      className="button"
                      disabled={busy}
                      onClick={() =>
                        void action(
                          `/api/machines/${machine.id}/simulation`,
                          post({
                            paused: !machine.simulation?.paused,
                            scenario: machine.simulation?.scenario || "normal",
                          }),
                        )
                      }
                    >
                      {machine.simulation?.paused
                        ? "Resume readings"
                        : "Pause readings"}
                    </button>
                  </div>
                </div>
              ))}
          </div>
          <p className="settings-note">
            To try the alarm workflow: choose high temperature, wait for the
            trigger duration, acknowledge in Alarms, then choose normal
            readings. Pause a machine for 15 seconds to see stale data.
          </p>
        </section>
      )}
      {add && (
        <AddMachine
          fleet={fleet}
          error={error}
          close={() => setAdd(false)}
          action={action}
          busy={busy}
        />
      )}
      {restoreFile && (
        <Modal
          title="Restore operational state?"
          close={() => setRestoreFile(null)}
        >
          <div className="dialog-body">
            {error && (
              <p className="inline-error" role="alert">
                {error}
              </p>
            )}
            <p>
              This replaces the current operational state with{" "}
              <strong>{restoreFile.name}</strong>, including readings and
              alarms. A snapshot of the current state will be saved first.
            </p>
            <p className="muted">
              The backup must match the configured equipment profiles. Sign-in
              credentials are managed separately.
            </p>
            <div className="settings-actions">
              <button
                className="button"
                disabled={busy}
                onClick={() => setRestoreFile(null)}
              >
                Cancel
              </button>
              <button
                className="button button-primary"
                disabled={busy}
                onClick={async () => {
                  const body = new FormData();
                  body.append("file", restoreFile);
                  if (await action("/api/admin/restore", { body }))
                    setRestoreFile(null);
                }}
              >
                {busy ? "Restoring…" : "Restore backup"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

function AddMachine({
  fleet,
  error,
  close,
  action,
  busy,
}: {
  fleet: Fleet;
  error: string;
  close: () => void;
  action: Action;
  busy: boolean;
}) {
  return (
    <Modal title="Add a machine" close={close}>
      <form
        className="dialog-body form-stack"
        onSubmit={async (event) => {
          event.preventDefault();
          const data = Object.fromEntries(new FormData(event.currentTarget));
          const body = {
            ...data,
            manufacturer: "Unspecified",
            model: "Unspecified",
          };
          if (
            await action("/api/machines", {
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body),
            })
          )
            close();
        }}
      >
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
        <p className="muted">
          Assign an existing profile. Its measurements and rules appear in the
          shared dashboard automatically.
        </p>
        <label>
          Asset ID
          <input
            name="id"
            placeholder="MT_02"
            pattern="[A-Za-z0-9_-]{1,80}"
            maxLength={80}
            required
          />
        </label>
        <label>
          Display name
          <input name="name" placeholder="Motor 2" maxLength={80} required />
        </label>
        <label>
          Equipment name
          <input
            name="equipment_name"
            placeholder="Auxiliary circulation drive motor"
            maxLength={160}
            required
          />
        </label>
        <label>
          Profile
          <select name="profile">
            {Object.entries(fleet.profiles).map(([key, profile]) => (
              <option key={key} value={key}>
                {profile.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Service
          <input
            name="service"
            defaultValue="Cooling-water circulation"
            maxLength={160}
            required
          />
        </label>
        <label>
          Location
          <input
            name="location"
            defaultValue="Demo plant · Pump room"
            maxLength={160}
            required
          />
        </label>
        <label>
          Data source
          <input
            name="data_source"
            defaultValue="simulator"
            pattern="[A-Za-z0-9_-]{1,80}"
            maxLength={80}
            required
          />
        </label>
        <button className="button button-primary" disabled={busy}>
          {busy ? "Adding…" : "Add machine"}
        </button>
      </form>
    </Modal>
  );
}
