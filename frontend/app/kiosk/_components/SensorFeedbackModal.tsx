"use client";
import KioskIllustration from "./KioskIllustration";
import SensorSimulationControls from "./SensorSimulationControls";

/** Provisional feedback only. The existing shell removes it on a warning or closure. */
export default function SensorFeedbackModal({ kind, slotCode }: { kind: "deposit" | "retrieval"; slotCode: string }) {
  return <div className="kiosk-feedback-overlay"><section role="status" aria-live="polite" aria-label="Correct item detected" className="kiosk-feedback-card"><span className="kiosk-success-icon"><KioskIllustration kind="check"/></span><p className="kiosk-eyebrow">{kind === "deposit" ? "Item detected" : "Item collected"} · {slotCode}</p><h2>Close the door</h2><p>Close it carefully to finish.</p><KioskIllustration kind="closeDoor" className="kiosk-close-illustration"/><SensorSimulationControls inFeedback/></section></div>;
}
