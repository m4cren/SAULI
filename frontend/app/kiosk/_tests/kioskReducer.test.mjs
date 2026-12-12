import assert from "node:assert/strict";
import test from "node:test";
import { initialKioskState, kioskReducer } from "../_hooks/kioskReducer.ts";

const move = (state, action) => kioskReducer(state, action);
const review = { name: "Blue reusable water bottle with a loop handle", summary: "Blue metal bottle", category: "Drinkware", color: "Blue", material: "Metal", size: "Pocket-size" };

test("found item shows summary preview before identified result", () => {
  let state = move(initialKioskState, { type: "START_FOUND" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
  assert.equal(state.screen.step, "captureFront");
  state = move(state, { type: "IMAGE_SELECTED", kind: "front", url: "blob:front" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
  assert.equal(state.screen.step, "captureBack");
  state = move(state, { type: "IMAGE_SELECTED", kind: "back", url: "blob:back" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "back" });
  state = move(state, { type: "IDENTIFY_STARTED" });
  assert.equal(state.screen.step, "foundLocation");
  state = move(state, { type: "LOCATION_CHANGED", value: "Library" });
  state = move(state, { type: "IDENTIFY_STARTED" });
  state = move(state, { type: "IDENTIFIED", review, size: "pocket" });
  assert.equal(state.screen.step, "review");
  assert.equal(state.storageSize, "pocket");
  state = move(state, { type: "CORRECTION_NOTE_CHANGED", value: "Scratch near base" });
  state = move(state, { type: "SAVE_REVIEW" });
  assert.equal(state.screen.step, "summary");
  assert.deepEqual(state.review, review);
  assert.equal(state.correctionNote, "Scratch near base");
  state = move(state, { type: "RESET" });
});

test("a corrected Qwen size replaces the original suggestion", () => {
  const state = move({ ...initialKioskState, screen: { mode: "found", step: "review" }, review, storageSize: "pocket" },
    { type: "REVIEW_RECONCILED", review: { ...review, size: "Medium-size" }, size: "medium" });
  assert.equal(state.screen.step, "summary");
  assert.equal(state.storageSize, "medium");
});

test("inconsistent views keep side one and send side two back for capture", () => {
  let state = move(initialKioskState, { type: "START_FOUND" });
  state = move(state, { type: "IMAGE_SELECTED", kind: "front", url: "blob:first" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
  state = move(state, { type: "IMAGE_SELECTED", kind: "back", url: "blob:other" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "back" });
  state = move(state, { type: "LOCATION_CHANGED", value: "Library" });
  state = move(state, { type: "IDENTIFY_STARTED" });
  state = move(state, { type: "DIFFERENT_ITEM" });
  assert.equal(state.screen.step, "differentItem");
  const retakeFirst = move(state, { type: "RETAKE_SIDE", side: "front" });
  assert.equal(retakeFirst.screen.step, "captureFront");
  assert.equal(retakeFirst.images.front, null);
  assert.equal(retakeFirst.images.back, "blob:other");
  state = move(state, { type: "RETAKE_SIDE", side: "back" });
  assert.equal(state.screen.step, "captureBack");
  assert.equal(state.images.front, "blob:first");
  assert.equal(state.images.back, null);
  assert.equal(state.foundLocation, "Library");
});

test("explicit analysis rejection does not create an assignment", () => {
  for (const reason of ["noItem", "hazardousItem", "looseMoney"]) {
    let state = move(initialKioskState, { type: "START_FOUND" });
    state = move(state, { type: "IMAGE_SELECTED", kind: "front", url: "blob:first" });
    state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
    state = move(state, { type: "IMAGE_SELECTED", kind: "back", url: "blob:second" });
    state = move(state, { type: "SIDE_ACCEPTED", side: "back" });
    state = move(state, { type: "LOCATION_CHANGED", value: "Library" });
    state = move(state, { type: "IDENTIFY_STARTED" });
    state = move(state, { type: "CAPTURE_REJECTED", reason });
    assert.equal(state.screen.step, reason);
    assert.equal(state.assignment, null);
  }
});

test("wrong placement blocks correct placement until removal", () => {
  let state = { ...initialKioskState, screen: { mode: "found", step: "summary" }, review };
  state = move(state, { type: "FOUND_CONFIRMED", assignment: { item_id: "item-1", slot_code: "P-07", section: "pocket" } });
  assert.equal(state.screen.step, "placement");
  state = move(state, { type: "WRONG_PLACEMENT" });
  assert.equal(state.modal, "wrongPlacement");
  state = move(state, { type: "CORRECT_PLACEMENT" });
  assert.equal(state.screen.step, "placement");
  state = move(state, { type: "WRONG_PLACEMENT_REMOVED" });
  assert.equal(state.screen.step, "placement");
  state = move(state, { type: "CORRECT_PLACEMENT" });
  assert.equal(state.screen.step, "placementCorrect");
  state = move(state, { type: "DOOR_CLOSED" });
  assert.equal(state.screen.step, "stored");
});

test("wrong retrieval returns to location without completing", () => {
  let state = move(initialKioskState, { type: "START_RETRIEVE" });
  state = move(state, { type: "QR_CHECK_STARTED" });
  state = move(state, { type: "QR_VALID", retrieval: { id: "session-1", status: "validated", item_summary: "Watch", slot_code: "M-04", section: "medium", slot_status: "occupied", action_token: "test" } });
  assert.equal(state.validatedRetrieval.slot_code, "M-04");
  state = move(state, { type: "SHOW_ITEM_LOCATION" });
  state = move(state, { type: "WRONG_ITEM" });
  state = move(state, { type: "CORRECT_ITEM" });
  assert.equal(state.modal, "wrongItem");
  assert.equal(state.screen.step, "itemLocation");
  state = move(state, { type: "WRONG_ITEM_RETURNED" });
  assert.equal(state.screen.step, "itemLocation");
  state = move(state, { type: "CORRECT_ITEM" });
  assert.equal(state.screen.step, "retrieved");
});

test("retrieval completes on QR verified screen without requiring Show item location", () => {
  let state = move(initialKioskState, { type: "START_RETRIEVE" });
  state = move(state, { type: "QR_CHECK_STARTED" });
  state = move(state, { type: "QR_VALID", retrieval: { id: "session-1", status: "validated", item_summary: "Wallet", slot_code: "P-01", section: "pocket", slot_status: "occupied", action_token: "test" } });
  assert.equal(state.screen.step, "qrVerified");
  state = move(state, { type: "CORRECT_ITEM" });
  assert.equal(state.screen.step, "retrieved");
  assert.equal(state.validatedRetrieval, null);
});

test("wrong compartment is reported even before opening item location screen", () => {
  let state = move(initialKioskState, { type: "START_RETRIEVE" });
  state = move(state, { type: "QR_CHECK_STARTED" });
  state = move(state, { type: "QR_VALID", retrieval: { id: "session-1", status: "validated", item_summary: "Wallet", slot_code: "P-01", section: "pocket", slot_status: "occupied", action_token: "test" } });
  state = move(state, { type: "WRONG_ITEM", slot: "P-02" });
  assert.equal(state.modal, "wrongItem");
  assert.equal(state.wrongSlot, "P-02");
  state = move(state, { type: "CORRECT_ITEM" });
  assert.equal(state.screen.step, "qrVerified");
  state = move(state, { type: "WRONG_ITEM_RETURNED" });
  state = move(state, { type: "CORRECT_ITEM" });
  assert.equal(state.screen.step, "retrieved");
});

test("invalid QR can be retried and reset clears images", () => {
  let state = move(initialKioskState, { type: "START_RETRIEVE" });
  state = move(state, { type: "QR_CHECK_STARTED" });
  state = move(state, { type: "QR_INVALID", message: "Already used", code: "RETRIEVAL_QR_ALREADY_USED" });
  assert.equal(state.screen.step, "invalidQr");
  assert.equal(state.qrErrorCode, "RETRIEVAL_QR_ALREADY_USED");
  state = move(state, { type: "TRY_ANOTHER_QR" });
  assert.equal(state.screen.step, "uploadQr");
  state = move(state, { type: "IMAGE_SELECTED", kind: "qr", url: "blob:qr" });
  state = move(state, { type: "RESET" });
  assert.deepEqual(state.images, { front: null, back: null, qr: null });
  assert.deepEqual(state.screen, { mode: "home" });
});

test("final review retakes one side while preserving the other and the found location", () => {
  let state = move(initialKioskState, { type: "START_FOUND" });
  state = move(state, { type: "IMAGE_SELECTED", kind: "front", url: "blob:front" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
  state = move(state, { type: "IMAGE_SELECTED", kind: "back", url: "blob:back" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "back" });
  state = move(state, { type: "LOCATION_CHANGED", value: "Library" });

  state = move(state, { type: "RETAKE_SIDE", side: "front" });
  assert.equal(state.screen.step, "captureFront");
  assert.equal(state.images.front, null);
  assert.equal(state.images.back, "blob:back");
  state = move(state, { type: "IMAGE_SELECTED", kind: "front", url: "blob:new-front" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "front" });
  assert.equal(state.screen.step, "foundLocation");
  assert.equal(state.foundLocation, "Library");

  state = move(state, { type: "RETAKE_SIDE", side: "back" });
  assert.equal(state.screen.step, "captureBack");
  assert.equal(state.images.front, "blob:new-front");
  assert.equal(state.images.back, null);
  state = move(state, { type: "IMAGE_SELECTED", kind: "back", url: "blob:new-back" });
  state = move(state, { type: "SIDE_ACCEPTED", side: "back" });
  assert.equal(state.screen.step, "foundLocation");
});

// Presentation reads the existing workflow, but never determines completion.
import { describeDoor, describeWorkflow, doorSide } from "../_components/workflowPresentation.ts";
const doorObservation = {
  hardwareOnline: true, hardwareDoor: "closed", hardwarePhase: "awaiting_door_open", localPhase: "authorized",
  lastUnlock: null, unlockCommandStatus: "pending", unlockStatus: "queued", hardwareError: null, unlockError: null,
  assignedPresent: false, expectedPresent: true, locallyCompleted: false, syncPending: false,
};
test("queued or stale commands do not visually unlock a door", () => {
  assert.equal(describeDoor(doorObservation), "preparing");
  assert.equal(describeWorkflow(doorObservation), "preparing");
  const activated = { ...doorObservation, lastUnlock: { status: "accepted", activated_at: "now", deactivated_at: null } };
  assert.notEqual(describeDoor(activated), "unlocked");
  const ack = { ...activated, unlockCommandStatus: "acked", localPhase: "unlocked" };
  assert.equal(describeDoor(ack), "unlocked");
  assert.equal(describeWorkflow(ack), "open");
  assert.equal(describeDoor({ ...ack, hardwareOnline: false }), "unknown");
  assert.notEqual(describeDoor({ ...ack, lastUnlock: { ...ack.lastUnlock, deactivated_at: "later" } }), "unlocked");
  assert.notEqual(describeDoor({ ...ack, unlockStatus: "unavailable" }), "unlocked");
});
test("deposit and retrieval guide movement only after an observed door opening", () => {
  const open = { ...doorObservation, hardwareDoor: "open", hardwarePhase: "door_open", localPhase: "door_open" };
  assert.equal(describeDoor(open), "open");
  assert.equal(describeWorkflow(open), "move");
  for (const expectedPresent of [true, false]) {
    const matching = { ...open, expectedPresent, assignedPresent: expectedPresent, hardwarePhase: "provisional_success" };
    assert.equal(describeWorkflow(matching), "close");
    assert.equal(describeWorkflow({ ...matching, assignedPresent: !expectedPresent }), "move");
    assert.equal(describeWorkflow({ ...matching, assignedPresent: null }), "move");
  }
});
test("post-close verification and record saving are neutral, not success or error", () => {
  const closed = { ...doorObservation, hardwarePhase: "awaiting_door_close", localPhase: "door_closed", assignedPresent: true };
  assert.equal(describeDoor(closed), "closed");
  assert.equal(describeWorkflow(closed), "saving");
  assert.equal(describeWorkflow({ ...closed, hardwarePhase: "synchronizing", locallyCompleted: true, syncPending: true }), "saving");
  assert.equal(describeWorkflow({ ...closed, hardwareError: "Final sensor verification is still pending." }), "saving");
  assert.equal(describeWorkflow({ ...closed, hardwareError: "Final verification stopped (REAL_FAULT)." }), "help");
  assert.equal(describeWorkflow({ ...closed, hardwarePhase: "requires_review" }), "help");
  assert.equal(describeWorkflow({ ...closed, hardwarePhase: "warning_active" }), "correction");
});
test("rejected unlocks and lost connections remain actionable", () => {
  assert.equal(describeWorkflow({ ...doorObservation, unlockStatus: "unavailable" }), "retry");
  assert.equal(describeWorkflow({ ...doorObservation, unlockCommandStatus: "failed" }), "retry");
  assert.equal(describeWorkflow({ ...doorObservation, hardwareOnline: false }), "reconnecting");
  assert.equal(describeWorkflow({ ...doorObservation, hardwarePhase: "requires_review", unlockStatus: "unavailable" }), "help");
});

test("door instructions follow the physical cabinet sides", () => {
  for (let i = 1; i <= 4; i++) assert.equal(doorSide(`M-0${i}`), "right");
  for (let i = 1; i <= 8; i++) assert.equal(doorSide(`P-0${i}`), "left");
});
