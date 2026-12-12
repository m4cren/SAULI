"use client";

import { useEffect, useState } from "react";
import styles from "./HardwareDebugPanel.module.css";

type Slot = {
  code: string;
  ready?: boolean;
  tare_ready?: boolean;
  grams?: number | null;
  bench_estimated_grams?: number | null;
  raw?: number | null;
  fault?: string | null;
  movement_status?: "ready" | "increased" | "decreased" | "unavailable";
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
// Firmware reports disabled channels; do not hide healthy channels on other units.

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
  const [error, setError] = useState("");
  const [updatedAt, setUpdatedAt] = useState("");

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
          const slot = unit?.esp.slots?.find((row) => row.code === code);
          const missing = slot?.fault === "disabled";
          const reading = !missing && online && hx711 ? liveGrams(slot) : null;
          const ready = reading !== null;
          const direction = slot?.movement_status;
          const state = missing ? "Temporarily disabled"
            : !online ? "Not connected"
            : !hx711 || !slot || !slot.ready || slot.fault ? "Unavailable"
            : !slot.tare_ready ? "Taring…"
            : !reading ? "No reading"
            : direction === "increased" ? "↑ Weight increased"
            : direction === "decreased" ? "↓ Weight decreased"
            : direction === "ready" ? "Ready" : "Unavailable";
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
