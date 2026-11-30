"use client";

import { useEffect, useRef, useState } from "react";
import { observeWeightChange, type Direction, type WeightObservation } from "./weightChanges";
import styles from "./HardwareDebugPanel.module.css";

type Slot = {
  code: string;
  ready?: boolean;
  tare_ready?: boolean;
  grams?: number | null;
  bench_estimated_grams?: number | null;
  raw?: number | null;
  fault?: string | null;
};
type Unit = {
  unit_name: string;
  connection: "online" | "stale" | "offline";
  esp: {
    connection: "online" | "stale" | "offline";
    boot_id?: string | null;
    telemetry_seq?: number | null;
    sensor_mode?: "switch" | "hx711" | null;
    slots: Slot[];
  };
};

const slotCodes = [
  ...Array.from({ length: 8 }, (_, i) => `P-${String(i + 1).padStart(2, "0")}`),
  ...Array.from({ length: 4 }, (_, i) => `M-${String(i + 1).padStart(2, "0")}`),
];
// Temporarily not wired. Production firmware still requires all 12 channels.
const missingSensors = new Set(["M-02", "M-04"]);

// Calibrated grams when available; otherwise display the ESP bench estimate.
// The bench estimate is visualization-only and does not enable real workflows.
function liveGrams(slot: Slot | undefined): { value: number; estimated: boolean } | null {
  if (!slot?.ready || !slot.tare_ready || slot.fault) return null;
  if (typeof slot.grams === "number" && Number.isFinite(slot.grams)) {
    return { value: slot.grams, estimated: false };
  }
  if (typeof slot.bench_estimated_grams === "number" && Number.isFinite(slot.bench_estimated_grams)) {
    return { value: slot.bench_estimated_grams, estimated: true };
  }
  return null;
}

export default function HardwareDebugPanel() {
  const [units, setUnits] = useState<Unit[]>([]);
  const [selected, setSelected] = useState(0);
  const [directions, setDirections] = useState<Record<string, Direction | null>>({});
  const [error, setError] = useState("");
  const [updatedAt, setUpdatedAt] = useState("");
  const observations = useRef(new Map<string, WeightObservation>());

  useEffect(() => {
    let mounted = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let request: AbortController | undefined;
    const load = async () => {
      if (!mounted || document.hidden) return;
      request = new AbortController();
      try {
        const response = await fetch("/api/hardware-debug", {
          cache: "no-store", signal: request.signal,
        });
        if (!response.ok) throw new Error("Hardware unavailable");
        const data: { units?: Unit[] } = await response.json();
        if (!mounted || request.signal.aborted) return;
        const nextUnits = data.units || [];
        const nextDirections: Record<string, Direction | null> = {};
        nextUnits.forEach((unit, index) => {
          const active = unit.connection === "online" &&
            unit.esp.connection === "online" && unit.esp.sensor_mode === "hx711";
          const prefix = `${index}:${unit.unit_name}:${unit.esp.boot_id ?? "unknown"}`;
          for (const slot of unit.esp.slots || []) {
            if (missingSensors.has(slot.code)) continue;
            const key = `${prefix}:${slot.code}`;
            const reading = active ? liveGrams(slot) : null;
            if (!reading) {
              observations.current.delete(key);
              continue;
            }
            const previous = observations.current.get(key);
            // Distinct ESP telemetry frames count as distinct samples even when
            // the stabilized raw counts happen to be identical.
            const sampleId = unit.esp.telemetry_seq ?? slot.raw ?? null;
            const observation = observeWeightChange(previous, reading.value, sampleId, slot.code);
            observations.current.set(key, observation);
            nextDirections[key] = observation.lastDirection;
          }
        });
        // Each ESP boot gets a fresh reference; stale boot observations are discarded.
        const activeKeys = new Set(Object.keys(nextDirections));
        for (const key of observations.current.keys()) {
          if (!activeKeys.has(key)) observations.current.delete(key);
        }
        setDirections(nextDirections);
        setUnits(nextUnits);
        setError("");
        setUpdatedAt(new Date().toLocaleTimeString());
      } catch {
        if (mounted && !request?.signal.aborted) setError("Unable to read live sensors");
      } finally {
        if (mounted && !document.hidden) timer = setTimeout(load, 750);
      }
    };
    const visibility = () => {
      if (timer) clearTimeout(timer);
      if (document.hidden) request?.abort();
      else void load();
    };
    document.addEventListener("visibilitychange", visibility);
    void load();
    return () => {
      mounted = false;
      if (timer) clearTimeout(timer);
      request?.abort();
      document.removeEventListener("visibilitychange", visibility);
    };
  }, []);

  const unit = units[selected];
  const online = !error && unit?.connection === "online" && unit.esp.connection === "online";
  const hx711 = unit?.esp.sensor_mode === "hx711";
  const prefix = `${selected}:${unit?.unit_name ?? ""}:${unit?.esp.boot_id ?? "unknown"}`;

  return <main className={styles.page}>
    <header className={styles.header}>
      <div><b>SAULI</b><span>Weight monitor</span></div>
      <span className={styles.connection}>{error || (online ? "Live" : "Connecting…")}</span>
    </header>
    <div className={styles.content}>
      <div className={styles.toolbar}>
        <h1>Compartment weight</h1>
        {units.length > 1 && <select aria-label="SAULI unit" value={selected}
          onChange={(event) => setSelected(Number(event.target.value))}>
          {units.map((row, index) => <option value={index} key={index}>{row.unit_name}</option>)}
        </select>}
        {updatedAt && <span>Updated {updatedAt}</span>}
      </div>
      <div className={styles.grid}>
        {slotCodes.map((code) => {
          const missing = missingSensors.has(code);
          const slot = unit?.esp.slots?.find((row) => row.code === code);
          const reading = !missing && online && hx711 ? liveGrams(slot) : null;
          const ready = reading !== null;
          const direction = directions[`${prefix}:${code}`];
          const state = missing ? "Not connected"
            : !online || !hx711 || !slot || !slot.ready || slot.fault ? "Unavailable"
            : !slot.tare_ready ? "Taring…"
            : !reading ? "No reading"
            : direction === "increased" ? "↑ Weight increased"
            : direction === "decreased" ? "↓ Weight decreased" : "Ready";
          return <article key={code} className={styles.slot} data-state={direction || "idle"}
            data-missing={missing || !ready}>
            <b>{code}</b>
            <strong className={styles.grams}>{reading ? `${reading.estimated ? "≈" : ""}${reading.value.toFixed(1)} g` : "—"}</strong>
            <span className={styles.state}>{state}</span>
          </article>;
        })}
      </div>
    </div>
  </main>;
}
