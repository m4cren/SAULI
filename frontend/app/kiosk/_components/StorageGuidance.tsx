"use client";

import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";
import CompartmentMap from "./CompartmentMap";
import DoorUnlockNotice from "./DoorUnlockNotice";
import KioskIllustration, { type Illustration } from "./KioskIllustration";
import { describeDoor, describeWorkflow, doorSide } from "./workflowPresentation";

export default function StorageGuidance({ kind, slot, section, item }: { kind: "deposit" | "retrieval"; slot: string; section: string; item?: string }) {
  const kiosk = useKiosk();
  const deposit = kind === "deposit";
  const step = describeWorkflow(kiosk);
  const door = describeDoor(kiosk);
  const bank = slot.startsWith("P-") ? "pocket" : "medium";
  const side = doorSide(slot);
  const copy: Record<typeof step, { title: string; detail: string; icon: Illustration }> = {
    preparing: { title: "Preparing compartment…", detail: "Keep the door closed while SAULI checks the sensors. It will unlock automatically.", icon: "wait" },
    open: { title: `Open the ${side} door`, detail: `Use compartment ${slot}.`, icon: "unlock" },
    move: { title: deposit ? "Place your item here" : "Collect your item here", detail: deposit ? "Place the item fully inside the highlighted compartment." : "Lift only your item from the highlighted compartment.", icon: deposit ? "deposit" : "retrieve" },
    close: { title: "Close the door", detail: deposit ? "Your item has been detected." : "Your item has been collected.", icon: "closeDoor" },
    saving: { title: deposit ? "Saving your item…" : "Completing retrieval…", detail: "Please wait a moment. Keep the door closed.", icon: "wait" },
    retry: { title: "Door not ready", detail: "Please wait for the door to open before moving any item.", icon: "warning" },
    reconnecting: { title: "Reconnecting…", detail: "Please leave the door and item as they are.", icon: "wait" },
    help: { title: "Staff assistance needed", detail: "Please do not move any items or force the door.", icon: "warning" },
    correction: { title: "Check the compartment", detail: "Follow the warning to restore the item.", icon: "warning" },
  };
  const message = copy[step];
  const stage = step === "saving" ? 3 : step === "close" ? 2 : step === "move" ? 1 : 0;
  const labels = ["Open door", deposit ? "Place item" : "Collect item", "Close door", "Finish"];
  return <><FlowHeading flow={deposit ? "found" : "retrieve"} current={3} compact title={deposit ? "Store your item" : "Retrieve your item"} subtitle="Follow the highlighted compartment." />
    <div className="kiosk-grid kiosk-storage-grid">
      <CompartmentMap slots={kiosk.slots} assignedCode={slot} section={section} door={door} wrongCode={kiosk.state.wrongSlot} detected={step === "close" || (step === "saving" && kiosk.expectedPresent !== null && kiosk.assignedPresent === kiosk.expectedPresent)} />
      <section className="kiosk-card kiosk-instruction" data-step={step}>
        <div className="kiosk-instruction-top"><span>{side === "left" ? "Left" : "Right"} door · {bank === "pocket" ? "Pocket" : "Medium"}</span><strong>{slot}</strong></div>
        <div className="kiosk-instruction-body" role="status" aria-live="polite"><KioskIllustration kind={message.icon} className="kiosk-action-art"/><h2>{(step === "preparing" || step === "open") && <span className="kiosk-direction-arrow" aria-hidden="true">{side === "left" ? "←" : "→"} </span>}{message.title}</h2><p>{message.detail}</p>{!deposit && item && step === "move" && <strong className="kiosk-item-caption">{item}</strong>}</div>
        <DoorUnlockNotice />
        {kiosk.state.error && step !== "help" && <p role="alert" className="kiosk-notice">We couldn&apos;t complete that action. Please follow the instructions or ask staff for help.</p>}
        {["preparing", "open", "move", "close", "saving"].includes(step) && <ol className="kiosk-action-progress" aria-label="Storage progress">{labels.map((label, i) => <li key={label} aria-current={stage === i ? "step" : undefined} data-done={i < stage}><span>{i < stage ? "✓" : i + 1}</span>{label}</li>)}</ol>}
        {process.env.NODE_ENV !== "production" && <details className="mt-2 text-sm"><summary>Hardware simulation</summary><div className="grid grid-cols-2 gap-2"><Button type="button" disabled={kiosk.busy} onClick={deposit ? kiosk.simulateCorrectPlacement : kiosk.simulateCorrectItem}>Correct item</Button><Button type="button" variant="outline" disabled={kiosk.busy} onClick={deposit ? kiosk.simulateWrongPlacement : kiosk.simulateWrongItem}>Wrong item</Button></div></details>}
      </section>
    </div></>;
}
