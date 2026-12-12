/** Presentation only: never authorizes, retries, or completes a transaction. */
export type DoorVisual = "unknown" | "preparing" | "unlocked" | "open" | "closed";
export type WorkflowStep = "preparing" | "open" | "move" | "close" | "saving" | "retry" | "reconnecting" | "help" | "correction";

type Observation = {
  hardwareOnline: boolean | null;
  hardwareDoor: string | null;
  hardwarePhase: string | null;
  localPhase: string | null;
  lastUnlock: { status: string; activated_at: string | null; deactivated_at: string | null } | null;
  unlockCommandStatus: string | null;
  unlockStatus: string | null;
  hardwareError: string | null;
  unlockError: string | null;
  assignedPresent: boolean | null;
  expectedPresent: boolean | null;
  locallyCompleted: boolean;
  syncPending: boolean;
};

export function describeDoor(s: Observation): DoorVisual {
  if (s.hardwareOnline !== true) return "unknown";
  if (s.hardwareDoor === "open") return "open";
  if (s.hardwareDoor !== "closed") return "unknown";
  // The API associates lastUnlock with this workflow. Do not equate queued,
  // acknowledged, or a closed reed with a confirmed unlocked latch.
  if (s.hardwarePhase === "awaiting_door_open" && s.unlockStatus !== "unavailable"
    && s.unlockCommandStatus === "acked" && s.lastUnlock?.status === "accepted"
    && s.lastUnlock.activated_at && !s.lastUnlock.deactivated_at) return "unlocked";
  if (s.hardwarePhase === "awaiting_door_open" && s.unlockStatus !== "unavailable"
    && !s.unlockError && !s.hardwareError) return "preparing";
  return "closed";
}

export function describeWorkflow(s: Observation): WorkflowStep {
  if (s.hardwarePhase === "requires_review") return "help";
  if (s.hardwarePhase === "warning_active") return "correction";
  if (s.hardwareOnline === false) return "reconnecting";
  if (s.hardwareError) {
    if (/cannot reach the backend|connection recovers|synchronization/i.test(s.hardwareError)) return "reconnecting";
    if (/verification is still pending/i.test(s.hardwareError) && s.hardwareDoor === "closed") return "saving";
    return "help";
  }
  if (s.hardwareOnline === true && s.hardwareDoor === "closed" && (s.localPhase === "door_closed"
    || s.locallyCompleted || s.syncPending || s.hardwarePhase === "synchronizing"
    || s.hardwarePhase === "awaiting_door_close" || s.hardwarePhase === "provisional_success")) return "saving";
  if (s.hardwareOnline === true && s.hardwareDoor === "open") {
    return s.hardwarePhase === "provisional_success" && s.expectedPresent !== null
      && s.assignedPresent === s.expectedPresent ? "close" : "move";
  }
  if (s.unlockStatus === "unavailable" || s.unlockCommandStatus === "failed"
    || s.lastUnlock?.status === "failed" || s.lastUnlock?.status === "rejected" || s.unlockError) return "retry";
  return describeDoor(s) === "unlocked" ? "open" : "preparing";
}

/** Physical door sides, as viewed by the person standing at the kiosk. */
export function doorSide(slot: string): "left" | "right" {
  return slot.startsWith("M-") ? "right" : "left";
}

export const doorLabels: Record<DoorVisual, string> = {
  unknown: "Selected door", preparing: "Selected door", unlocked: "Unlocked", open: "Door open", closed: "Door closed",
};

// The availability endpoint exposes counts, not per-position statuses.
// This is a display-only annotation of the current bench cabinet, NOT a new
// assignment or validation policy. Remove these marks when the slots are repaired.
export const unavailableBenchPositions = ["P-06", "P-08", "M-02", "M-04"] as const;
