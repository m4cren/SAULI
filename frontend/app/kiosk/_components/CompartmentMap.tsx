import type { Compartment } from "../_types/kiosk";
import { isSlotCode } from "@/libs/storage/slots";
import KioskIllustration from "./KioskIllustration";
import { doorLabels, unavailableBenchPositions, type DoorVisual } from "./workflowPresentation";

export default function CompartmentMap({ slots, assignedCode, section, door, wrongCode, detected = false, compact = false }: {
  slots: readonly Compartment[]; assignedCode?: string; section: string;
  door?: DoorVisual; wrongCode?: string | null; detected?: boolean; compact?: boolean;
}) {
  if (assignedCode && !isSlotCode(assignedCode)) return <p role="alert" className="kiosk-card p-4 text-amber-900">Please ask staff to locate this item.</p>;
  const assignedPocket = assignedCode ? assignedCode.startsWith("P-") : section === "Pocket-size";
  const banks = [{ pocket: true, name: "Pocket door", slots: slots.filter(s => s.size === "Pocket-size") },
    { pocket: false, name: "Medium door", slots: slots.filter(s => s.size === "Medium-size") }];
  return <section className={`kiosk-card cabinet-map ${compact ? "cabinet-map-compact" : ""}`} aria-label="Cabinet front view">
    {!compact && <div className="cabinet-heading"><strong>Find your compartment</strong><span>Front view</span></div>}
    <div className="cabinet-frame">
      {banks.map(bank => {
        const active = bank.pocket === assignedPocket;
        const visible = active && door;
        const label = visible ? doorLabels[visible] : active ? "Selected section" : "Other door";
        return <div key={bank.name} className={`cabinet-bank ${active ? "cabinet-bank-active" : ""}`} data-door={visible ? door : undefined}>
          <div className="cabinet-bank-heading"><KioskIllustration kind={visible && door === "unlocked" ? "unlock" : visible && door === "open" ? "door" : visible && door === "closed" ? "closeDoor" : visible && (door === "preparing" || door === "unknown") ? "wait" : "bank"}/><div><strong>{bank.name}</strong><span>{label}</span></div></div>
          <div className={`cabinet-cells ${bank.pocket ? "cabinet-pockets" : ""}`}>
            {bank.slots.map(slot => {
              const selected = slot.id === assignedCode;
              const wrong = slot.id === wrongCode;
              const unavailable = !selected && !wrong && unavailableBenchPositions.some(code => code === slot.id);
              const status = wrong ? "wrong" : selected ? detected ? "detected" : "assigned" : unavailable ? "unavailable" : "neutral";
              return <div key={slot.id} className="cabinet-cell" data-slot-state={status} aria-label={`${slot.id}${wrong ? ", needs attention" : selected ? ", your compartment" : unavailable ? ", unavailable" : ""}`}><strong>{slot.id}</strong>{wrong ? <span>!</span> : selected ? <span>{detected ? "✓" : "●"}</span> : unavailable ? <span>—</span> : null}</div>;
            })}
          </div>
        </div>;
      })}
    </div>
    {!compact && <div className="cabinet-legend"><span><i className="cabinet-legend-active"/>Your compartment</span><span><i className="cabinet-legend-disabled"/>Unavailable</span></div>}
  </section>;
}
