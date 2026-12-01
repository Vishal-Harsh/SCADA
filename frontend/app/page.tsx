"use client";

import React, { useState, useEffect, useCallback, useRef } from "react";
import {
  LayoutDashboard,
  TrendingUp,
  BrainCircuit,
  WifiOff,
  RotateCcw,
  Download,
  Upload,
  Play,
  CheckCircle2,
  RefreshCw,
  Sliders,
  Moon,
  Sun,
  AlertTriangle,
  Clock,
  Cpu,
  ChevronRight
} from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  AreaChart,
  Area,
  BarChart,
  Bar
} from "recharts";

// Configuration
const BACKEND_URL = (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const POLLING_INTERVAL_MS = 5000;

type SensorReading = {
  Time: string;
  Machine: string;
  Temperature: number;
  Pressure: number;
  Vibration: number;
  Voltage: number;
  Current: number;
  Fault: number;
};

type AlertLog = {
  id: number;
  time: string;
  machine: string;
  parameter: string;
  value: number;
  threshold: number;
  severity: string;
  message: string;
  raised_at?: string;
  acknowledged_at?: string | null;
  acknowledged_by?: string | null;
  cleared_at?: string | null;
  status?: "ACTIVE" | "ACKNOWLEDGED" | "CLEARED";
  simulated?: boolean;
};

type EquipmentConfiguration = {
  profiles: Record<string, {
    label: string;
    description: string;
    metrics: string[];
    rules: Array<{ metric: string; operator: string; threshold?: number; low?: number; high?: number; severity: string }>;
  }>;
  machines: Array<{ id: string; name: string; profile: string }>;
};

type TelemetryStatus = {
  status: "online" | "stale" | "unknown";
  last_received_at: string | null;
  seconds_since_reading: number | null;
  stale_after_seconds: number;
  simulation_paused: boolean;
  mode: string;
};

type MachineStats = {
  avg_temp: number;
  max_temp: number;
  avg_vibration: number;
  max_vibration: number;
  avg_power_kw: number;
};

type DashboardAnalytics = {
  avg_temp: number;
  max_temp: number;
  avg_vibration: number;
  avg_power_kw: number;
  max_power_machine: string;
  machine_averages: Record<string, MachineStats>;
};

type PredictionResult = {
  failure_probability: number;
  status: "Healthy" | "Warning" | "Critical";
  recommendation: string;
};

type LoginResponse = {
  access_token: string;
  username: string;
  role: "admin" | "viewer";
};

function formatMachineName(machine: string) {
  return machine.replace(/^MC_0?/, "MC ");
}

// Reusable Minimalistic Custom Horizontal Spark Gauge component
function TelemetryCard({
  value,
  min,
  max,
  unit,
  label,
  warnThreshold,
  critThreshold
}: {
  value: number;
  min: number;
  max: number;
  unit: string;
  label: string;
  warnThreshold?: number | ((v: number) => boolean);
  critThreshold?: number | ((v: number) => boolean);
}) {
  const isCritical = typeof critThreshold === "function" ? critThreshold(value) : (critThreshold !== undefined && value >= critThreshold);
  const isWarning = typeof warnThreshold === "function" ? warnThreshold(value) : (warnThreshold !== undefined && value >= warnThreshold);

  let statusColor = "bg-primary";
  let statusTextColor = "text-primary font-bold";
  let cardBg = "bg-card";
  let cardBorder = "border-border";

  if (isCritical) {
    statusColor = "bg-red-500";
    statusTextColor = "text-red-600 dark:text-red-400 font-extrabold";
    cardBg = "bg-red-500/5";
    cardBorder = "border-red-500/40";
  } else if (isWarning) {
    statusColor = "bg-amber-500";
    statusTextColor = "text-amber-600 dark:text-amber-450 font-bold";
    cardBg = "bg-amber-500/5";
    cardBorder = "border-amber-500/40";
  }

  const pct = Math.max(0, Math.min(100, ((value - min) / (max - min)) * 100));

  return (
    <div className={`p-5 rounded-xl border-2 ${cardBorder} ${cardBg} flex flex-col justify-between min-h-32 transition-all duration-300 shadow-[0_2px_0_rgba(27,37,24,0.04)]`}>
      <div className="flex justify-between items-start">
        <span className="text-[11px] font-bold text-muted-foreground uppercase tracking-[0.12em]">{label}</span>
        <span className={`text-xs uppercase tracking-wider ${statusTextColor}`}>
          {isCritical ? "CRITICAL" : isWarning ? "WARNING" : "NORMAL"}
        </span>
      </div>
      <div className="flex items-baseline gap-2 my-2">
        <span className="text-3xl font-semibold font-mono tracking-tight text-foreground">{value.toFixed(1)}</span>
        <span className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">{unit}</span>
      </div>
      <div className="space-y-1">
        <div className="h-1.5 w-full bg-secondary rounded-full overflow-hidden">
          <div className={`h-full ${statusColor} rounded-full transition-all duration-500`} style={{ width: `${pct}%` }} />
        </div>
        <div className="flex justify-between text-xs text-muted-foreground font-mono font-semibold">
          <span>{min}</span>
          <span>{max}</span>
        </div>
      </div>
    </div>
  );
}

export default function SCADADashboard() {
  const [activeTab, setActiveTab] = useState("dashboard");
  const [theme, setTheme] = useState<"light" | "dark">("light"); // Default to clean light mode
  const [authToken, setAuthToken] = useState<string | null>(null);
  const [authReady, setAuthReady] = useState(false);
  const [authUsername, setAuthUsername] = useState("");
  const [authRole, setAuthRole] = useState<"admin" | "viewer" | null>(null);
  const [loginUsername, setLoginUsername] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [isSigningIn, setIsSigningIn] = useState(false);
  
  // Data States
  const [currentReadings, setCurrentReadings] = useState<SensorReading[]>([]);
  const [historicalData, setHistoricalData] = useState<SensorReading[]>([]);
  const [analytics, setAnalytics] = useState<DashboardAnalytics | null>(null);
  const [alerts, setAlerts] = useState<AlertLog[]>([]);
  const [equipmentConfig, setEquipmentConfig] = useState<EquipmentConfiguration | null>(null);
  const [telemetryStatus, setTelemetryStatus] = useState<TelemetryStatus | null>(null);
  const [isAlarmActionBusy, setIsAlarmActionBusy] = useState(false);
  const [isBackendConnected, setIsBackendConnected] = useState<boolean>(true);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [selectedMachine, setSelectedMachine] = useState<string>("MC_01");
  const [activeMachineCount, setActiveMachineCount] = useState<number>(0);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  const [isBackupBusy, setIsBackupBusy] = useState(false);
  const [isRestoreBusy, setIsRestoreBusy] = useState(false);
  const restoreInputRef = useRef<HTMLInputElement>(null);
  const [secondsSinceUpdate, setSecondsSinceUpdate] = useState<number>(0);

  // ML Predictor States
  const [predictInputs, setPredictInputs] = useState({
    Temperature: 65.0,
    Pressure: 40.0,
    Vibration: 2.8,
    Voltage: 220.0,
    Current: 12.5
  });
  const [predictionResult, setPredictionResult] = useState<PredictionResult | null>(null);
  const [isPredicting, setIsPredicting] = useState(false);

  useEffect(() => {
    const savedSession = sessionStorage.getItem("pump-monitor-session");
    let session: LoginResponse | null = null;
    if (savedSession) {
      try {
        session = JSON.parse(savedSession) as LoginResponse;
      } catch {
        sessionStorage.removeItem("pump-monitor-session");
      }
    }
    const readyTimer = setTimeout(() => {
      if (session) {
        setAuthToken(session.access_token);
        setAuthUsername(session.username);
        setAuthRole(session.role);
      }
      setAuthReady(true);
    }, 0);
    return () => clearTimeout(readyTimer);
  }, []);

  const handleLogout = useCallback(() => {
    sessionStorage.removeItem("pump-monitor-session");
    setAuthToken(null);
    setAuthUsername("");
    setAuthRole(null);
  }, []);

  const apiFetch = useCallback(async (path: string, options: RequestInit = {}) => {
    const headers = new Headers(options.headers);
    if (authToken) headers.set("Authorization", `Bearer ${authToken}`);
    const response = await fetch(`${BACKEND_URL}${path}`, { ...options, headers });
    if (response.status === 401) handleLogout();
    return response;
  }, [authToken, handleLogout]);

  const handleLogin = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setLoginError("");
    setIsSigningIn(true);
    try {
      const response = await fetch(`${BACKEND_URL}/api/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: loginUsername, password: loginPassword }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || "Sign-in failed.");
      const session = body as LoginResponse;
      sessionStorage.setItem("pump-monitor-session", JSON.stringify(session));
      setAuthToken(session.access_token);
      setAuthUsername(session.username);
      setAuthRole(session.role);
      setLoginPassword("");
    } catch (error) {
      setLoginError(error instanceof Error ? error.message : "Unable to sign in. Check the API connection.");
    } finally {
      setIsSigningIn(false);
    }
  };

  // Data Fetching
  const fetchData = useCallback(async () => {
    if (!authToken) return;
    try {
      const currRes = await apiFetch("/api/sensors/current");
      if (!currRes.ok) throw new Error("Failed to fetch current readings");
      const currData = await currRes.json();
      setCurrentReadings(currData as SensorReading[]);
      
      const uniqueMachines = Array.from(new Set((currData as SensorReading[]).map((d) => d.Machine)));
      setActiveMachineCount(uniqueMachines.length);

      const histRes = await apiFetch("/api/sensors/history?limit=100");
      if (!histRes.ok) throw new Error("Failed to fetch history");
      const histData = await histRes.json();
      setHistoricalData(histData as SensorReading[]);

      const analRes = await apiFetch("/api/analytics");
      if (!analRes.ok) throw new Error("Failed to fetch analytics");
      const analData = await analRes.json();
      setAnalytics(analData as DashboardAnalytics);

      const alertRes = await apiFetch("/api/alerts");
      if (!alertRes.ok) throw new Error("Failed to fetch alerts");
      const alertData = await alertRes.json();
      setAlerts(alertData as AlertLog[]);

      const configRes = await apiFetch("/api/equipment/configuration");
      if (!configRes.ok) throw new Error("Failed to load equipment profiles");
      setEquipmentConfig(await configRes.json() as EquipmentConfiguration);

      const telemetryRes = await apiFetch("/api/telemetry/status");
      if (!telemetryRes.ok) throw new Error("Failed to load telemetry status");
      setTelemetryStatus(await telemetryRes.json() as TelemetryStatus);

      setIsBackendConnected(true);
      setSecondsSinceUpdate(0);
    } catch (error) {
      console.error("Connection error:", error);
      setIsBackendConnected(false);
    } finally {
      setIsLoading(false);
    }
  }, [authToken, apiFetch]);

  const runAlarmAction = async (path: string, body?: Record<string, unknown>) => {
    setIsAlarmActionBusy(true);
    try {
      const response = await apiFetch(path, {
        method: "POST",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "The alarm action failed.");
      await fetchData();
    } catch (error) {
      window.alert(error instanceof Error ? error.message : "The action could not be completed.");
    } finally {
      setIsAlarmActionBusy(false);
    }
  };

  useEffect(() => {
    if (!authReady || !authToken) return;
    const initialFetch = setTimeout(() => void fetchData(), 0);
    const interval = setInterval(fetchData, POLLING_INTERVAL_MS);
    return () => {
      clearTimeout(initialFetch);
      clearInterval(interval);
    };
  }, [authReady, authToken, fetchData]);

  useEffect(() => {
    if (!authToken) return;
    const timer = setInterval(() => {
      setSecondsSinceUpdate((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(timer);
  }, [authToken]);

  // Run ML Prediction
  const runPrediction = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsPredicting(true);
    setPredictionResult(null);
    try {
      const response = await apiFetch("/api/predict", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(predictInputs)
      });
      if (!response.ok) {
        throw new Error(await response.text() || "Failed to predict machine health");
      }
      const result = await response.json();
      setPredictionResult(result);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      alert(`ML Prediction Failed: ${message}`);
    } finally {
      setIsPredicting(false);
    }
  };

  // Reset SCADA CSV dataset
  const handleResetData = async () => {
    const confirmReset = window.confirm("Are you sure you want to regenerate and reset the simulated SCADA telemetry dataset?");
    if (!confirmReset) return;
    
    setIsResetting(true);
    try {
      const response = await apiFetch("/api/reset", { method: "POST" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Reset failed.");
      alert(data.message || "Simulated SCADA dataset reset successfully.");
      await fetchData();
    } catch (error) {
      alert(error instanceof Error ? error.message : "Reset failed. Ensure backend server is running.");
    } finally {
      setIsResetting(false);
    }
  };

  const handleCreateBackup = async () => {
    setIsBackupBusy(true);
    try {
      const response = await apiFetch("/api/admin/backup", { method: "POST" });
      if (!response.ok) {
        const errorBody = await response.json().catch(() => null);
        throw new Error(errorBody?.detail || "Backup could not be created.");
      }
      const backupBlob = await response.blob();
      const objectUrl = URL.createObjectURL(backupBlob);
      const downloadLink = document.createElement("a");
      const filename = response.headers.get("Content-Disposition")?.match(/filename="?([^";]+)"?/i)?.[1] || "pump-monitor-backup.sqlite3";
      downloadLink.href = objectUrl;
      downloadLink.download = filename;
      document.body.appendChild(downloadLink);
      downloadLink.click();
      downloadLink.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    } catch (error) {
      alert(error instanceof Error ? error.message : "Backup could not be downloaded.");
    } finally {
      setIsBackupBusy(false);
    }
  };

  const handleRestoreBackup = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const input = event.currentTarget;
    const file = input.files?.[0];
    if (!file) return;
    if (!window.confirm(`Restore ${file.name}? The current dataset will be backed up automatically before it is replaced.`)) {
      input.value = "";
      return;
    }

    setIsRestoreBusy(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const response = await apiFetch("/api/admin/restore", { method: "POST", body: formData });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Backup could not be restored.");
      alert(`${data.message} Restored ${data.row_count.toLocaleString()} readings across ${data.machine_count} machines.`);
      await fetchData();
    } catch (error) {
      alert(error instanceof Error ? error.message : "Backup could not be restored.");
    } finally {
      setIsRestoreBusy(false);
      input.value = "";
    }
  };

  const toggleTheme = () => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  };

  const getSelectedMachineHistory = () => {
    return historicalData.filter((r) => r.Machine === selectedMachine);
  };

  const getActiveMachineReading = () => {
    return currentReadings.find((r) => r.Machine === selectedMachine) || {
      Time: "",
      Machine: selectedMachine,
      Temperature: 0,
      Pressure: 0,
      Vibration: 0,
      Voltage: 0,
      Current: 0,
      Fault: 0
    };
  };

  const getSelectedMachineStats = () => {
    const history = getSelectedMachineHistory();
    if (history.length === 0) {
      return {
        temp: { avg: 0, max: 0, min: 0 },
        press: { avg: 0, max: 0, min: 0 },
        vib: { avg: 0, max: 0, min: 0 }
      };
    }
    const temps = history.map((h) => h.Temperature);
    const press = history.map((h) => h.Pressure);
    const vibs = history.map((h) => h.Vibration);

    const avg = (arr: number[]) => arr.reduce((a, b) => a + b, 0) / arr.length;

    return {
      temp: {
        avg: avg(temps),
        max: Math.max(...temps),
        min: Math.min(...temps)
      },
      press: {
        avg: avg(press),
        max: Math.max(...press),
        min: Math.min(...press)
      },
      vib: {
        avg: avg(vibs),
        max: Math.max(...vibs),
        min: Math.min(...vibs)
      }
    };
  };

  const safeLimits = {
    Temperature: 80.0,
    Vibration: 5.0,
    Pressure: 50.0,
    Voltage: 240.0,
    Current: 20.0
  };

  const activeMachineData = getActiveMachineReading();
  const machineStats = getSelectedMachineStats();
  const selectedMachineConfig = equipmentConfig?.machines.find((machine) => machine.id === selectedMachine);
  const selectedProfile = selectedMachineConfig ? equipmentConfig?.profiles[selectedMachineConfig.profile] : undefined;
  const selectedMachineLabel = selectedMachineConfig?.name || formatMachineName(selectedMachine);
  const machineLabel = (machineId: string) => equipmentConfig?.machines.find((machine) => machine.id === machineId)?.name || formatMachineName(machineId);
  const activeMachineCountLabel = equipmentConfig?.machines.length ?? currentReadings.length;
  const configuredProfileLabels = equipmentConfig ? [...new Set(equipmentConfig.machines.map((machine) => equipmentConfig.profiles[machine.profile]?.label).filter(Boolean))].join(" and ") : "configured";
  const profileLimit = (metric: string, severity: string, fallback: number) =>
    selectedProfile?.rules.find((rule) => rule.metric === metric && rule.severity === severity && rule.threshold !== undefined)?.threshold ?? fallback;
  const profileRange = (metric: string) => selectedProfile?.rules.find((rule) => rule.metric === metric && rule.operator === "outside");

  if (!authReady) {
    return <main className="min-h-screen bg-background" aria-label="Loading sign-in" />;
  }

  if (!authToken) {
    return (
      <main className="min-h-screen bg-background text-foreground flex items-center justify-center p-5">
        <section className="w-full max-w-md bg-card border-2 border-border rounded-xl p-7 md:p-9 shadow-[6px_6px_0_rgba(29,33,25,0.1)]">
          <div className="flex items-center gap-3 mb-8">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-primary text-primary-foreground">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <p className="text-[11px] font-bold text-muted-foreground uppercase tracking-[0.16em]">Machine Monitoring</p>
              <h1 className="text-xl font-semibold">Sign in to continue</h1>
            </div>
          </div>
          <form className="space-y-5" onSubmit={handleLogin}>
            <label className="block space-y-2 text-sm font-semibold">
              Username
              <input
                autoComplete="username"
                required
                value={loginUsername}
                onChange={(event) => setLoginUsername(event.target.value)}
                className="w-full rounded-lg border-2 border-border bg-background px-3.5 py-3 outline-none focus:border-primary"
              />
            </label>
            <label className="block space-y-2 text-sm font-semibold">
              Password
              <input
                autoComplete="current-password"
                required
                type="password"
                value={loginPassword}
                onChange={(event) => setLoginPassword(event.target.value)}
                className="w-full rounded-lg border-2 border-border bg-background px-3.5 py-3 outline-none focus:border-primary"
              />
            </label>
            {loginError && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/5 p-3 text-sm text-red-700">{loginError}</p>}
            <button
              disabled={isSigningIn}
              className="w-full rounded-lg border-2 border-primary bg-primary px-4 py-3 font-semibold text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-60"
            >
              {isSigningIn ? "Signing in…" : "Sign in"}
            </button>
          </form>
          <p className="mt-6 text-xs leading-relaxed text-muted-foreground">
            Sign-in accounts are configured by the application administrator.
          </p>
        </section>
      </main>
    );
  }

  return (
    <div className={theme === "dark" ? "dark" : ""}>
        <div className="dashboard-shell min-h-screen bg-background text-foreground flex flex-col font-sans transition-colors duration-300">
        
        {/* Dashboard header */}
        <header className="w-full bg-card border-b-2 border-border px-5 py-4 md:px-8 flex flex-col md:flex-row md:items-center justify-between gap-4 shadow-[0_3px_0_rgba(27,37,24,0.04)]">
          <div className="flex items-center gap-4">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-sm shadow-primary/20">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2 text-[11px] font-bold text-muted-foreground uppercase tracking-[0.16em] leading-none">
                <span>Machine Monitoring</span>
                <span>/</span>
                <span className="text-primary">{selectedMachineLabel}</span>
              </div>
              <h1 className="text-xl md:text-2xl font-semibold tracking-tight text-foreground mt-1.5">
                Fleet Operations
              </h1>
            </div>
          </div>

          <div className="flex items-center flex-wrap gap-3 text-sm font-medium text-muted-foreground">
            <div className="flex items-center gap-2 bg-secondary px-3 py-2 rounded-lg border border-border">
              <Clock className="h-4 w-4 text-muted-foreground" />
              <span>Updated <strong className="text-foreground font-mono">{secondsSinceUpdate}s ago</strong></span>
            </div>

            {isBackendConnected ? (
              <Badge className="bg-primary/10 text-primary border border-primary/30 font-bold px-3 py-1.5 rounded-md text-xs shadow-none flex items-center gap-2">
                <span className="h-2 w-2 rounded-full bg-primary animate-pulse" />
                API CONNECTED
              </Badge>
            ) : (
              <Badge className="bg-red-500/10 text-red-700 dark:text-red-400 border border-red-500/30 font-bold px-3 py-1.5 rounded-md text-xs shadow-none flex items-center gap-2">
                <WifiOff className="h-2.5 w-2.5" />
                SERVER OFFLINE
              </Badge>
            )}

            {/* Actions */}
            <div className="flex items-center gap-2">
              <input
                ref={restoreInputRef}
                type="file"
                accept=".sqlite3,.db,application/vnd.sqlite3"
                className="hidden"
                onChange={handleRestoreBackup}
                aria-label="Choose an equipment monitor backup to restore"
              />
              {authRole === "admin" && telemetryStatus?.mode === "simulation" && (
                <button
                  type="button"
                  onClick={() => void runAlarmAction(telemetryStatus.simulation_paused ? "/api/telemetry/simulation/resume" : "/api/telemetry/simulation/pause")}
                  disabled={isAlarmActionBusy}
                  className="flex items-center gap-2 rounded-lg border-2 border-border bg-card px-3 py-2 text-sm font-semibold text-foreground hover:bg-secondary disabled:opacity-50"
                >
                  {telemetryStatus.simulation_paused ? "Resume feed" : "Pause feed"}
                </button>
              )}
              {authRole === "admin" && telemetryStatus?.mode === "simulation" && (
                <button
                  type="button"
                  onClick={() => void runAlarmAction("/api/demo/alarms")}
                  disabled={isAlarmActionBusy}
                  className="flex items-center gap-2 rounded-lg border-2 border-primary/40 bg-accent/40 px-3 py-2 text-sm font-semibold text-primary hover:bg-accent disabled:opacity-50"
                >
                  Simulate alarm
                </button>
              )}
              <details className="relative" hidden={authRole !== "admin"}>
                <summary className="list-none flex items-center gap-2 px-3 py-2 rounded-lg border-2 border-border bg-card hover:bg-secondary text-foreground transition-all text-sm font-semibold cursor-pointer">
                  Data recovery
                  <ChevronRight className="h-3.5 w-3.5 transition-transform open:rotate-90" />
                </summary>
                <div className="absolute right-0 top-full z-30 mt-2 flex min-w-52 flex-col gap-1 rounded-xl border-2 border-border bg-card p-2 shadow-xl">
                  <button
                    onClick={handleCreateBackup}
                    disabled={isBackupBusy || isRestoreBusy || !isBackendConnected}
                    className="flex items-center gap-2 rounded-lg px-3 py-2 text-left text-sm font-semibold text-foreground hover:bg-secondary disabled:opacity-50 cursor-pointer"
                  >
                    <Download className="h-3.5 w-3.5" />
                    {isBackupBusy ? "Saving backup…" : "Download backup"}
                  </button>
                  <button
                    onClick={() => restoreInputRef.current?.click()}
                    disabled={isBackupBusy || isRestoreBusy || !isBackendConnected}
                    className="flex items-center gap-2 rounded-lg px-3 py-2 text-left text-sm font-semibold text-foreground hover:bg-secondary disabled:opacity-50 cursor-pointer"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    {isRestoreBusy ? "Restoring backup…" : "Restore backup"}
                  </button>
                </div>
              </details>
              <button
                onClick={handleResetData}
                disabled={isResetting || isBackupBusy || isRestoreBusy || !isBackendConnected || authRole !== "admin"}
                hidden={authRole !== "admin"}
                className="flex items-center gap-2 px-3.5 py-2 rounded-lg border-2 border-border bg-card hover:bg-secondary disabled:opacity-50 text-foreground transition-all text-sm font-semibold cursor-pointer"
              >
                <RotateCcw className={`h-3 w-3 ${isResetting ? "animate-spin" : ""}`} />
                Reset Data
              </button>

              <button
                onClick={toggleTheme}
                className="p-2 rounded-lg border-2 border-border bg-card text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors cursor-pointer"
                title={theme === "dark" ? "Light Theme" : "Dark Theme"}
              >
                {theme === "dark" ? <Sun className="h-4.5 w-4.5" /> : <Moon className="h-4.5 w-4.5" />}
              </button>
              <button
                onClick={handleLogout}
                className="px-3.5 py-2 rounded-lg border-2 border-border bg-card text-foreground hover:bg-secondary transition-colors text-sm font-semibold"
              >
                Sign out · {authUsername}
              </button>
            </div>
          </div>
        </header>

        {/* Navigation Tabs & Node Selector Bar */}
        <div className="w-full bg-card/95 border-b-2 border-border px-5 md:px-8 flex justify-between items-center gap-4 flex-wrap">
          <div className="flex gap-3 md:gap-7">
            {[
              { id: "dashboard", label: "Dashboard & Alarms", icon: LayoutDashboard },
              { id: "trends", label: "History & Analytics", icon: TrendingUp },
              { id: "predictor", label: "ML Diagnosis", icon: BrainCircuit }
            ].map((tab) => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  className={`flex items-center gap-2 py-4 text-sm font-semibold relative transition-all cursor-pointer ${
                    isActive ? "text-primary" : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {tab.label}
                  {isActive && (
                    <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-primary rounded-full" />
                  )}
                </button>
              );
            })}
          </div>

          {/* Fleet selector */}
          <div className="flex items-center gap-3 py-2">
            <span className="text-xs font-bold text-muted-foreground uppercase tracking-[0.12em]">Machine</span>
            <Select value={selectedMachine} onValueChange={(value) => value && setSelectedMachine(value)}>
              <SelectTrigger aria-label="Select machine" className="h-11 min-w-40 border-2 border-border bg-background px-3.5 text-sm font-semibold shadow-[0_2px_0_rgba(27,37,24,0.05)] focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-primary/25">
                <SelectValue>{selectedMachineLabel}</SelectValue>
              </SelectTrigger>
              <SelectContent align="end" className="border-2 border-border shadow-xl">
                {(equipmentConfig?.machines || currentReadings.map((reading) => ({ id: reading.Machine, name: formatMachineName(reading.Machine), profile: "unknown" }))).map((machine) => (
                  <SelectItem key={machine.id} value={machine.id} className="min-h-10 text-sm font-medium">
                    {machine.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        {/* Main Content Area */}
        <main className="flex-1 p-5 md:p-8 max-w-[1600px] w-full mx-auto flex flex-col gap-6">
          
          {/* Connection Offline Alert */}
          {!isBackendConnected && (
            <Alert className="border-2 border-red-300 bg-red-50 text-red-800 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300 rounded-xl shadow-none">
              <WifiOff className="h-4 w-4 text-red-500" />
              <AlertTitle className="font-bold">FastAPI Connection Offline</AlertTitle>
              <AlertDescription className="text-sm mt-1 leading-relaxed">
                SCADA Dashboard cannot sync live telemetry at <code className="bg-red-100 dark:bg-red-950 px-1 py-0.5 rounded font-mono font-bold text-red-900 dark:text-red-400">{BACKEND_URL}</code>. 
                Please start the python server to resume automatic updates.
              </AlertDescription>
            </Alert>
          )}

          {isBackendConnected && telemetryStatus?.status === "stale" && (
            <Alert className="rounded-xl border-2 border-amber-400 bg-amber-50 text-amber-950 shadow-none dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
              <WifiOff className="h-4 w-4 text-amber-600" />
              <AlertTitle className="font-bold">Telemetry has stopped arriving</AlertTitle>
              <AlertDescription className="mt-1 text-sm leading-relaxed">
                Showing the last received readings from {telemetryStatus.seconds_since_reading ?? "—"} seconds ago. The dashboard has not received a new sample within the {telemetryStatus.stale_after_seconds}-second limit.
              </AlertDescription>
            </Alert>
          )}

          {isLoading && isBackendConnected ? (
            <div className="flex-1 flex flex-col items-center justify-center gap-3 py-32">
              <RefreshCw className="h-8 w-8 text-primary animate-spin" />
              <span className="text-muted-foreground text-sm font-semibold tracking-wide">
                Loading machine telemetry...
              </span>
            </div>
          ) : (
            <div className="space-y-6">

              {/* 1. DASHBOARD & ALARMS VIEW */}
              {activeTab === "dashboard" && (
                <div className="space-y-5">

                  <section className="overview-banner relative isolate grid grid-cols-1 gap-5 overflow-hidden border-2 border-foreground/70 bg-primary p-5 text-primary-foreground shadow-[4px_4px_0_rgba(29,33,25,0.1)] md:grid-cols-[minmax(0,1fr)_auto] md:items-center md:px-7 md:py-5">
                    <div className="pointer-events-none absolute -right-2 -top-16 -z-10 editorial-display text-[13rem] leading-none text-white/[0.055]" aria-hidden="true">01</div>
                    <div>
                      <div className="mb-2 flex flex-wrap items-center gap-2">
                        <p className="editorial-kicker text-[10px] font-semibold uppercase text-primary-foreground/70">Fleet view <span className="mx-1.5">·</span> Equipment monitoring</p>
                        <span className="rounded-full border border-primary-foreground/25 bg-primary-foreground/10 px-2 py-0.5 text-[9px] font-semibold uppercase tracking-[0.1em] text-primary-foreground/80">Simulated data</span>
                      </div>
                      <h2 className="editorial-display text-2xl leading-tight md:text-3xl">Fleet overview</h2>
                      <p className="mt-1 text-sm text-primary-foreground/75">{activeMachineCountLabel} configured machines · select any machine to inspect its profile readings.</p>
                    </div>
                    <div className="flex items-center gap-5 border-t border-primary-foreground/25 pt-4 md:border-l md:border-t-0 md:pl-6 md:pt-0">
                      <div>
                        <span className="editorial-kicker text-[9px] font-semibold uppercase text-primary-foreground/65">Reporting</span>
                        <p className="mt-1 font-mono text-xl font-semibold">{String(activeMachineCount).padStart(2, "0")}<span className="text-primary-foreground/55"> / {String(activeMachineCountLabel).padStart(2, "0")}</span></p>
                      </div>
                      <span className="h-9 w-px bg-primary-foreground/25" />
                      <div>
                        <span className="editorial-kicker text-[9px] font-semibold uppercase text-primary-foreground/65">Connection</span>
                        <p className="mt-1 flex items-center gap-2 text-sm font-semibold">
                          <span className={`h-2 w-2 rounded-full ${isBackendConnected ? "bg-[#d3ec8e]" : "bg-red-300"}`} />
                          {isBackendConnected ? "Online" : "Offline"}
                        </p>
                      </div>
                    </div>
                  </section>
                  
                  {/* Telemetry Section Title */}
                  <div className="flex flex-wrap items-end justify-between gap-3 px-1">
                    <div>
                      <p className="editorial-kicker text-[10px] font-semibold uppercase text-muted-foreground">{selectedProfile?.label || "Selected machine"} profile</p>
                      <h2 className="editorial-display mt-1 text-2xl md:text-3xl">{selectedMachineLabel}<span className="ml-2 text-base font-medium tracking-normal text-muted-foreground">{selectedProfile?.description || "Live readings"}</span></h2>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded-lg border border-border bg-card px-3 py-2 text-xs font-medium text-muted-foreground">
                        Updated <strong className="ml-1 font-mono font-semibold text-foreground">{activeMachineData.Time || "Waiting for data"}</strong>
                      </span>
                      <button
                        type="button"
                        onClick={() => setActiveTab("predictor")}
                        className="inline-flex items-center gap-2 rounded-lg border border-primary/35 bg-accent/45 px-3 py-2 text-xs font-semibold text-primary transition-colors hover:bg-accent"
                      >
                        <BrainCircuit className="h-3.5 w-3.5" />
                        Open diagnosis
                      </button>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <TelemetryCard
                      label="Temperature"
                      value={activeMachineData.Temperature}
                      min={30}
                      max={120}
                      unit="°C"
                      warnThreshold={profileLimit("Temperature", "WARNING", 70)}
                      critThreshold={profileLimit("Temperature", "CRITICAL", 80)}
                    />
                    {selectedProfile?.metrics.includes("Pressure") && <TelemetryCard
                      label="Pressure"
                      value={activeMachineData.Pressure}
                      min={10}
                      max={80}
                      unit="PSI"
                      warnThreshold={profileLimit("Pressure", "WARNING", 48)}
                      critThreshold={profileLimit("Pressure", "CRITICAL", 55)}
                    />}
                    <TelemetryCard
                      label="Vibration"
                      value={activeMachineData.Vibration}
                      min={0.5}
                      max={10.0}
                      unit="mm/s"
                      warnThreshold={profileLimit("Vibration", "WARNING", 5)}
                      critThreshold={profileLimit("Vibration", "CRITICAL", 8)}
                    />
                  </div>

                  <details className="electrical-readings rounded-lg border border-border bg-card/75">
                    <summary className="cursor-pointer list-none px-4 py-3 text-sm font-semibold text-foreground marker:hidden">
                      <span className="flex items-center justify-between gap-3">
                        <span>Electrical readings <span className="ml-1 text-xs font-normal text-muted-foreground">Voltage and current</span></span>
                        <ChevronRight className="h-4 w-4 text-muted-foreground transition-transform" />
                      </span>
                    </summary>
                    <div className="grid grid-cols-1 gap-3 border-t border-border p-3 sm:grid-cols-2">
                      <TelemetryCard label="Voltage" value={activeMachineData.Voltage} min={170} max={260} unit="V" warnThreshold={(v) => { const range = profileRange("Voltage"); return range ? v < (range.low ?? 0) || v > (range.high ?? Number.MAX_VALUE) : v < 195 || v > 245; }} />
                      <TelemetryCard label="Current" value={activeMachineData.Current} min={2} max={30} unit="A" warnThreshold={profileLimit("Current", "WARNING", 17)} critThreshold={profileLimit("Current", "CRITICAL", 20)} />
                    </div>
                  </details>

                  {/* Combined Section: Active Alarms and Nodes List */}
                  <div className="grid grid-cols-1 gap-5 pt-2">
                    
                    <div className="order-2 rounded-2xl border-2 border-border bg-card p-4 shadow-[3px_3px_0_rgba(29,33,25,0.05)] md:p-5">
                      <div className="flex items-center justify-between border-b-2 border-border pb-4">
                        <div>
                          <h3 className="editorial-display text-2xl text-foreground flex items-center gap-2">
                            <AlertTriangle className="h-4.5 w-4.5 text-amber-600" />
                            Recent alarms
                          </h3>
                          <p className="mt-1 text-xs text-muted-foreground">Active alarms and cleared event history</p>
                        </div>
                        <Badge className="rounded-full border border-border bg-secondary px-3 py-1 text-xs font-semibold text-foreground shadow-none">
                          {alerts.length} in log
                        </Badge>
                      </div>

                      <div className="mt-4 space-y-2.5">
                        {alerts.length > 0 ? (
                          alerts.slice(0, 8).map((alert) => {
                            const isCritical = alert.severity === "CRITICAL";
                            const status = alert.status || "ACTIVE";
                            return (
                              <div key={alert.id} className={`grid grid-cols-[auto_1fr_auto] items-center gap-3 rounded-xl border px-3 py-2.5 ${status === "CLEARED" ? "border-border bg-secondary/40" : isCritical ? "border-red-300/80 bg-red-50/75 dark:border-red-900 dark:bg-red-950/20" : "border-amber-300/80 bg-amber-50/75 dark:border-amber-900 dark:bg-amber-950/20"}`}>
                                <span className={`h-2.5 w-2.5 rounded-full ${isCritical ? "bg-red-500" : "bg-amber-500"}`} />
                                <div className="min-w-0">
                                  <p className="truncate text-sm font-semibold text-foreground">{machineLabel(alert.machine)} <span className="text-muted-foreground">·</span> {alert.parameter}</p>
                                  <p className="mt-0.5 text-xs text-muted-foreground">{alert.value.toFixed(1)} <span className="mx-1">/</span> limit {alert.threshold.toFixed(1)} · {status}{alert.acknowledged_by ? ` by ${alert.acknowledged_by}` : ""}</p>
                                </div>
                                <div className="flex items-center gap-2">
                                  <span className="hidden font-mono text-[11px] text-muted-foreground sm:block">{new Date(alert.raised_at || alert.time).toLocaleTimeString()}</span>
                                  {status === "ACTIVE" && (
                                    <button type="button" disabled={isAlarmActionBusy} onClick={() => void runAlarmAction(`/api/alerts/${alert.id}/acknowledge`)} className="rounded-md border border-border bg-card px-2 py-1 text-xs font-semibold text-foreground hover:bg-secondary disabled:opacity-50">Acknowledge</button>
                                  )}
                                  {alert.simulated && status !== "CLEARED" && authRole === "admin" && (
                                    <button type="button" disabled={isAlarmActionBusy} onClick={() => void runAlarmAction(`/api/demo/alarms/${alert.id}/clear`)} className="rounded-md border border-primary/40 bg-card px-2 py-1 text-xs font-semibold text-primary hover:bg-accent disabled:opacity-50">Clear test</button>
                                  )}
                                </div>
                              </div>
                            );
                          })
                        ) : (
                          <div className="flex items-center gap-3 rounded-xl border border-primary/20 bg-accent/30 px-4 py-3 text-sm font-medium text-primary">
                            <CheckCircle2 className="h-5 w-5 shrink-0" />
                            All configured machines are within their profile rules.
                          </div>
                        )}
                      </div>
                    </div>

                    <div className="order-1 rounded-2xl border-2 border-border bg-card p-4 shadow-[3px_3px_0_rgba(29,33,25,0.05)] md:p-5">
                      <div className="flex items-center justify-between border-b-2 border-border pb-4">
                        <div>
                          <h3 className="editorial-display text-2xl text-foreground flex items-center gap-2">
                            <Cpu className="h-4.5 w-4.5 text-primary" />
                            Machine status
                          </h3>
                        <p className="mt-1 text-xs text-muted-foreground">{equipmentConfig?.machines.length || currentReadings.length} machines · {configuredProfileLabels} profiles</p>
                        </div>
                        <span className="rounded-full border border-border bg-background px-3 py-1 font-mono text-xs font-semibold text-muted-foreground">{currentReadings.length} machines</span>
                      </div>

                      <div className="pump-wall-grid">
                        {currentReadings.map((mach) => {
                          const isAlerting = alerts.some((alarm) => alarm.machine === mach.Machine && alarm.status !== "CLEARED") || mach.Fault === 1;
                          const machineConfig = equipmentConfig?.machines.find((machine) => machine.id === mach.Machine);
                          const machineProfile = machineConfig ? equipmentConfig?.profiles[machineConfig.profile] : undefined;
                          return (
                            <button
                              type="button"
                              key={mach.Machine}
                              aria-pressed={selectedMachine === mach.Machine}
                              aria-label={`${machineLabel(mach.Machine)}, ${isAlerting ? "attention needed" : "steady"}, temperature ${mach.Temperature.toFixed(1)} degrees Celsius, vibration ${mach.Vibration.toFixed(1)} millimeters per second`}
                              onClick={() => setSelectedMachine(mach.Machine)}
                              className={`pump-console ${selectedMachine === mach.Machine ? "pump-console-selected" : ""}`}
                            >
                              <div className="pump-console-top">
                                <div className="pump-console-screen">
                                  <div className="pump-console-readout">
                                    <span className="pump-console-temperature">{mach.Temperature.toFixed(0)}</span>
                                    <span className="pump-console-unit">°C<br />TEMP</span>
                                  </div>
                                  <span className="pump-console-signal">Vibration {mach.Vibration.toFixed(1)} mm/s</span>
                                </div>
                              </div>
                              <div className="pump-console-label">
                                <span className="pump-console-name text-foreground">{machineLabel(mach.Machine)} <span className="text-xs font-normal text-muted-foreground">{machineProfile?.label}</span></span>
                                <span className={`pump-console-status ${isAlerting ? "pump-console-status-alert" : ""}`}>
                                  <span className="h-2 w-2 rounded-full" />
                                  {isAlerting ? "Attention" : "Steady"}
                                </span>
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </div>

                  </div>
                </div>
              )}

              {/* 2. SENSOR TRENDS & ANALYTICS VIEW */}
              {activeTab === "trends" && (
                <div className="space-y-6">
                  
                  {/* SaaS Metric Stat Cards */}
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                    
                    {/* Temp Stats Card */}
                    <div className="bg-card border-2 border-border rounded-md p-6 space-y-3 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                      <span className="text-xs text-muted-foreground font-bold uppercase tracking-[0.12em] block">
                        Temperature average · {selectedMachineLabel}
                      </span>
                      <div className="flex items-baseline justify-between">
                        <span className="text-3xl font-semibold text-foreground font-mono">
                          {machineStats.temp.avg.toFixed(1)}°C
                        </span>
                        <div className="flex gap-3 text-xs font-mono font-semibold uppercase tracking-wide">
                          <span className="text-red-500">Max {machineStats.temp.max.toFixed(0)}°</span>
                          <span className="text-primary">Min {machineStats.temp.min.toFixed(0)}°</span>
                        </div>
                      </div>
                      <p className="text-xs text-muted-foreground font-medium">
                        Based on the readings in the current history window
                      </p>
                    </div>

                    {/* Pressure Stats Card */}
                    {selectedProfile?.metrics.includes("Pressure") && <div className="bg-card border-2 border-border rounded-md p-6 space-y-3 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                      <span className="text-xs text-muted-foreground font-bold uppercase tracking-[0.12em] block">
                        Pressure average · {selectedMachineLabel}
                      </span>
                      <div className="flex items-baseline justify-between">
                        <span className="text-3xl font-semibold text-foreground font-mono">
                          {machineStats.press.avg.toFixed(1)} PSI
                        </span>
                        <div className="flex gap-3 text-xs font-mono font-semibold uppercase tracking-wide">
                          <span className="text-red-500">Max {machineStats.press.max.toFixed(0)}</span>
                          <span className="text-primary">Min {machineStats.press.min.toFixed(0)}</span>
                        </div>
                      </div>
                      <p className="text-xs text-muted-foreground font-medium">
                        Limits are defined by the selected machine profile.
                      </p>
                    </div>}

                    {/* Vibration Stats Card */}
                    <div className="bg-card border-2 border-border rounded-md p-6 space-y-3 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                      <span className="text-xs text-muted-foreground font-bold uppercase tracking-[0.12em] block">
                        Vibration average · {selectedMachineLabel}
                      </span>
                      <div className="flex items-baseline justify-between">
                        <span className="text-3xl font-semibold text-foreground font-mono">
                          {machineStats.vib.avg.toFixed(2)} mm/s
                        </span>
                        <div className="flex gap-3 text-xs font-mono font-semibold uppercase tracking-wide">
                          <span className="text-red-500">Max {machineStats.vib.max.toFixed(1)}</span>
                          <span className="text-primary">Min {machineStats.vib.min.toFixed(1)}</span>
                        </div>
                      </div>
                      <p className="text-xs text-muted-foreground font-medium">
                        Warning limit: {profileLimit("Vibration", "WARNING", 5)} mm/s for this profile.
                      </p>
                    </div>
                    
                  </div>

                  {/* Main Time-series Plots */}
                  <div className="bg-card border-2 border-border rounded-md p-6 md:p-8 space-y-6 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                    <div className="border-b-2 border-border pb-4">
                          <h3 className="editorial-display text-2xl text-foreground flex items-center gap-2">
                        <TrendingUp className="h-4.5 w-4.5 text-primary" />
                        Time-Series Telemetry Analysis
                      </h3>
                      <p className="text-sm text-muted-foreground mt-1">
                        Continuous sensor metrics mapped across current run history
                      </p>
                    </div>

                    <div className="space-y-8">
                      {/* Grid for Temp & Pressure charts */}
                      <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
                        
                        {/* Temperature chart */}
                        <div className="space-y-2">
                          <h4 className="text-xs font-bold text-muted-foreground px-1 uppercase tracking-[0.12em]">
                            Temperature Curve (°C)
                          </h4>
                          <div className="h-60 bg-transparent p-2">
                            <ResponsiveContainer width="100%" height="100%">
                              <AreaChart data={getSelectedMachineHistory()}>
                                <defs>
                                  <linearGradient id="colorTempGrad" x1="0" y1="0" x2="0" y2="1">
                                    <stop offset="5%" stopColor="var(--chart-1)" stopOpacity={0.15}/>
                                    <stop offset="95%" stopColor="var(--chart-1)" stopOpacity={0}/>
                                  </linearGradient>
                                </defs>
                                <CartesianGrid strokeDasharray="3 3" stroke={theme === "dark" ? "#222d20" : "#e4ebe1"} vertical={false} />
                                 <XAxis dataKey="Time" stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} tickFormatter={(t) => t.split(" ")[1] || t} />
                                 <YAxis domain={["dataMin - 10", "dataMax + 10"]} stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} />
                                <Tooltip contentStyle={{ backgroundColor: "var(--card)", borderColor: "var(--border)", borderRadius: "8px", fontSize: "11px", color: "var(--foreground)" }} />
                                 <Area type="monotone" dataKey="Temperature" name="Temp (°C)" stroke="var(--chart-1)" strokeWidth={2.5} fillOpacity={1} fill="url(#colorTempGrad)" />
                              </AreaChart>
                            </ResponsiveContainer>
                          </div>
                        </div>

                        {/* Pump-profile pressure chart */}
                        {selectedProfile?.metrics.includes("Pressure") && <div className="space-y-2">
                          <h4 className="text-xs font-bold text-muted-foreground px-1 uppercase tracking-[0.12em]">
                            Pressure Variance (PSI)
                          </h4>
                          <div className="h-60 bg-transparent p-2">
                            <ResponsiveContainer width="100%" height="100%">
                              <AreaChart data={getSelectedMachineHistory()}>
                                <defs>
                                  <linearGradient id="colorPressGrad" x1="0" y1="0" x2="0" y2="1">
                                    <stop offset="5%" stopColor="var(--chart-2)" stopOpacity={0.15}/>
                                    <stop offset="95%" stopColor="var(--chart-2)" stopOpacity={0}/>
                                  </linearGradient>
                                </defs>
                                <CartesianGrid strokeDasharray="3 3" stroke={theme === "dark" ? "#222d20" : "#e4ebe1"} vertical={false} />
                                 <XAxis dataKey="Time" stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} tickFormatter={(t) => t.split(" ")[1] || t} />
                                 <YAxis domain={["dataMin - 5", "dataMax + 5"]} stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} />
                                <Tooltip contentStyle={{ backgroundColor: "var(--card)", borderColor: "var(--border)", borderRadius: "8px", fontSize: "11px", color: "var(--foreground)" }} />
                                 <Area type="monotone" dataKey="Pressure" name="Pressure (PSI)" stroke="var(--chart-2)" strokeWidth={2.5} fillOpacity={1} fill="url(#colorPressGrad)" />
                              </AreaChart>
                            </ResponsiveContainer>
                          </div>
                        </div>}

                      </div>

                      {/* Vibration plot */}
                      <div className="space-y-2">
                        <h4 className="text-xs font-bold text-muted-foreground px-1 uppercase tracking-[0.12em]">
                          Structural Vibration (mm/s)
                        </h4>
                        <div className="h-60 bg-transparent p-2">
                          <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={getSelectedMachineHistory()}>
                              <CartesianGrid strokeDasharray="3 3" stroke={theme === "dark" ? "#222d20" : "#e4ebe1"} vertical={false} />
                               <XAxis dataKey="Time" stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} tickFormatter={(t) => t.split(" ")[1] || t} />
                               <YAxis domain={[0, "dataMax + 2"]} stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} />
                              <Tooltip contentStyle={{ backgroundColor: "var(--card)", borderColor: "var(--border)", borderRadius: "8px", fontSize: "11px", color: "var(--foreground)" }} />
                              <Legend wrapperStyle={{ fontSize: "10px" }} />
                               <Line type="monotone" dataKey="Vibration" name="Vibration (mm/s)" stroke="var(--chart-3)" strokeWidth={2.5} dot={false} activeDot={{ r: 4 }} />
                            </LineChart>
                          </ResponsiveContainer>
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Descriptive Table & Bar Chart */}
                  {analytics && (
                    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                      
                      {/* Aggregated Machine metrics */}
                      <div className="lg:col-span-2 bg-card border-2 border-border rounded-md p-6 md:p-7 space-y-5 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                        <div>
                          <h3 className="editorial-display text-2xl text-foreground">
                            Fleet metrics
                          </h3>
                          <p className="text-sm text-muted-foreground mt-1">
                            Summary across configured machines
                          </p>
                        </div>
                        <div className="overflow-x-auto">
                          <Table className="text-sm">
                            <TableHeader className="bg-secondary/40">
                                  <TableRow className="border-b-2 border-border">
                                <TableHead className="font-bold text-muted-foreground h-9 px-4">Node</TableHead>
                                <TableHead className="font-bold text-muted-foreground h-9 px-4">Avg Temp</TableHead>
                                <TableHead className="font-bold text-muted-foreground h-9 px-4">Max Temp</TableHead>
                                <TableHead className="font-bold text-muted-foreground h-9 px-4">Avg Vibration</TableHead>
                                <TableHead className="font-bold text-muted-foreground h-9 px-4">Max Vibration</TableHead>
                                <TableHead className="font-bold text-muted-foreground h-9 px-4 font-mono">Avg Load</TableHead>
                              </TableRow>
                            </TableHeader>
                            <TableBody>
                              {Object.keys(analytics.machine_averages).map((mach) => {
                                const stats = analytics.machine_averages[mach];
                                return (
                                  <TableRow key={mach} className="border-b border-border hover:bg-secondary/40 transition-colors">
                                    <TableCell className="font-bold text-foreground py-3 px-4">{machineLabel(mach)}</TableCell>
                                    <TableCell className="font-mono text-muted-foreground py-2.5 px-4">{stats.avg_temp.toFixed(1)}°C</TableCell>
                                    <TableCell className="font-mono text-muted-foreground py-2.5 px-4">{stats.max_temp.toFixed(1)}°C</TableCell>
                                    <TableCell className="font-mono text-muted-foreground py-2.5 px-4">{stats.avg_vibration.toFixed(2)}</TableCell>
                                    <TableCell className="font-mono text-muted-foreground py-2.5 px-4">{stats.max_vibration.toFixed(2)}</TableCell>
                                    <TableCell className="font-mono text-primary font-bold py-2.5 px-4">{stats.avg_power_kw.toFixed(2)} kW</TableCell>
                                  </TableRow>
                                );
                              })}
                            </TableBody>
                          </Table>
                        </div>
                      </div>

                      {/* Power consumption chart */}
                      <div className="bg-card border-2 border-border rounded-md p-6 md:p-7 space-y-5 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                        <div>
                          <h3 className="editorial-display text-2xl text-foreground">
                            Power Consumption (kW)
                          </h3>
                          <p className="text-sm text-muted-foreground mt-1">
                            Electrical workload consumption averages
                          </p>
                        </div>
                        <div className="h-60 pt-2">
                          <ResponsiveContainer width="100%" height="100%">
                            <BarChart data={Object.keys(analytics.machine_averages).map((mach) => ({
                              name: machineLabel(mach),
                              power: analytics.machine_averages[mach].avg_power_kw
                            }))}>
                              <CartesianGrid strokeDasharray="3 3" stroke={theme === "dark" ? "#222d20" : "#e4ebe1"} vertical={false} />
                              <XAxis dataKey="name" stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} />
                              <YAxis stroke="var(--muted-foreground)" opacity={0.8} fontSize={11} tickLine={false} />
                              <Tooltip contentStyle={{ backgroundColor: "var(--card)", borderColor: "var(--border)", borderRadius: "8px", fontSize: "11px", color: "var(--foreground)" }} />
                              <Bar dataKey="power" name="Avg Power (kW)" fill="var(--chart-4)" radius={[2, 2, 0, 0]} />
                            </BarChart>
                          </ResponsiveContainer>
                        </div>
                      </div>
                      
                    </div>
                  )}

                </div>
              )}

              {/* 3. ML PREDICTOR VIEW (Elegant Sandbox with Sliders & Bold Results) */}
              {activeTab === "predictor" && (
                <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
                  
                  {/* Telemetry Input Sliders */}
                  <div className="lg:col-span-1 bg-card border-2 border-border rounded-md p-6 md:p-7 space-y-5 shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                    <div className="border-b-2 border-border pb-4">
                      <h3 className="editorial-display text-2xl text-foreground flex items-center gap-2">
                        <Sliders className="h-4.5 w-4.5 text-primary" />
                        Prediction inputs
                      </h3>
                      <p className="text-sm text-muted-foreground mt-1">
                        Adjust readings for an illustrative equipment-condition estimate
                      </p>
                    </div>

                    <form onSubmit={runPrediction} className="space-y-4">
                      
                      {/* Temperature Slider */}
                      <div className="space-y-2 p-4 rounded-xl bg-secondary/70 border-2 border-border">
                        <div className="flex justify-between items-center text-xs font-bold text-muted-foreground">
                          <span className="uppercase tracking-widest">Temperature</span>
                          <span className="font-mono font-bold text-foreground">
                            {predictInputs.Temperature.toFixed(1)} °C
                          </span>
                        </div>
                        <input
                          type="range"
                          min={30}
                          max={120}
                          step={0.5}
                          value={predictInputs.Temperature}
                          onChange={(e) => setPredictInputs({ ...predictInputs, Temperature: parseFloat(e.target.value) || 0 })}
                          className="w-full accent-primary h-1 bg-muted rounded-lg appearance-none cursor-pointer"
                        />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-semibold">
                          <span>30°C</span>
                          <span className={predictInputs.Temperature >= safeLimits.Temperature ? "text-red-500 font-bold" : "text-muted-foreground"}>Limit: {safeLimits.Temperature}°C</span>
                          <span>120°C</span>
                        </div>
                      </div>

                      {/* Vibration Slider */}
                      <div className="space-y-2 p-4 rounded-xl bg-secondary/70 border-2 border-border">
                        <div className="flex justify-between items-center text-xs font-bold text-muted-foreground">
                          <span className="uppercase tracking-widest">Vibration</span>
                          <span className="font-mono font-bold text-foreground">
                            {predictInputs.Vibration.toFixed(1)} mm/s
                          </span>
                        </div>
                        <input
                          type="range"
                          min={0.5}
                          max={10.0}
                          step={0.1}
                          value={predictInputs.Vibration}
                          onChange={(e) => setPredictInputs({ ...predictInputs, Vibration: parseFloat(e.target.value) || 0 })}
                          className="w-full accent-primary h-1 bg-muted rounded-lg appearance-none cursor-pointer"
                        />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-semibold">
                          <span>0.5</span>
                          <span className={predictInputs.Vibration >= safeLimits.Vibration ? "text-red-500 font-bold" : "text-muted-foreground"}>Limit: {safeLimits.Vibration}</span>
                          <span>10.0</span>
                        </div>
                      </div>

                      {/* Pressure Slider */}
                      <div className="space-y-2 p-4 rounded-xl bg-secondary/70 border-2 border-border">
                        <div className="flex justify-between items-center text-xs font-bold text-muted-foreground">
                          <span className="uppercase tracking-widest">Pressure</span>
                          <span className="font-mono font-bold text-foreground">
                            {predictInputs.Pressure.toFixed(1)} PSI
                          </span>
                        </div>
                        <input
                          type="range"
                          min={10}
                          max={80}
                          step={0.5}
                          value={predictInputs.Pressure}
                          onChange={(e) => setPredictInputs({ ...predictInputs, Pressure: parseFloat(e.target.value) || 0 })}
                          className="w-full accent-primary h-1 bg-muted rounded-lg appearance-none cursor-pointer"
                        />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-semibold">
                          <span>10 PSI</span>
                          <span className={predictInputs.Pressure >= safeLimits.Pressure ? "text-red-500 font-bold" : "text-muted-foreground"}>Limit: {safeLimits.Pressure}</span>
                          <span>80 PSI</span>
                        </div>
                      </div>

                      {/* Voltage Slider */}
                      <div className="space-y-2 p-4 rounded-xl bg-secondary/70 border-2 border-border">
                        <div className="flex justify-between items-center text-xs font-bold text-muted-foreground">
                          <span className="uppercase tracking-widest">Voltage</span>
                          <span className="font-mono font-bold text-foreground">
                            {predictInputs.Voltage.toFixed(0)} V
                          </span>
                        </div>
                        <input
                          type="range"
                          min={170}
                          max={260}
                          step={1}
                          value={predictInputs.Voltage}
                          onChange={(e) => setPredictInputs({ ...predictInputs, Voltage: parseFloat(e.target.value) || 0 })}
                          className="w-full accent-primary h-1 bg-muted rounded-lg appearance-none cursor-pointer"
                        />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-semibold">
                          <span>170 V</span>
                          <span className={predictInputs.Voltage >= safeLimits.Voltage || predictInputs.Voltage <= 190 ? "text-red-500 font-bold" : "text-muted-foreground"}>Safe: 190-240V</span>
                          <span>260 V</span>
                        </div>
                      </div>

                      {/* Current Slider */}
                      <div className="space-y-2 p-4 rounded-xl bg-secondary/70 border-2 border-border">
                        <div className="flex justify-between items-center text-xs font-bold text-muted-foreground">
                          <span className="uppercase tracking-widest">Current</span>
                          <span className="font-mono font-bold text-foreground">
                            {predictInputs.Current.toFixed(1)} A
                          </span>
                        </div>
                        <input
                          type="range"
                          min={2}
                          max={30}
                          step={0.5}
                          value={predictInputs.Current}
                          onChange={(e) => setPredictInputs({ ...predictInputs, Current: parseFloat(e.target.value) || 0 })}
                          className="w-full accent-primary h-1 bg-muted rounded-lg appearance-none cursor-pointer"
                        />
                        <div className="flex justify-between text-[11px] text-muted-foreground font-semibold">
                          <span>2 A</span>
                          <span className={predictInputs.Current >= safeLimits.Current ? "text-red-500 font-bold" : "text-muted-foreground"}>Limit: {safeLimits.Current}</span>
                          <span>30 A</span>
                        </div>
                      </div>

                      <button
                        type="submit"
                        disabled={isPredicting || !isBackendConnected}
                        className="w-full bg-primary hover:bg-primary/95 text-primary-foreground font-semibold py-3.5 px-4 rounded-xl transition-all text-sm flex items-center justify-center gap-2 disabled:opacity-50 mt-4 cursor-pointer shadow-[0_3px_0_rgba(27,37,24,0.15)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                      >
                        <Play className="h-3.5 w-3.5" />
                        {isPredicting ? "Computing Diagnosis..." : "Run Risk Classification"}
                      </button>

                    </form>
                  </div>

                  {/* Diagnostic Report: Large Minimal Text Indicator */}
                  <div className="lg:col-span-2 bg-card border-2 border-border rounded-md p-6 md:p-8 flex flex-col justify-between shadow-[4px_4px_0_rgba(29,33,25,0.08)]">
                    <div className="border-b-2 border-border pb-4">
                      <h3 className="editorial-display text-2xl text-foreground flex items-center gap-2">
                        <BrainCircuit className="h-4.5 w-4.5 text-primary" />
                        {selectedProfile?.label || "Machine"} condition estimate
                      </h3>
                      <p className="text-sm text-muted-foreground mt-1">
                        A model trained on generated data; not validated for real equipment
                      </p>
                    </div>

                    <div className="flex-1 flex flex-col justify-center items-start py-8">
                      {predictionResult ? (
                        <div className="w-full space-y-8">
                          
                          {/* Mega text indicator */}
                          <div className="space-y-1">
                            <span className="text-xs font-bold text-muted-foreground uppercase tracking-[0.12em] block">Illustrative model score</span>
                            <div className="flex items-baseline gap-3">
                              <h2 className={`text-6xl md:text-7xl font-bold tracking-tighter font-mono leading-none ${
                                predictionResult.status === "Healthy"
                                  ? "text-primary"
                                  : predictionResult.status === "Warning"
                                  ? "text-amber-600 dark:text-amber-400"
                                  : "text-red-700 dark:text-red-400"
                              }`}>
                                {predictionResult.failure_probability}%
                              </h2>
                              <Badge className={`px-2.5 py-0.5 text-xs font-bold rounded uppercase shadow-none border ${
                                predictionResult.status === "Healthy"
                                  ? "bg-primary/10 text-primary border-primary/20"
                                  : predictionResult.status === "Warning"
                                  ? "bg-amber-500/10 text-amber-800 border-amber-500/30"
                                  : "bg-red-500/10 text-red-700 border-red-500/30"
                              }`}>
                                {predictionResult.status}
                              </Badge>
                            </div>
                          </div>

                          {/* Action Directives */}
                          <div className="bg-secondary/75 p-5 rounded-xl border-2 border-border space-y-2 w-full max-w-lg">
                            <span className="block font-bold text-muted-foreground text-[11px] uppercase tracking-[0.12em]">
                              Guidance
                            </span>
                            <div className="flex gap-2 text-sm text-foreground font-medium leading-relaxed">
                              <ChevronRight className="h-4.5 w-4.5 text-primary shrink-0 mt-0.5" />
                              <span>{predictionResult.recommendation}</span>
                            </div>
                          </div>

                        </div>
                      ) : (
                        <div className="w-full flex flex-col items-center justify-center text-muted-foreground text-center space-y-2 py-16">
                          <BrainCircuit className="h-10 w-10 text-muted/20 animate-pulse" />
                          <h4 className="text-base font-semibold text-foreground">
                            Ready to estimate risk
                          </h4>
                          <p className="text-sm text-muted-foreground max-w-sm leading-relaxed">
                            Adjust the sensor values to explore how the illustrative model responds. This score is not a diagnosis or a safety decision.
                          </p>
                        </div>
                      )}
                    </div>
                  </div>

                </div>
              )}

            </div>
          )}
        </main>
      </div>
    </div>
  );
}
