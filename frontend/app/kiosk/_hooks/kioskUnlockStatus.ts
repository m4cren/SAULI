import type { HardwareWorkflow } from "@/libs/api/sauli";

export type KioskUnlockStatus = "queued" | "unavailable" | null;

export function hardwareWorkflowError(workflow: HardwareWorkflow): string | null {
  if (workflow.phase === "requires_review") {
    return "Door workflow requires staff review. Keep the door closed and ask SAULI staff to check the cabinet.";
  }
  if (!workflow.finalization_error) return null;
  // Normal post-close settling is already shown by the verification screen.
  if (["LOCAL_SENSOR_VERIFICATION_PENDING", "SENSOR_SETTLING", "POST_CLOSE_SEQUENCE_REQUIRED",
    "FRESH_POST_CLOSE_SENSOR_REQUIRED", "FRESH_SNAPSHOT_REQUIRED", "LOCAL_HX711_COMPLETION_REQUIRED",
    "FINALIZATION_PENDING"].includes(workflow.finalization_error)
    && workflow.phase !== "warning_active" && workflow.wrong_slots.length === 0
    && (workflow.phase === "awaiting_door_close"
      || (workflow.phase === "provisional_success" && workflow.door === "closed")
      || (workflow.local_phase === "door_closed" && workflow.door === "closed"))) return null;
  if (workflow.finalization_error === "SYNCHRONIZATION_PENDING"
    && workflow.locally_completed) return null;
  if (workflow.finalization_error === "BACKEND_UNAVAILABLE") {
    return workflow.locally_completed
      ? "The door is secured locally. SAULI will keep retrying the database synchronization."
      : "SAULI cannot reach the backend. Keep the door and item unchanged while the connection recovers.";
  }
  if (["FINALIZATION_PENDING", "FRESH_POST_CLOSE_SENSOR_REQUIRED", "FRESH_SNAPSHOT_REQUIRED",
    "POST_CLOSE_SEQUENCE_REQUIRED", "SENSOR_DATA_INCOMPLETE"].includes(workflow.finalization_error)) {
    return "The door is closed, but final sensor verification is still pending. Keep the door closed and the item in its assigned position.";
  }
  return `Final verification stopped (${workflow.finalization_error}). Keep the door closed and ask SAULI staff for help.`;
}

export function isFinalizedPlacement(workflow: HardwareWorkflow): boolean {
  return workflow.placement_status === "placed"
    && workflow.phase === "completed"
    && workflow.wrong_slots.length === 0;
}

export function isFinalizedRetrieval(workflow: HardwareWorkflow): boolean {
  return workflow.retrieval_status === "completed"
    && workflow.phase === "completed"
    && workflow.wrong_slots.length === 0;
}

export function isResolvedWarning(workflow: HardwareWorkflow): boolean {
  return workflow.wrong_slots.length === 0
    && workflow.phase !== null
    && workflow.phase !== "warning_active"
    && workflow.phase !== "requires_review";
}

export function resolveUnlockStatus(
  current: KioskUnlockStatus,
  workflow: HardwareWorkflow,
): KioskUnlockStatus {
  if (workflow.phase === null || workflow.unlock_retry_available
    || workflow.unlock_command_status === "failed"
    || workflow.last_unlock?.status === "failed"
    || workflow.last_unlock?.status === "rejected") return "unavailable";
  if (workflow.phase === "awaiting_door_open"
    && ["pending", "claimed", "acked"].includes(workflow.unlock_command_status ?? "")) {
    // A lost POST response can still leave a committed command to observe.
    return "queued";
  }
  return current;
}

/** Provisional feedback: never confuse a verified weight transition with
 * post-close verification or a database-recorded completion. */
export function showProvisionalConfirmation(status: {
  hardwareOnline: boolean | null;
  hardwareDoor: string | null;
  hardwarePhase: string | null;
  assignedPresent: boolean | null;
  expectedPresent: boolean | null;
  locallyCompleted: boolean;
  syncPending: boolean;
  hasBlockingWarning: boolean;
}): boolean {
  return status.hardwareOnline === true
    && status.hardwareDoor === "open"
    && status.hardwarePhase === "provisional_success"
    && status.expectedPresent !== null
    && status.assignedPresent === status.expectedPresent
    && !status.locallyCompleted
    && !status.syncPending
    && !status.hasBlockingWarning;
}
