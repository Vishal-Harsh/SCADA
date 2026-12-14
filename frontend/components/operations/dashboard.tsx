"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  Bell,
  Clock3,
  LayoutGrid,
  LogOut,
  Moon,
  Pause,
  Play,
  RefreshCw,
  Settings2,
  Sun,
  X,
} from "lucide-react";
import { useOperations } from "@/lib/use-operations";
import { ADMIN_REQUIRED } from "@/lib/provider-session";
import { dateTime, type Machine, type Session } from "@/lib/operations-types";
import { FleetView } from "./fleet-view";
import { AlarmsView } from "./alarms-view";
import { HistoryView } from "./history-view";
import { MachineEditor } from "./machine-editor";
import { MachineDetail } from "./machine-detail";
import { SettingsView } from "./settings-view";
import { WorkshopFloor } from "./workshop-floor";

export default function OperationsDashboard() {
  const operations = useOperations();
  const { session, busy, error } = operations;
  const [dark, setDark] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  useEffect(() => {
    const timer = setTimeout(
      () => setDark(localStorage.getItem("equipment-theme") === "dark"),
      0,
    );
    return () => clearTimeout(timer);
  }, []);
  function toggleTheme() {
    setDark((value) => {
      localStorage.setItem("equipment-theme", value ? "light" : "dark");
      return !value;
    });
  }
  if (!operations.ready)
    return (
      <main className="operations signin-shell">
        <div className="loading-state">
          <Activity size={28} />
          <p>Connecting to equipment operations…</p>
        </div>
      </main>
    );
  if (!session)
    return (
      <main
        className="operations signin-shell"
        data-theme={dark ? "dark" : "light"}
      >
        <section className="signin-card">
          <Brand />
          <h1>{operations.auth ? "Sign in" : "Service unavailable"}</h1>
          <p className="muted">
            {operations.auth
              ? "Monitor your equipment and review alarms."
              : "Could not reach the sign-in service. Check the connection and try again."}
          </p>
          {error && operations.auth && (
            <div className="inline-error" role="alert">
              {error}
            </div>
          )}
          {!operations.auth ? (
            <button
              className="button button-primary"
              onClick={() => window.location.reload()}
            >
              Retry connection
            </button>
          ) : operations.auth.mode === "oidc" ? (
            <button
              className="button button-primary"
              disabled={busy}
              onClick={() => void operations.signInWithProvider()}
            >
              {busy
                ? "Opening sign-in…"
                : error === ADMIN_REQUIRED
                  ? "Use a different account"
                  : "Continue with organisation sign-in"}
            </button>
          ) : (
            <form
              className="form-stack"
              onSubmit={(event) => {
                event.preventDefault();
                void operations
                  .login(username, password)
                  .then(() => setPassword(""));
              }}
            >
              <label>
                Username
                <input
                  autoComplete="username"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  required
                />
              </label>
              <label>
                Password
                <input
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                />
              </label>
              <button className="button button-primary" disabled={busy}>
                {busy ? "Signing in…" : "Sign in"}
              </button>
            </form>
          )}
          {operations.auth?.mode === "local" && (
            <p className="signin-caption">
              Local demo accounts are configured by your administrator.
            </p>
          )}
        </section>
      </main>
    );

  return (
    <Workspace
      operations={operations}
      session={session}
      dark={dark}
      toggleTheme={toggleTheme}
    />
  );
}

function Brand() {
  return (
    <div className="ops-brand">
      <span className="brand-mark" aria-hidden="true" />
      <strong>SCADA</strong>
    </div>
  );
}

function Workspace({
  operations,
  session,
  dark,
  toggleTheme,
}: {
  operations: ReturnType<typeof useOperations>;
  session: Session;
  dark: boolean;
  toggleTheme: () => void;
}) {
  const { fleet, busy, error, notice, connected } = operations;
  const [tab, setTab] = useState("fleet");
  const [workersPaused, setWorkersPaused] = useState(
    () => localStorage.getItem("workshop-motion") === "paused",
  );
  const motionLabel = workersPaused
    ? "Resume background workers"
    : "Pause background workers";
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [historyMachine, setHistoryMachine] = useState("");
  const [editor, setEditor] = useState<Machine | "new" | null>(null);
  const machine = fleet?.machines.find((asset) => asset.id === selected);
  const navigation = [
    { id: "fleet", label: "Fleet", icon: LayoutGrid },
    { id: "alarms", label: "Alarms", icon: Bell },
    { id: "history", label: "History", icon: Clock3 },
    ...(session?.role === "admin"
      ? [{ id: "settings", label: "Settings", icon: Settings2 }]
      : []),
  ];

  return (
    <div className="operations" data-theme={dark ? "dark" : "light"}>
      {!dark && <WorkshopFloor paused={workersPaused} />}
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      <header className="ops-header">
        <div className="ops-masthead">
          <Brand />
          <nav className="ops-nav" aria-label="Main navigation">
            {navigation.map((item) => (
              <button
                key={item.id}
                aria-current={tab === item.id ? "page" : undefined}
                onClick={() => {
                  setTab(item.id);
                  operations.setError("");
                }}
              >
                <item.icon size={18} />
                <span>{item.label}</span>
                {item.id === "alarms" && !!fleet?.active_alarm_count && (
                  <span className="nav-count">{fleet.active_alarm_count}</span>
                )}
              </button>
            ))}
          </nav>

          <div className="header-actions">
            {!dark && (
              <button
                className="icon-button worker-motion"
                aria-label={motionLabel}
                title={motionLabel}
                onClick={() => {
                  localStorage.setItem(
                    "workshop-motion",
                    workersPaused ? "playing" : "paused",
                  );
                  setWorkersPaused(!workersPaused);
                }}
              >
                {workersPaused ? <Play size={17} /> : <Pause size={17} />}
              </button>
            )}
            <button
              className="icon-button"
              onClick={toggleTheme}
              aria-label={dark ? "Use light theme" : "Use dark theme"}
            >
              {dark ? <Sun size={18} /> : <Moon size={18} />}
            </button>
            <span className="account-label" title={session.username}>
              {session.username}
            </span>
            <button
              className="icon-button"
              onClick={operations.logout}
              aria-label="Sign out"
            >
              <LogOut size={18} />
            </button>
          </div>
        </div>
      </header>
      <main className="ops-main" id="main-content">
        {!connected && fleet && (
          <div className="inline-warning notification" role="alert">
            <span>
              Connection lost. Showing readings from{" "}
              {dateTime(fleet.server_time)}. Retrying automatically.
            </span>
            <button
              className="button"
              onClick={() => void operations.refresh()}
            >
              Retry now
            </button>
          </div>
        )}
        {error && (
          <div className="inline-error notification" role="alert">
            <span>{error}</span>
            <button
              className="icon-button"
              aria-label="Dismiss error"
              onClick={() => operations.setError("")}
            >
              <X size={16} />
            </button>
          </div>
        )}
        {notice && (
          <p className="inline-notice" role="status">
            {notice}
          </p>
        )}
        {!fleet ? (
          <div className="empty-state">
            <Activity size={28} />
            <h1>
              {operations.refreshFailed
                ? "Fleet unavailable"
                : "Connecting to the fleet…"}
            </h1>
            <p>Saved readings will appear when the service responds.</p>
            <button
              className="button"
              onClick={() => void operations.refresh()}
            >
              Retry connection
            </button>
          </div>
        ) : (
          <>
            {tab === "fleet" && (
              <FleetView
                workersPaused={dark ? undefined : workersPaused}
                fleet={fleet}
                connected={connected}
                search={search}
                setSearch={setSearch}
                select={setSelected}
                addMachine={
                  session.role === "admin"
                    ? () => {
                        operations.setError("");
                        setEditor("new");
                      }
                    : undefined
                }
              />
            )}
            {tab === "alarms" && (
              <AlarmsView
                fleet={fleet}
                request={operations.request}
                busy={busy}
                canAcknowledge={session.role !== "viewer" && connected}
                acknowledge={(id) =>
                  void operations.action(`/api/alarms/${id}/acknowledge`)
                }
              />
            )}
            {tab === "history" && fleet.machines.length > 0 && (
              <HistoryView
                fleet={fleet}
                request={operations.request}
                machineId={historyMachine}
                setMachineId={setHistoryMachine}
              />
            )}
            {tab === "history" && !fleet.machines.length && (
              <div className="empty-state">
                Add a machine to view its reading history.
              </div>
            )}
            {tab === "settings" && session.role === "admin" && (
              <SettingsView
                fleet={fleet}
                session={session}
                request={operations.request}
                action={operations.action}
                busy={busy || !connected}
                error={error}
                setError={operations.setError}
                setEditor={setEditor}
              />
            )}
            <footer className="workspace-footer">
              <span className="sync-label">
                <i className={connected ? "dot reporting" : "dot stale"} />
                {connected ? "Connected" : "Disconnected"}
              </span>
              <span className="sync-time">
                Last sync{" "}
                <time dateTime={fleet.server_time}>
                  {dateTime(fleet.server_time)}
                </time>
                <button
                  className="icon-button"
                  aria-label="Refresh fleet"
                  onClick={() => void operations.refresh()}
                >
                  <RefreshCw size={15} />
                </button>
              </span>
            </footer>
          </>
        )}
      </main>
      {fleet && editor && session.role === "admin" && (
        <MachineEditor
          machine={editor === "new" ? null : editor}
          presets={fleet.profiles}
          allowDemo={fleet.simulation_enabled === true}
          error={error}
          close={() => setEditor(null)}
          action={operations.action}
          request={operations.request}
          busy={busy || !connected}
        />
      )}
      {machine && fleet && (
        <MachineDetail
          machine={machine}
          fleet={fleet}
          connected={connected}
          close={() => setSelected(null)}
          openHistory={() => {
            setHistoryMachine(machine.id);
            setSelected(null);
            setTab("history");
          }}
        />
      )}
    </div>
  );
}
