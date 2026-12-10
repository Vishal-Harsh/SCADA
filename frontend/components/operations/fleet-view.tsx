import { ArrowUpRight, Cog, Droplets, Search } from "lucide-react";
import {
  dateTime,
  formatReading,
  machineMonitoring,
  machineReading,
  machineStatus,
  type Fleet,
  type Machine,
} from "@/lib/operations-types";

export function FleetView({
  fleet,
  connected,
  search,
  setSearch,
  select,
  openAlarms,
}: {
  fleet: Fleet;
  connected: boolean;
  search: string;
  setSearch: (value: string) => void;
  select: (id: string) => void;
  openAlarms: () => void;
}) {
  const showSearch = fleet.machines.length > 1;
  const machines = showSearch
    ? fleet.machines.filter((machine) =>
        `${machine.name} ${machine.equipment_name} ${machine.location}`
          .toLowerCase()
          .includes(search.toLowerCase()),
      )
    : fleet.machines;
  const reporting = fleet.machines.filter(
    (machine) => machine.freshness === "reporting",
  ).length;
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">{fleet.site.name}</p>
          <h1>
            Equipment fleet
            <span className="heading-count">{fleet.machines.length}</span>
          </h1>
          <p className="muted">
            Select a machine for its identity, readings and operating limits.
          </p>
        </div>
        {showSearch && (
          <label className="search-field">
            <Search size={17} />
            <span className="sr-only">Find a machine</span>
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Find a machine…"
            />
          </label>
        )}
      </div>
      <div className="fleet-summary">
        <span>
          <i className={connected ? "dot dot-green" : "dot"} />
          {connected
            ? `${reporting} of ${fleet.machines.length} reporting`
            : "Data connection unavailable"}
        </span>
        <button onClick={openAlarms}>
          {fleet.active_alarm_count} active{" "}
          {fleet.active_alarm_count === 1 ? "alarm" : "alarms"}
          <ArrowUpRight size={14} />
        </button>
        <span className="muted">
          {fleet.machines.length > 0 &&
          fleet.machines.every((machine) =>
            ["simulator", "simulated-external-pump"].includes(
              machine.data_source,
            ),
          )
            ? "Simulated equipment"
            : "Configured data sources"}
        </span>
      </div>
      <div className="fleet-grid">
        {machines.map((machine) => (
          <MachineCard
            key={machine.id}
            machine={machine}
            fleet={fleet}
            connected={connected}
            onSelect={() => select(machine.id)}
          />
        ))}
      </div>
      {!machines.length && (
        <div className="empty-state">
          {showSearch
            ? `No machines match “${search}”. Try an asset ID or equipment name.`
            : "No machines have been added yet."}
        </div>
      )}
      {fleet.site.description && (
        <p className="demo-caption">{fleet.site.description}</p>
      )}
    </>
  );
}

function MachineCard({
  machine,
  fleet,
  connected,
  onSelect,
}: {
  machine: Machine;
  fleet: Fleet;
  connected: boolean;
  onSelect: () => void;
}) {
  const stale = !connected || machine.freshness !== "reporting";
  const Icon = machine.profile === "pump" ? Droplets : Cog;
  const { profile, definitions } = machineMonitoring(fleet, machine);
  const metrics = profile.metrics.slice(0, 2);
  return (
    <button
      className={`machine-card ${!stale && machine.severity === "CRITICAL" ? "machine-critical" : ""}`}
      onClick={onSelect}
      aria-label={`${machine.name}, ${machine.equipment_name}, ${connected ? machineStatus(machine) : "connection unavailable"}`}
    >
      <div className="machine-card-top">
        <span className="equipment-icon">
          <Icon size={21} strokeWidth={1.6} />
        </span>
        <span
          className={`status-pill ${stale ? "status-stale" : machine.severity ? "status-alert" : "status-good"}`}
        >
          {connected ? machineStatus(machine) : "Connection lost"}
        </span>
      </div>
      <h2>
        {machine.name}
        <ArrowUpRight size={18} />
      </h2>
      <p className="machine-description">{machine.equipment_name}</p>
      <div className={`card-readings ${stale ? "readings-old" : ""}`}>
        {metrics.map((metric) => {
          const definition = definitions[metric];
          const value = machineReading(machine, metric);
          return (
            <div key={metric}>
              <span>{definition.label}</span>
              <strong>
                {value ? formatReading(value.value, definition.decimals) : "—"}
                <small>{definition.unit}</small>
              </strong>
            </div>
          );
        })}
      </div>
      <div className="machine-card-footer">
        <span>
          {stale && machine.last_measured_at ? "Last known · " : ""}
          {dateTime(machine.last_measured_at)}
        </span>
        <span>{machine.profile_label}</span>
      </div>
    </button>
  );
}
