"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  Bell,
  Clock3,
  LayoutGrid,
  LogOut,
  Moon,
  Settings2,
  Sun,
  X,
} from "lucide-react";
import { useOperations } from "@/lib/use-operations";
import { dateTime } from "@/lib/operations-types";
import { FleetView } from "./fleet-view";
import { AlarmsView } from "./alarms-view";
import { HistoryView } from "./history-view";
import { MachineDetail } from "./machine-detail";
import { SettingsView } from "./settings-view";

export default function OperationsDashboard() {
  const operations = useOperations();
  const { session, fleet, connected, busy, error, notice } = operations;
  const [tab, setTab] = useState("fleet");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [historyMachine, setHistoryMachine] = useState("MC_01");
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
  const machine = fleet?.machines.find((asset) => asset.id === selected);
  const navigation = [
    { id: "fleet", label: "Fleet", icon: LayoutGrid },
    { id: "alarms", label: "Alarms", icon: Bell },
    { id: "history", label: "History", icon: Clock3 },
    ...(session?.role === "admin"
      ? [{ id: "settings", label: "Settings", icon: Settings2 }]
      : []),
  ];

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
          <div className="brand-mark">
            <Activity size={24} />
          </div>
          <p className="eyebrow">Equipment operations</p>
          <h1>A clear view of your machines.</h1>
          <p className="muted">
            Sign in to inspect the fleet, review alarms and follow recorded
            events.
          </p>
          {error && (
            <div className="inline-error" role="alert">
              {error}
            </div>
          )}
          {operations.auth?.mode === "oidc" ? (
            <button
              className="button button-primary"
              onClick={() => void operations.signInWithProvider()}
            >
              Continue with organisation sign-in
            </button>
          ) : (
            <form
              className="form-stack"
              onSubmit={(event) => {
                event.preventDefault();
                void operations.login(username, password);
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
    <div className="operations" data-theme={dark ? "dark" : "light"}>
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>
      <header className="ops-header">
        <div className="ops-brand">
          <span className="brand-mark">
            <Activity size={21} />
          </span>
          <div>
            <strong>Equipment operations</strong>
            <span>Fleet monitoring workspace</span>
          </div>
        </div>
        <div className="header-actions">
          <span
            className={`connection-label ${connected ? "" : "connection-lost"}`}
          >
            <i className={connected ? "dot dot-green" : "dot"} />
            {connected ? "Dashboard connected" : "Connection unavailable"}
          </span>
          <button
            className="icon-button"
            onClick={toggleTheme}
            aria-label={dark ? "Use light theme" : "Use dark theme"}
          >
            {dark ? <Sun size={18} /> : <Moon size={18} />}
          </button>
          <span className="account-label">
            {session.username}
            <small>{session.role}</small>
          </span>
          <button
            className="icon-button"
            onClick={operations.logout}
            aria-label="Sign out"
          >
            <LogOut size={18} />
          </button>
        </div>
      </header>
      <div className="ops-layout">
        <aside className="ops-sidebar">
          <nav aria-label="Main navigation">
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
          <div className="sidebar-note">
            <span className="eyebrow">Workspace</span>
            <p>{fleet?.site.name || "Equipment fleet"}</p>
            <small>Read-only machine monitoring</small>
          </div>
        </aside>
        <main className="ops-main" id="main-content">
          {!connected && fleet && (
            <div className="inline-warning" role="alert">
              The dashboard cannot refresh. Measurements below are last known
              values; machine status may have changed.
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
                {connected ? "Loading your fleet…" : "Connecting to the fleet…"}
              </h1>
              <p>Saved readings will appear when the service responds.</p>
              <button
                className="button"
                onClick={() =>
                  void operations
                    .refresh()
                    .catch(() =>
                      operations.setError(
                        "Could not load the fleet. Check that the backend is running.",
                      ),
                    )
                }
              >
                Retry connection
              </button>
            </div>
          ) : (
            <>
              {tab === "fleet" && (
                <FleetView
                  fleet={fleet}
                  connected={connected}
                  search={search}
                  setSearch={setSearch}
                  select={setSelected}
                  openAlarms={() => setTab("alarms")}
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
                  busy={busy}
                  error={error}
                  setError={operations.setError}
                />
              )}
              <footer className="workspace-footer">
                <span>Last dashboard sync · {dateTime(fleet.server_time)}</span>
                <span>Equipment operations · v2</span>
              </footer>
            </>
          )}
        </main>
      </div>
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
