import test from "node:test";
import assert from "node:assert/strict";
import { pocketCodes, mediumCodes, slotCodes, slotTotals, isSlotCode } from "../libs/storage/slots.ts";
import { initialKioskState, kioskReducer } from "../app/kiosk/_hooks/kioskReducer.ts";
import { initialClaimantState, claimantReducer } from "../libs/claimant/claimantReducer.ts";
import { isAllowedKioskAction } from "../libs/api/kiosk-actions.ts";
import { hardwareWorkflowError, isFinalizedPlacement, isFinalizedRetrieval, isResolvedWarning, resolveUnlockStatus, showProvisionalConfirmation } from "../app/kiosk/_hooks/kioskUnlockStatus.ts";
import { createCaptureLightQueue } from "../app/kiosk/_hooks/captureLightQueue.ts";
import { homeCapacity } from "../app/kiosk/_hooks/homeCapacity.ts";
import { describeWorkflow } from "../app/kiosk/_components/workflowPresentation.ts";

test("baseline preparation stays in the locked waiting state and failure offers retry", () => {
  const waiting = { hardwareOnline: true, hardwareDoor: "closed",
    hardwarePhase: "awaiting_door_open", localPhase: null, lastUnlock: null,
    unlockCommandStatus: null, unlockStatus: "queued", hardwareError: null,
    unlockError: null, assignedPresent: null, expectedPresent: null,
    locallyCompleted: false, syncPending: false };
  assert.equal(describeWorkflow(waiting), "preparing");
  assert.equal(describeWorkflow({ ...waiting, unlockStatus: "unavailable",
    unlockError: "Sensors need another try" }), "retry");
});

test("home deposit availability distinguishes full, recovery, and connection failure", () => {
  const pocket = { can_assign: false, available: 0 };
  const medium = { can_assign: false, available: 0 };
  assert.equal(homeCapacity({}, false), "checking");
  assert.equal(homeCapacity({ pocket, medium }, false), "full");
  assert.equal(homeCapacity({ pocket, medium: { can_assign: true, available: 1 } }, false), "available");
  assert.equal(homeCapacity({ pocket, medium }, true), "unavailable");
});

test("kiosk waits for a completed backend placement before showing success", () => {
  const workflow = { placement_status: "reserved", phase: "provisional_success", wrong_slots: [] };
  assert.equal(isFinalizedPlacement(workflow), false);
  assert.equal(isFinalizedPlacement({ ...workflow, phase: "awaiting_door_close" }), false);
  assert.equal(isFinalizedPlacement({ ...workflow, placement_status: "placed" }), false);
  assert.equal(isFinalizedPlacement({ ...workflow, placement_status: "placed", phase: "completed", wrong_slots: ["P-02"] }), false);
  assert.equal(isFinalizedPlacement({ ...workflow, placement_status: "placed", phase: "completed" }), true);
});

test("retrieval remains provisional and warnings require backend resolution", () => {
  const workflow = { retrieval_status: "pending", phase: "awaiting_door_close", wrong_slots: [] };
  assert.equal(isFinalizedRetrieval(workflow), false);
  assert.equal(isFinalizedRetrieval({ ...workflow, retrieval_status: "completed" }), false);
  assert.equal(isFinalizedRetrieval({ ...workflow, retrieval_status: "completed", phase: "completed", wrong_slots: ["P-02"] }), false);
  assert.equal(isFinalizedRetrieval({ ...workflow, retrieval_status: "completed", phase: "completed" }), true);
  assert.equal(isResolvedWarning({ ...workflow, phase: "warning_active" }), false);
  assert.equal(isResolvedWarning({ ...workflow, phase: "requires_review" }), false);
  assert.equal(isResolvedWarning({ ...workflow, phase: null }), false);
  assert.equal(isResolvedWarning({ ...workflow, wrong_slots: ["P-02"] }), false);
  assert.equal(isResolvedWarning(workflow), true);
});

test("finalization errors are actionable and never count as success", () => {
  const pending = { placement_status: "reserved", phase: "awaiting_door_close",
    wrong_slots: [], finalization_error: "SENSOR_DATA_INCOMPLETE" };
  assert.equal(isFinalizedPlacement(pending), false);
  assert.match(hardwareWorkflowError(pending), /final sensor verification/i);
  assert.match(hardwareWorkflowError({ ...pending, finalization_error: "BACKEND_UNAVAILABLE" }), /cannot reach the backend/i);
  assert.match(hardwareWorkflowError({ ...pending, phase: "requires_review", finalization_error: null }), /staff/i);
  assert.equal(hardwareWorkflowError({ ...pending, finalization_error: null }), null);
});

test("normal post-close verification does not display a false error or success", () => {
  const pending = { placement_status: "reserved", retrieval_status: "pending",
    phase: "awaiting_door_close", wrong_slots: [],
    finalization_error: "LOCAL_SENSOR_VERIFICATION_PENDING" };
  assert.equal(hardwareWorkflowError(pending), null);
  assert.equal(isFinalizedPlacement(pending), false);
  assert.equal(isFinalizedRetrieval(pending), false);
  // The live Pi overlay can retain provisional_success after the reed closes.
  for (const code of ["LOCAL_SENSOR_VERIFICATION_PENDING", "SENSOR_SETTLING",
    "POST_CLOSE_SEQUENCE_REQUIRED", "FRESH_POST_CLOSE_SENSOR_REQUIRED", "LOCAL_HX711_COMPLETION_REQUIRED"]) {
    const live = { ...pending, phase: "provisional_success", door: "closed",
      local_phase: "door_closed", finalization_error: code };
    assert.equal(hardwareWorkflowError(live), null);
    assert.equal(isFinalizedPlacement(live), false);
    assert.equal(isFinalizedRetrieval(live), false);
  }
  assert.match(hardwareWorkflowError({ ...pending, phase: "requires_review" }), /staff/i);
  assert.match(hardwareWorkflowError({ ...pending, phase: "warning_active", wrong_slots: ["P-02"] }), /stopped/i);
  assert.match(hardwareWorkflowError({ ...pending, finalization_error: "BENCH_SENSOR_MODE_MISMATCH" }), /BENCH_SENSOR_MODE_MISMATCH/);
});

test("local completion is visible while recorded success still waits for synchronization", () => {
  const synchronizing = {
    placement_status: "reserved", phase: "synchronizing", wrong_slots: [],
    locally_completed: true, sync_pending: true,
    finalization_error: "SYNCHRONIZATION_PENDING",
  };
  assert.equal(hardwareWorkflowError(synchronizing), null);
  assert.equal(isFinalizedPlacement(synchronizing), false);
  assert.equal(isFinalizedPlacement({ ...synchronizing, placement_status: "placed",
    phase: "completed", sync_pending: false }), true);
  assert.match(hardwareWorkflowError({ ...synchronizing,
    finalization_error: "BACKEND_UNAVAILABLE" }), /secured locally/i);
});

test("capture-light failures reach the caller without blocking a later safety OFF", async () => {
  const calls = [];
  const queueLight = createCaptureLightQueue(async (enabled) => {
    calls.push(enabled);
    if (enabled) throw new Error("CAPTURE_LIGHT_UNAVAILABLE");
  });
  await assert.rejects(queueLight(true), /CAPTURE_LIGHT_UNAVAILABLE/);
  await queueLight(false);
  assert.deepEqual(calls, [true, false]);
});

test("kiosk observes a committed unlock and does not show a failed command as waiting", () => {
  const waiting = { phase: "awaiting_door_open", unlock_retry_available: false,
    unlock_command_status: "pending", last_unlock: null };
  assert.equal(resolveUnlockStatus("unavailable", waiting), "queued");
  assert.equal(resolveUnlockStatus("queued", { ...waiting, unlock_command_status: "failed" }), "unavailable");
  assert.equal(resolveUnlockStatus("queued", { ...waiting, unlock_command_status: "acked",
    last_unlock: { status: "rejected" } }), "unavailable");
  assert.equal(resolveUnlockStatus("queued", { ...waiting, phase: null,
    unlock_command_status: null }), "unavailable");
  assert.equal(resolveUnlockStatus("queued", { ...waiting, unlock_retry_available: true }), "unavailable");
});

test("an old unconfirmed command must not be presented as a successful unlock", () => {
  const unconfirmed = { phase: "awaiting_door_open", unlock_command_status: null,
    unlock_retry_available: false, last_unlock: null };
  assert.equal(resolveUnlockStatus("unavailable", unconfirmed), "unavailable");
  assert.equal(resolveUnlockStatus("queued", { ...unconfirmed,
    unlock_command_status: "failed" }), "unavailable");
});

test("kiosk proxy permits both guarded unlock requests and rejects unrelated actions", () => {
  const id = "a74c1c56-650a-407e-b946-f2c25482093c";
  assert.equal(isAllowedKioskAction(`found-items/${id}/request-unlock`), true);
  assert.equal(isAllowedKioskAction(`retrieval-sessions/${id}/request-unlock`), true);
  assert.equal(isAllowedKioskAction(`found-items/${id}/simulate-placement`), true);
  assert.equal(isAllowedKioskAction(`found-items/${id}/delete`), false);
  assert.equal(isAllowedKioskAction("found-items/not-a-uuid/request-unlock"), false);
});

const assigned = { item_id: "item-1", status: "available", storage_size: "medium", section: "Medium-size", slot_code: "M-02", slot_status: "reserved", placement_status: "reserved" };

test("shared cabinet layout contains exactly the supported unique positions", () => {
  assert.equal(pocketCodes.length, 8);
  assert.equal(mediumCodes.length, 4);
  assert.equal(new Set(slotCodes).size, 12);
  assert.equal(slotCodes[0], "P-01");
  assert.equal(pocketCodes.at(-1), "P-08");
  assert.equal(slotCodes.at(-1), "M-04");
  assert.ok(isSlotCode("M-02"));
  for (const removed of ["P-09", "P-10", "M-05"]) assert.ok(!isSlotCode(removed));
  assert.ok(!isSlotCode("C3"));
  const allRows = [...slotCodes.map(() => ({ status: "available", is_active: true })),
    ...["P-09", "P-10", "M-05"].map(() => ({ status: "available", is_active: false }))];
  assert.equal(slotTotals(allRows).total, 12);
  assert.equal(slotTotals(allRows).available, 12);
});

test("kiosk uses the assigned API position and requires placement before success", () => {
  assert.equal(initialKioskState.storageSize, null);
  let state = { ...initialKioskState, screen: { mode: "found", step: "summary" } };
  state = kioskReducer(state, { type: "SIZE_SELECTED", size: "medium" });
  assert.equal(state.storageSize, "medium");
  state = kioskReducer(state, { type: "FOUND_CONFIRMED", assignment: assigned });
  assert.equal(state.assignment.slot_code, "M-02");
  assert.equal(state.screen.step, "placement");
  state = kioskReducer(state, { type: "PLACEMENT_SUCCEEDED", assignment: { ...assigned, slot_status: "occupied", placement_status: "placed" } });
  assert.equal(state.screen.step, "stored");
  assert.equal(state.assignment.slot_status, "occupied");
});

test("full section does not create an assignment", () => {
  const state = kioskReducer({ ...initialKioskState, screen: { mode: "found", step: "summary" } }, { type: "NO_SLOTS", size: "pocket" });
  assert.equal(state.screen.step, "noSlots");
  assert.equal(state.fullSize, "pocket");
  assert.equal(state.assignment, null);
});

test("claimant confirmation does not reveal a storage position", () => {
  const item = { id: "item-1", itemId: "item-1", name: "Watch" };
  const state = claimantReducer(initialClaimantState, { type: "CLAIM_CONFIRMED", item, session: { id: "session-1", qrPayload: "SAULI:RETRIEVAL:v1:example", issuedAt: "2026-10-11T00:00:00Z", expiresAt: "2026-10-11T03:00:00Z", status: "issued", itemSummary: item.name } });
  assert.equal(state.confirmedSlot, undefined);
  assert.equal(state.retrievalSession.itemSummary, item.name);
  assert.equal(state.selectedItem.id, "item-1");
});

test("admin totals change when a polled slot changes state", () => {
  const first = [{ status: "available" }, { status: "reserved" }, { status: "occupied" }, { status: "out_of_service" }];
  assert.deepEqual(slotTotals(first), { total: 4, available: 1, reserved: 1, occupied: 1, out_of_service: 1, unavailable: 2 });
  assert.deepEqual(slotTotals([{ status: "occupied" }, ...first.slice(1), { status: "occupied", is_active: false }]),
    { total: 4, available: 0, reserved: 1, occupied: 2, out_of_service: 1, unavailable: 2 });
});

test("correct open-door placement shows provisional popup; warnings take precedence", () => {
  const valid = { hardwareOnline: true, hardwareDoor: "open",
    hardwarePhase: "provisional_success", assignedPresent: true,
    expectedPresent: true, locallyCompleted: false, syncPending: false,
    hasBlockingWarning: false };
  assert.equal(showProvisionalConfirmation(valid), true);
  assert.equal(showProvisionalConfirmation({ ...valid, hasBlockingWarning: true }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, hardwarePhase: "warning_active" }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, assignedPresent: false }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, hardwareDoor: "closed" }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, locallyCompleted: true }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, syncPending: true }), false);
  assert.equal(showProvisionalConfirmation({ ...valid, expectedPresent: false,
    assignedPresent: false }), true);
});

test("an unrelated slot change replaces provisional confirmation with warning, then restores it", () => {
  const observed = { hardwareOnline: true, hardwareDoor: "open",
    hardwarePhase: "provisional_success", assignedPresent: true,
    expectedPresent: true, locallyCompleted: false, syncPending: false,
    hasBlockingWarning: false };
  let state = { ...initialKioskState,
    screen: { mode: "found", step: "placement" }, assignment: assigned };
  assert.equal(showProvisionalConfirmation(observed), true);
  state = kioskReducer(state, { type: "WRONG_PLACEMENT", slot: "M-01" });
  assert.equal(state.modal, "wrongPlacement");
  assert.equal(showProvisionalConfirmation({ ...observed,
    hasBlockingWarning: Boolean(state.modal) }), false);
  state = kioskReducer(state, { type: "WRONG_PLACEMENT_REMOVED" });
  assert.equal(state.modal, null);
  assert.equal(showProvisionalConfirmation({ ...observed,
    hasBlockingWarning: Boolean(state.modal) }), true);
});
