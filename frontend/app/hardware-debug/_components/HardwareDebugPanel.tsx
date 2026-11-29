"use client";

import { useEffect, useState } from "react";
import styles from "./HardwareDebugPanel.module.css";

type Connection = "online" | "stale" | "offline";
type Slot = {
  code: string;
  ready?: boolean;
  grams?: number | null;
  raw?: number | null;
  dt_gpio?: number | null;
  baseline_g?: number | null;
  weight_change_g?: number | null;
  tare_ready?: boolean;
  present?: boolean | null;
  calibrated?: boolean;
  light_command?: boolean;
  light_mode?: string;
  fault?: string | null;
  movement?: "placed" | "lifted" | null;
};
type Unit = {
  unit_name: string;
  received_at: string;
  observed_at?: string | null;
  sequence?: number | null;
  connection: Connection;
  doors: Record<string, { raw_level: number | null; door: string }>;
  outputs: Record<string, boolean>;
  esp: {
    connection: Connection;
    sensor_mode?: "hx711" | "switch" | null;
    frame_errors: number;
    slots: Slot[];
    error: string | null;
  };
  door_workflow?: { command_id?: string | null; door?: string | null; phase?: string; fault?: string | null };
  events: { at: string; kind: string; command_id?: string | null }[];
};

const codes = [
  ...Array.from({ length: 8 }, (_, i) => `P-${String(i + 1).padStart(2, "0")}`),
  ...Array.from({ length: 4 }, (_, i) => `M-${String(i + 1).padStart(2, "0")}`),
];
// TEMPORARY cabinet setup: M-04's HX711 is not installed yet.
const missingHx711 = new Set(["M-04"]);
// Display-only change hint for bench testing, not a workflow decision.
const DEBUG_CHANGE_HINT_G = 5;
const outputs = [
  ["main_light", "Main light"],
  ["buzzer", "Buzzer"],
  ["pocket_solenoid", "Pocket lock"],
  ["medium_solenoid", "Medium lock"],
] as const;
const formatWeight = (value: number | null | undefined) =>
  typeof value === "number" && Number.isFinite(value)
    ? `${value > 0 ? "+" : ""}${value.toFixed(2)} g`
    : "—";
const pretty = (value: string | undefined | null) => value?.replaceAll("_", " ") || "Unknown";

export default function HardwareDebugPanel() {
  const [mode, setMode] = useState<"live" | "simulation">("live");
  const [units, setUnits] = useState<Unit[]>([]);
  const [selected, setSelected] = useState(0);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshedAt, setRefreshedAt] = useState<string | null>(null);
  const [simDoors, setSimDoors] = useState({ pocket: false, medium: false });
  const [simSlots, setSimSlots] = useState<Record<string, boolean>>({});
  const [simLights, setSimLights] = useState<Record<string, boolean>>({});
  const [simSelected, setSimSelected] = useState("P-01");
  const [simEsp, setSimEsp] = useState(true);
  const [simBackend, setSimBackend] = useState(true);
  const [events, setEvents] = useState<string[]>([]);

  useEffect(() => {
    if (mode !== "live") return;
    let active = true;
    let inFlight = false;
    let refreshPending = false;
    let retryDelay = 1000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    const schedule = (delay: number) => {
      if (timer) clearTimeout(timer);
      if (active && !document.hidden) timer = setTimeout(() => { void load(); }, delay);
    };
    const load = async () => {
      if (!active || document.hidden) return;
      if (inFlight) { refreshPending = true; return; }
      inFlight = true;
      const requestController = new AbortController();
      controller = requestController;
      let succeeded = false;
      try {
        const response = await fetch("/api/hardware-debug", { cache: "no-store", signal: requestController.signal });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (active && !requestController.signal.aborted && !document.hidden) {
          setUnits(data.units || []);
          setRefreshedAt(new Date().toISOString());
          setError("");
        }
        succeeded = true;
        retryDelay = 1000;
      } catch {
        if (active && !requestController.signal.aborted && !document.hidden) setError("Hardware status is unavailable. Check the Pi and backend connections.");
      } finally {
        inFlight = false;
        if (controller === requestController) controller = undefined;
        if (active) {
          if (succeeded || !document.hidden) setLoading(false);
          schedule(refreshPending ? 0 : succeeded ? 250 : retryDelay);
          if (!succeeded) retryDelay = Math.min(retryDelay * 2, 10000);
          refreshPending = false;
        }
      }
    };
    const onVisibility = () => {
      if (document.hidden) {
        if (timer) clearTimeout(timer);
        controller?.abort();
      } else {
        schedule(0);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    void load();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [mode]);

  const unit = units[selected];
  const sensorMode = mode === "simulation" ? "simulation" : unit?.esp.sensor_mode || "unknown";
  const liveConnected = mode === "live" && !error && unit?.connection === "online" && unit.esp.connection === "online";
  const workflowPhase = mode === "live" ? unit?.door_workflow?.phase : null;
  const workflowActive = Boolean(workflowPhase && !["idle", "completed", "synced", "fault"].includes(workflowPhase));
  const log = (message: string) => setEvents((old) => [`${new Date().toLocaleTimeString()} ${message}`, ...old].slice(0, 8));
  const slots = codes.map((code) => unit?.esp.slots?.find((slot) => slot.code === code) || { code } as Slot);
  const status = (slot: Slot) => {
    if (missingHx711.has(slot.code) && sensorMode !== "switch") return { label: "Not installed", tone: "off" };
    if (mode === "simulation") {
      if (!simEsp) return { label: "Simulated offline", tone: "off" };
      if (!(slot.code in simSlots)) return { label: "Ready to simulate", tone: "neutral" };
      return simSlots[slot.code]
        ? { label: "Item placed", tone: "positive" }
        : { label: "Item lifted", tone: "negative" };
    }
    if (!liveConnected || !slot.ready || slot.fault) return { label: "Sensor unavailable", tone: "off" };
    if (sensorMode === "hx711") {
      if (!slot.tare_ready) return { label: "Taring…", tone: "neutral" };
      if (!slot.calibrated) return { label: "Calibrate", tone: "warning" };
      if (slot.movement === "placed") return { label: "Item placed", tone: "positive" };
      if (slot.movement === "lifted") return { label: "Item lifted", tone: "negative" };
      // During idle bench testing, show the *relative direction* only.
      // Signed grams since startup tare cannot prove logical item occupancy.
      if (!workflowActive && typeof slot.grams === "number" && Number.isFinite(slot.grams)) {
        if (slot.grams >= DEBUG_CHANGE_HINT_G) return { label: "Weight increased", tone: "neutral" };
        if (slot.grams <= -DEBUG_CHANGE_HINT_G) return { label: "Weight decreased", tone: "neutral" };
      }
      return workflowActive ? { label: "Monitoring", tone: "neutral" } : { label: "Ready", tone: "positive" };
    }
    if (typeof slot.present === "boolean") return slot.present
      ? { label: "Item present", tone: "positive" }
      : { label: "Empty", tone: "neutral" };
    return { label: "Waiting", tone: "neutral" };
  };

  return <main className={styles.shell}>
    <header className={styles.header}>
      <div><strong>SAULI</strong><span>Hardware debug</span></div>
      <span className={styles.headerTag}>{mode === "live" ? "Live · read only" : "Browser simulation"}</span>
    </header>

    <div className={styles.content}>
      <div className={styles.toolbar} role="group" aria-label="Diagnostics mode">
        <button aria-pressed={mode === "live"} onClick={() => setMode("live")}>Live</button>
        <button aria-pressed={mode === "simulation"} onClick={() => setMode("simulation")}>Simulation</button>
        {mode === "live" && units.length > 1 && <select aria-label="SAULI unit" value={selected} onChange={(e) => setSelected(Number(e.target.value))}>{units.map((row, i) => <option key={i} value={i}>{row.unit_name}</option>)}</select>}
        {mode === "live" && refreshedAt && <small className={styles.refresh}>Updated {new Date(refreshedAt).toLocaleTimeString()}</small>}
      </div>
      {(error || loading || mode === "simulation" || !unit) && <p className={styles.notice} role="status">{
        mode === "simulation" ? "Local visual simulation only. These controls do not operate the actual cabinet." :
        loading ? "Connecting to SAULI…" : error || "No hardware telemetry received yet."
      }</p>}

      <section className={styles.overview} aria-label="System status">
        <div className={styles.overviewCard}><small>Backend</small><b>{mode === "simulation" ? (simBackend ? "Simulated online" : "Offline") : error ? "Unavailable" : unit?.connection || "No data"}</b></div>
        <div className={styles.overviewCard}><small>Raspberry Pi</small><b>{mode === "simulation" ? "Simulated" : unit?.connection || "No data"}</b></div>
        <div className={styles.overviewCard}><small>ESP32-S3</small><b>{mode === "simulation" ? (simEsp ? "Simulated" : "Offline") : unit?.esp.connection || "No data"}</b></div>
        {(["pocket", "medium"] as const).map((door) => <div className={styles.overviewCard} key={door}>
          <small>{door === "pocket" ? "Pocket door" : "Medium door"}</small>
          <b>{mode === "simulation" ? (simDoors[door] ? "Open" : "Closed") : pretty(unit?.doors?.[door]?.door)}</b>
        </div>)}
      </section>

      <section className={styles.sensorSection} aria-label="Compartment sensors">
        <div className={styles.sectionHeading}>
          <div><h1>Compartment sensors</h1><p>During idle testing, weight increases/decreases are hints only. Item placed/lifted is confirmed during active workflows. Zero does not mean empty.</p></div>
          <span className={styles.sensorCount}>11 sensor positions · M-04 missing</span>
        </div>
        <div className={styles.slotGrid}>{slots.map((slot) => {
          const label = status(slot);
          const unavailable = missingHx711.has(slot.code) && sensorMode !== "switch";
          const hasWeight = mode === "live" && sensorMode === "hx711" && !unavailable && liveConnected && slot.ready && slot.tare_ready && slot.calibrated;
          return <article className={styles.slot} data-tone={label.tone} key={slot.code}>
            <div className={styles.slotHeading}><b>{slot.code}</b><span className={styles.pill} role="status">{label.label}</span></div>
            {mode === "live" && sensorMode === "hx711" && !unavailable && <>
              <div className={styles.weight}><strong>{hasWeight ? formatWeight(slot.grams) : "—"}</strong><small>Since startup tare</small></div>
              {typeof slot.weight_change_g === "number" && <p className={styles.change}>Workflow change <b>{formatWeight(slot.weight_change_g)}</b></p>}
            </>}
            {unavailable && <p className={styles.slotHint}>HX711 not connected</p>}
            {mode === "live" && sensorMode === "switch" && <p className={styles.slotHint}>Switch input</p>}
            {mode === "simulation" && !unavailable && <p className={styles.slotHint}>Local demonstration</p>}
            <small className={styles.light}>Light: {mode === "simulation" ? (simLights[slot.code] ? "On" : "Off") : pretty(slot.light_mode || (slot.light_command ? "On" : "Off"))}</small>
            {mode === "live" && sensorMode === "hx711" && !unavailable && <details className={styles.slotDetails}>
              <summary>Sensor details</summary>
              <dl>
                <dt>Raw count</dt><dd>{slot.raw ?? "—"}</dd>
                <dt>Workflow baseline</dt><dd>{formatWeight(slot.baseline_g)}</dd>
                <dt>DT / shared CLK</dt><dd>GPIO{slot.dt_gpio ?? "?"} / GPIO47</dd>
                <dt>Tare</dt><dd>{slot.tare_ready ? "Ready" : "Pending"}</dd>
                <dt>Calibration</dt><dd>{slot.calibrated ? "Saved" : "Required"}</dd>
                <dt>Fault</dt><dd>{slot.fault || "None"}</dd>
              </dl>
            </details>}
          </article>;
        })}</div>
      </section>

      <section className={styles.outputs} aria-label="Output commands">
        {outputs.map(([key, label]) => <div key={key}><span>{label}</span><b>{mode === "simulation" ? "Simulated off" : unit?.outputs?.[key] ? "On" : "Off"}</b></div>)}
      </section>

      {mode === "simulation" && <details className={styles.advanced}>
        <summary>Local simulation controls</summary>
        <div className={styles.controls}>
          <button onClick={() => { setSimDoors((s) => ({ ...s, pocket: !s.pocket })); log("Pocket magnet changed"); }}>Toggle pocket door</button>
          <button onClick={() => { setSimDoors((s) => ({ ...s, medium: !s.medium })); log("Medium magnet changed"); }}>Toggle medium door</button>
          <button onClick={() => { setSimEsp((s) => !s); log("ESP link changed"); }}>Toggle ESP link</button>
          <button onClick={() => { setSimBackend((s) => !s); log("Backend link changed"); }}>Toggle backend link</button>
          <label>Compartment<select value={simSelected} onChange={(e) => setSimSelected(e.target.value)}>{codes.filter((code) => !missingHx711.has(code)).map((code) => <option key={code}>{code}</option>)}</select></label>
          <button onClick={() => { setSimSlots((s) => ({ ...s, [simSelected]: !s[simSelected] })); log(`${simSelected} ${simSlots[simSelected] ? "item lifted" : "item placed"}`); }}>Place / lift item</button>
          <button onClick={() => { setSimLights((s) => ({ ...s, [simSelected]: !s[simSelected] })); log(`${simSelected} light changed`); }}>Toggle light</button>
        </div>
      </details>}

      <details className={styles.advanced}>
        <summary>Advanced diagnostics and event feed</summary>
        <div className={styles.diagnostics}>
          <p><b>Sensor mode:</b> {sensorMode} · <b>UART errors:</b> {unit?.esp.frame_errors ?? "—"} · <b>Sample:</b> {unit?.sequence ?? "—"}</p>
          <p><b>Door workflow:</b> {pretty(unit?.door_workflow?.phase)} {unit?.door_workflow?.fault ? `· ${pretty(unit.door_workflow.fault)}` : ""}</p>
          <p className={styles.disclaimer}>Output values show software commands, not confirmed electrical levels. Sensor readings are relative to startup tare.</p>
          <h2>Recent events</h2>
          {mode === "simulation" ? (events.length ? events.map((event, i) => <p key={i}>{event}</p>) : <p>No simulated events yet.</p>) : unit?.events?.length ? unit.events.map((event, i) => <p key={`${event.at}-${i}`}>{new Date(event.at).toLocaleTimeString()} · {pretty(event.kind)}</p>) : <p>No recent events.</p>}
        </div>
      </details>
    </div>
  </main>;
}
