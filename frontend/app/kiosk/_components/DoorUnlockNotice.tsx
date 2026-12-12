"use client";

import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import { describeWorkflow } from "./workflowPresentation";

export default function DoorUnlockNotice() {
  const kiosk = useKiosk();
  const step = describeWorkflow(kiosk);
  if (step !== "retry" && step !== "help" && step !== "reconnecting" && step !== "correction") return null;
  const retry = kiosk.hardwareDoor !== "open" && kiosk.localPhase !== "door_closed" && !kiosk.locallyCompleted && !kiosk.syncPending && kiosk.unlockStatus === "unavailable" && kiosk.hardwarePhase !== "requires_review" && kiosk.hardwarePhase !== "warning_active";
  return <div role="status" className="kiosk-notice">
    <p>{step === "reconnecting" ? "Connection interrupted. Please leave the door and item as they are." : step === "retry" ? "The door could not open. Try again if it is closed, or ask staff for help." : step === "correction" ? "Restore the affected compartment before continuing." : "Please keep the door closed and ask SAULI staff for help."}</p>
    {retry && <Button type="button" variant="outline" disabled={kiosk.busy} onClick={kiosk.retryUnlock} className="kiosk-button">{kiosk.busy ? "Trying again…" : "Try opening the door again"}</Button>}
  </div>;
}
