import Image from "next/image";
import { useState } from "react";
import { ArrowUpRight, Cpu, Plus, Search, TriangleAlert } from "lucide-react";
import { WorkshopFloor } from "./workshop-floor";
import {
  dateTime,
  formatReading,
  isReadingStale,
  machineMonitoring,
  machineReading,
  machineStatus,
  primaryMetric,
  statusTone,
  type Fleet,
  type Machine,
} from "@/lib/operations-types";

type Filter = "all" | Machine["freshness"];

export function FleetView({
  workersPaused,
  fleet,
  connected,
  search,
  setSearch,
  select,
  addMachine,
}: {
  workersPaused?: boolean;
  fleet: Fleet;
  connected: boolean;
  search: string;
  setSearch: (value: string) => void;
  select: (id: string) => void;
  addMachine?: () => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const query = search.trim().toLowerCase();
  const counts = {
    all: fleet.machines.length,
    reporting: 0,
    stale: 0,
    awaiting: 0,
  };
  for (const machine of fleet.machines) counts[machine.freshness]++;
  const filters: [Filter, string][] = [
    ["all", "All machines"],
    ["reporting", "Reporting"],
    ["stale", "Stale"],
  ];
  if (counts.awaiting || filter === "awaiting")
    filters.push(["awaiting", "Awaiting"]);
  const machines = fleet.machines.filter(
    (machine) =>
      (!connected || filter === "all" || machine.freshness === filter) &&
      `${machine.name} ${machine.id} ${machine.equipment_name} ${machine.profile_label} ${machine.location}`
        .toLowerCase()
        .includes(query),
  );
  return (
    <section className="fleet-view" aria-labelledby="fleet-title">
      <div className="page-heading">
        <h1 id="fleet-title">Fleet overview</h1>
        {workersPaused !== undefined && (
          <WorkshopFloor compact paused={workersPaused} />
        )}
        {addMachine && (
          <button
            type="button"
            className="button button-primary add-machine"
            disabled={!connected}
            onClick={addMachine}
          >
            <Plus size={18} aria-hidden="true" /> Add machine
          </button>
        )}
      </div>
      {(fleet.machines.length > 1 || filter !== "all" || search) && (
        <div className="fleet-tools">
          {connected && (
            <div
              className="fleet-filters"
              role="group"
              aria-label="Filter by reading status"
            >
              {filters.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={filter === value}
                  onClick={() => setFilter(value)}
                >
                  {label} <span>{counts[value]}</span>
                </button>
              ))}
            </div>
          )}
          <label className="search-field">
            <Search size={17} aria-hidden="true" />
            <span className="sr-only">Find a machine</span>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Find a machine"
            />
          </label>
        </div>
      )}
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
        <div className="empty-state" role="status">
          {fleet.machines.length ? (
            <>
              <h2>No matching machines</h2>
              <button
                type="button"
                className="button"
                onClick={() => {
                  setSearch("");
                  setFilter("all");
                }}
              >
                Clear filters
              </button>
            </>
          ) : (
            <h2>No machines have been added yet.</h2>
          )}
        </div>
      )}
    </section>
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
  const { profile, definitions } = machineMonitoring(fleet, machine);
  const metric = primaryMetric(machine, profile);
  const definition = definitions[metric];
  const reading = definition && machineReading(machine, metric);
  const lastKnown = !connected || isReadingStale(machine, metric);
  const status = connected ? machineStatus(machine) : "Connection lost";
  const tone = statusTone(machine, connected);
  const illustration =
    machine.profile === "pump" || machine.profile === "motor"
      ? `/${machine.profile}.png`
      : null;
  const simulated = ["simulator", "simulated-external-pump"].includes(
    machine.data_source,
  );
  return (
    <button type="button" className="machine-card" onClick={onSelect}>
      <span className="machine-plate">
        <span className={`status-pill ${tone}`}>
          {tone === "status-alert" ? (
            <TriangleAlert size={15} aria-hidden="true" />
          ) : (
            <i className="dot" />
          )}
          {status}
        </span>
        <span className="machine-link" aria-hidden="true">
          <ArrowUpRight size={21} />
        </span>
        {illustration ? (
          <Image
            className="machine-image"
            src={illustration}
            alt=""
            width={1536}
            height={1024}
            sizes="(max-width: 560px) 78vw, (max-width: 960px) 40vw, 420px"
          />
        ) : (
          <Cpu
            className="machine-symbol"
            strokeWidth={1}
            size={120}
            aria-hidden="true"
          />
        )}
      </span>
      <span className="card-body">
        <span className="machine-identity">
          <strong>{machine.name}</strong>
          <span>
            {machine.equipment_name !== machine.name
              ? machine.equipment_name
              : machine.profile_label}
            {simulated && " · Simulated"}
          </span>
        </span>
        {definition && (
          <span className="card-reading" data-stale={lastKnown}>
            <strong>
              {reading
                ? formatReading(reading.value, definition.decimals)
                : "—"}
              <small>{definition.unit}</small>
            </strong>
            <span>{definition.label}</span>
          </span>
        )}
      </span>
      <span className="machine-card-footer">
        {reading ? (
          <>
            <span>{lastKnown ? "Last known" : "Measured"}</span>
            <time dateTime={reading.measured_at}>
              {dateTime(reading.measured_at)}
            </time>
          </>
        ) : (
          <span>
            {lastKnown ? "Reading overdue" : "Awaiting first reading"}
          </span>
        )}
      </span>
    </button>
  );
}
