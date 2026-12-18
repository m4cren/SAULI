"use client";

import { createContext, useContext, useEffect, useReducer, useRef, useState, type ReactNode } from "react";
import { analyzeFoundItem, confirmAndStoreFoundItem, getAllSlotAvailability, getHardwareWorkflow, reconcileFoundItemReview, requestFoundUnlock, requestRetrievalUnlock, SauliApiError, setCaptureLight, simulateItemPlacement, simulateRetrievalEvent, validateRetrievalQr, type AllSlotAvailability, type FoundItemAnalysis, type HardwareWorkflow, type SlotAvailability } from "@/libs/api/sauli";
import { BrowserQRCodeReader } from "@zxing/browser";
import { mediumCodes, pocketCodes, type StorageSize } from "@/libs/storage/slots";
import type { Compartment } from "../_types/kiosk";
import type { ImageKind } from "../_types/kiosk";
import { initialKioskState, kioskReducer } from "./kioskReducer";
import { hardwareWorkflowError, isFinalizedPlacement, isFinalizedRetrieval, isResolvedWarning, resolveUnlockStatus, type KioskUnlockStatus } from "./kioskUnlockStatus";
import { createCaptureLightQueue } from "./captureLightQueue";
import { homeCapacity as classifyHomeCapacity } from "./homeCapacity";
import { AvailabilityRequests } from "./availabilityRequests";

const allowedImageTypes = new Set(["image/png", "image/jpeg", "image/webp"]);
const queueLight = createCaptureLightQueue(setCaptureLight);
const AVAILABILITY_POLL_MS = 30_000;

function useKioskFlow(initialAvailability: AllSlotAvailability | null) {
  const [state, dispatch] = useReducer(kioskReducer, initialKioskState);
  const [availability, setAvailability] = useState<Partial<Record<StorageSize, SlotAvailability>>>(initialAvailability ?? {});
  const [availabilityError, setAvailabilityError] = useState(false);
  const [requests] = useState(() => new AvailabilityRequests<AllSlotAvailability>(getAllSlotAvailability, (value, failed) => {
    setAvailability(value ?? {});
    setAvailabilityError(failed);
  }));
  const initialAvailabilityPending = useRef(initialAvailability !== null);
  const [analysis, setAnalysis] = useState<FoundItemAnalysis | null>(null);
  const [busy, setBusy] = useState(false);
  const [hardwareOnline, setHardwareOnline] = useState<boolean | null>(null);
  const [hardwarePhase, setHardwarePhase] = useState<HardwareWorkflow["phase"] | null>(null);
  const [hardwareDoor, setHardwareDoor] = useState<HardwareWorkflow["door"]>("unknown");
  const [lastUnlock, setLastUnlock] = useState<HardwareWorkflow["last_unlock"]>(null);
  const [unlockCommandStatus, setUnlockCommandStatus] = useState<HardwareWorkflow["unlock_command_status"]>(null);
  const [unlockStatus, setUnlockStatus] = useState<KioskUnlockStatus>(null);
  const [hardwareError, setHardwareError] = useState<string | null>(null);
  // Do not overwrite the actual unlock POST error with a periodic GET poll.
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const [assignedPresent, setAssignedPresent] = useState<boolean | null>(null);
  const [assignedMovementStatus, setAssignedMovementStatus] = useState<HardwareWorkflow["assigned_movement_status"]>(null);
  const [expectedPresent, setExpectedPresent] = useState<boolean | null>(null);
  const [localPhase, setLocalPhase] = useState<HardwareWorkflow["local_phase"]>(null);
  const [locallyCompleted, setLocallyCompleted] = useState(false);
  const [syncPending, setSyncPending] = useState(false);
  const [lightFault, setLightFault] = useState(false);
  const lightOwned = useRef(false);
  const files = useRef<{ front: File | null; back: File | null }>({ front: null, back: null });
  const confirmationKey = useRef<string | null>(null);
  const confirmInFlight = useRef(false);
  const placementInFlight = useRef(false);
  const retrievalInFlight = useRef(false);
  const retryInFlight = useRef(false);
  const decodeInFlight = useRef(false);
  const qrFile = useRef<File | null>(null);
  const objectUrls = useRef<Record<ImageKind, string | null>>({ front: null, back: null, qr: null });
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const slots: readonly Compartment[] = [...pocketCodes.map((id) => ({ id: id as Compartment["id"], size: "Pocket-size" as const, occupied: false })),
    ...mediumCodes.map((id) => ({ id: id as Compartment["id"], size: "Medium-size" as const, occupied: false }))];
  const availableCount = state.storageSize ? availability[state.storageSize]?.available ?? null : null;
  const homeCapacity = classifyHomeCapacity(availability, availabilityError);
  const captureActive = state.screen.mode === "found" &&
    (state.screen.step === "captureFront" || state.screen.step === "captureBack") &&
    !state.modal && !lightFault;

  useEffect(() => {
    if (!captureActive) {
      if (lightOwned.current) {
        lightOwned.current = false;
        void queueLight(false).catch((cause) => setHardwareError(
          cause instanceof Error ? cause.message : "The capture light could not be switched off."));
      }
      return;
    }
    lightOwned.current = true;
    void queueLight(true).then(() => setLightFault(false)).catch((cause) => {
      setLightFault(true);
      setHardwareError(cause instanceof Error ? cause.message : "The capture light could not be switched on.");
    });
    const refresh = window.setInterval(() => void queueLight(true).catch((cause) => {
      setLightFault(true);
      setHardwareError(cause instanceof Error ? cause.message : "The capture light stopped responding.");
    }), 5000);
    return () => window.clearInterval(refresh);
  }, [captureActive]);

  useEffect(() => {
    const stopLight = () => {
      if (lightOwned.current) {
        lightOwned.current = false;
        void queueLight(false).catch((cause) => setHardwareError(
          cause instanceof Error ? cause.message : "The capture light could not be switched off."));
      }
    };
    window.addEventListener("pagehide", stopLight);
    return () => window.removeEventListener("pagehide", stopLight);
  }, []);

  useEffect(() => {
    if (state.screen.mode !== "home") return;
    let active = true;
    let cycle = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const poll = async (fresh = false, startedInCycle = cycle) => {
      if (!active || document.hidden) return;
      try { await requests.refresh(fresh); } catch { /* The error state is shown on the homepage. */ }
      if (active && startedInCycle === cycle && !document.hidden) timer = setTimeout(() => void poll(), AVAILABILITY_POLL_MS);
    };
    const onVisibility = () => {
      cycle++;
      if (timer) clearTimeout(timer);
      timer = null;
      if (document.hidden) requests.invalidate();
      else void poll(true);
    };
    document.addEventListener("visibilitychange", onVisibility);
    if (initialAvailabilityPending.current && !document.hidden) {
      initialAvailabilityPending.current = false;
      timer = setTimeout(() => void poll(), AVAILABILITY_POLL_MS);
    } else {
      initialAvailabilityPending.current = false;
      void poll(true);
    }
    return () => {
      active = false;
      cycle++;
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      requests.invalidate();
    };
  }, [state.screen.mode, requests]);

  const screenStep = state.screen.mode === "home" ? null : state.screen.step;
  useEffect(() => {
    if ((state.screen.mode === "found" && (screenStep === "summary" || screenStep === "stored")) ||
        (state.screen.mode === "retrieve" && screenStep === "retrieved")) {
      void requests.refresh(true).catch(() => { /* Keep the visible connection error. */ });
    }
  }, [state.screen.mode, screenStep, requests]);

  useEffect(() => {
    const urls = objectUrls;
    const pending = timer;
    return () => {
      if (pending.current) clearTimeout(pending.current);
      Object.values(urls.current).forEach((url) => { if (url) URL.revokeObjectURL(url); });
    };
  }, []);

  useEffect(() => {
    const assignment = state.screen.mode === "found" && state.screen.step === "placement" ? state.assignment : null;
    const retrieval = state.screen.mode === "retrieve" && (state.screen.step === "qrVerified" || state.screen.step === "itemLocation") ? state.validatedRetrieval : null;
    if (!assignment && !retrieval) return;
    let active = true;
    let polling = false;
    async function poll() {
      if (polling) return;
      polling = true;
      try {
        const retryingAtStart = retryInFlight.current;
        const workflow = await getHardwareWorkflow(assignment ? { itemId: assignment.item_id } : { sessionId: retrieval!.id });
        if (!active || retryingAtStart || retryInFlight.current) return;
        setHardwareOnline(workflow.hardware_online);
        setHardwarePhase(workflow.phase);
        setHardwareDoor(workflow.door);
        setLastUnlock(workflow.last_unlock);
        setUnlockCommandStatus(workflow.unlock_command_status);
        setAssignedPresent(workflow.assigned_present);
        setAssignedMovementStatus(workflow.assigned_movement_status ?? null);
        setExpectedPresent(workflow.expected_present);
        setLocalPhase(workflow.local_phase);
        setLocallyCompleted(workflow.locally_completed);
        setSyncPending(workflow.sync_pending);
        setHardwareError(hardwareWorkflowError(workflow));
        setUnlockStatus((current) => resolveUnlockStatus(current, workflow));
        if (assignment) {
          if (workflow.wrong_slots.length) dispatch({ type: "WRONG_PLACEMENT", slot: workflow.wrong_slots[0] });
          else if (state.modal === "wrongPlacement" && isResolvedWarning(workflow)) dispatch({ type: "WRONG_PLACEMENT_REMOVED" });
          else if (isFinalizedPlacement(workflow)) dispatch({ type: "PLACEMENT_SUCCEEDED", assignment: { ...assignment, placement_status: "placed", slot_status: "occupied" } });
        } else if (retrieval) {
          if (workflow.wrong_slots.length) dispatch({ type: "WRONG_ITEM", slot: workflow.wrong_slots[0] });
          else if (state.modal === "wrongItem" && isResolvedWarning(workflow)) dispatch({ type: "WRONG_ITEM_RETURNED" });
          else if (isFinalizedRetrieval(workflow)) dispatch({ type: "CORRECT_ITEM" });
        }
      } catch { if (active) { setHardwareOnline(false); setHardwarePhase(null); setHardwareDoor("unknown"); setLastUnlock(null); setUnlockCommandStatus(null); setAssignedPresent(null); setAssignedMovementStatus(null); setExpectedPresent(null); setLocalPhase(null); setLocallyCompleted(false); setSyncPending(false); setHardwareError("Live hardware status is unavailable. Keep the door and item unchanged while SAULI reconnects."); } }
      finally { polling = false; }
    }
    void poll();
    // Poll more often while a door workflow is active; the in-flight guard
    // above prevents overlapping requests on a slow network.
    const interval = window.setInterval(() => void poll(), 350);
    return () => { active = false; window.clearInterval(interval); };
  }, [state.screen, state.assignment, state.validatedRetrieval, state.modal]);

  function clearTimer() {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }

  function clearImage(kind: ImageKind) {
    const url = objectUrls.current[kind];
    if (url) URL.revokeObjectURL(url);
    objectUrls.current[kind] = null;
  }

  function selectFile(kind: ImageKind, file: File) {
    if (!allowedImageTypes.has(file.type) && !(file.type === "" && /\.(png|jpe?g|webp)$/i.test(file.name))) {
      dispatch({ type: "SET_ERROR", message: "Choose a PNG, JPG, JPEG, or WebP image." });
      return;
    }
    const limit = kind === "qr" ? 5_000_000 : 10_485_760;
    if (file.size > limit) {
      dispatch({ type: "SET_ERROR", message: kind === "qr" ? "Choose a QR image smaller than 5 MB." : "Choose an item image no larger than 10 MiB." });
      return;
    }
    clearImage(kind);
    const url = URL.createObjectURL(file);
    objectUrls.current[kind] = url;
    if (kind === "front" || kind === "back") { files.current[kind] = file; confirmationKey.current = null; }
    if (kind === "qr") qrFile.current = file;
    dispatch({ type: "IMAGE_SELECTED", kind, url });
  }

  function reset() {
    clearTimer();
    (Object.keys(objectUrls.current) as ImageKind[]).forEach(clearImage);
    setAvailability({});
    setAvailabilityError(false);
    setUnlockError(null);
    files.current = { front: null, back: null };
    qrFile.current = null;
    confirmationKey.current = null;
    setAnalysis(null);
    setHardwarePhase(null);
    setHardwareDoor("unknown");
    setLastUnlock(null);
    setUnlockStatus(null);
    setUnlockCommandStatus(null);
    setHardwareError(null);
    setAssignedPresent(null);
    setExpectedPresent(null);
    setLocalPhase(null);
    setLocallyCompleted(false);
    setSyncPending(false);
    setLightFault(false);
    dispatch({ type: "RESET" });
  }

  function retakePhotos() {
    clearTimer();
    clearImage("front");
    clearImage("back");
    files.current = { front: null, back: null };
    confirmationKey.current = null;
    setAnalysis(null);
    setLightFault(false);
    dispatch({ type: "RETAKE_PHOTOS" });
  }

  function retakeSide(side: "front" | "back") {
    clearImage(side);
    files.current[side] = null;
    confirmationKey.current = null;
    setAnalysis(null);
    setLightFault(false);
    dispatch({ type: "RETAKE_SIDE", side });
  }

  async function identify() {
    if (!state.foundLocation.trim()) {
      dispatch({ type: "SET_ERROR", message: "Enter where the item was found." });
      return;
    }
    if (!files.current.front || !files.current.back) {
      dispatch({ type: "SET_ERROR", message: "Capture or upload both the front and back images before analysis." });
      return;
    }
    if (busy) return;
    dispatch({ type: "IDENTIFY_STARTED" });
    setBusy(true);
    try {
      const result = await analyzeFoundItem(files.current.front, files.current.back, state.foundLocation);
      if (result.analysis.object_count < 1) { dispatch({ type: "CAPTURE_REJECTED", reason: "noItem" }); return; }
      if (!result.analysis.views_consistent) { dispatch({ type: "DIFFERENT_ITEM" }); return; }
      const explicitKind = [result.analysis.category, result.analysis.generic_name].map((value) => value.trim().toLowerCase());
      if (explicitKind.includes("loose money")) { dispatch({ type: "CAPTURE_REJECTED", reason: "looseMoney" }); return; }
      if (explicitKind.includes("hazardous item") || explicitKind.includes("unsafe item")) { dispatch({ type: "CAPTURE_REJECTED", reason: "hazardousItem" }); return; }
      setAnalysis(result.analysis);
      dispatch({ type: "IDENTIFIED", size: result.analysis.storage_size, review: { name: result.analysis.object_name, summary: result.summary,
        category: result.analysis.category, color: result.analysis.colors.join(", "),
        material: result.analysis.material.join(", "), size: result.analysis.storage_size === "pocket" ? "Pocket-size" : "Medium-size" } });
    } catch (error) {
      if (error instanceof SauliApiError && error.code === "VIEW_MISMATCH") { dispatch({ type: "DIFFERENT_ITEM" }); return; }
      const reason = error instanceof SauliApiError && ({ NO_ITEM_DETECTED: "noItem", HAZARDOUS_ITEM: "hazardousItem", LOOSE_MONEY: "looseMoney" } as const)[error.code as "NO_ITEM_DETECTED" | "HAZARDOUS_ITEM" | "LOOSE_MONEY"];
      if (reason) dispatch({ type: "CAPTURE_REJECTED", reason });
      else dispatch({ type: "IDENTIFY_FAILED", message: error instanceof Error ? error.message : "Analysis failed." });
    } finally { setBusy(false); }
  }

  async function confirmFound() {
    if (!analysis || !files.current.front || !files.current.back || busy || confirmInFlight.current) return;
    if (!state.storageSize) { dispatch({ type: "SET_ERROR", message: "The item needs a storage-size recommendation before confirming. Analyze it again." }); return; }
    confirmInFlight.current = true;
    setBusy(true);
    try {
      // This is advisory; the reservation endpoint remains the final authority.
      let current: AllSlotAvailability | null = null;
      try { current = await requests.refresh(true); } catch { /* Let the backend decide if availability is unreachable. */ }
      if (current && !current[state.storageSize].can_assign) {
        dispatch({ type: "NO_SLOTS", size: state.storageSize });
        return;
      }
      confirmationKey.current ??= crypto.randomUUID();
      const assigned = await confirmAndStoreFoundItem(files.current.front, files.current.back, state.foundLocation, analysis, state.storageSize, confirmationKey.current);
      clearImage("front"); clearImage("back");
      files.current = { front: null, back: null };
      setAnalysis(null);
      setUnlockStatus(assigned.unlock_status);
      setUnlockError(assigned.unlock_error_code ? `Door unlock failed (${assigned.unlock_error_code}).` : null);
      dispatch({ type: "FOUND_CONFIRMED", assignment: assigned });
    } catch (error) {
      if (error instanceof SauliApiError && error.code === "NO_AVAILABLE_STORAGE_SLOT") dispatch({ type: "NO_SLOTS", size: error.requestedSize ?? state.storageSize });
      else dispatch({ type: "SET_ERROR", message: error instanceof SauliApiError && error.code
        ? `${error.message} (${error.code})` : error instanceof Error ? error.message : "The item could not be saved." });
    } finally { confirmInFlight.current = false; setBusy(false); }
  }

  async function saveReview() {
    if (!analysis || busy) return;
    if (!state.correctionNote.trim()) { dispatch({ type: "SAVE_REVIEW" }); return; }
    setBusy(true);
    try {
      const result = await reconcileFoundItemReview(analysis, state.foundLocation, state.correctionNote);
      setAnalysis(result.analysis);
      dispatch({ type: "REVIEW_RECONCILED", size: result.analysis.storage_size, review: { name: result.analysis.object_name, summary: result.summary,
        category: result.analysis.category, color: result.analysis.colors.join(", "),
        material: result.analysis.material.join(", "), size: result.analysis.storage_size === "pocket" ? "Pocket-size" : "Medium-size" } });
    } catch (error) {
      dispatch({ type: "SET_ERROR", message: error instanceof Error ? error.message : "The correction could not be applied." });
    } finally { setBusy(false); }
  }

  async function validatePayload(payload: string) {
    if (retrievalInFlight.current) return;
    retrievalInFlight.current = true;
    setBusy(true);
    dispatch({ type: "QR_CHECK_STARTED" });
    try {
      const retrieval = await validateRetrievalQr(payload);
      clearImage("qr");
      qrFile.current = null;
      setUnlockStatus(retrieval.unlock_status);
      setUnlockError(retrieval.unlock_error_code ? `Door unlock failed (${retrieval.unlock_error_code}).` : null);
      dispatch({ type: "QR_VALID", retrieval });
    } catch (cause) {
      dispatch({ type: "QR_INVALID", message: cause instanceof SauliApiError && cause.code
        ? `${cause.message} (${cause.code})` : cause instanceof Error ? cause.message : "The QR could not be verified.",
        code: cause instanceof SauliApiError ? cause.code : undefined });
    } finally { retrievalInFlight.current = false; setBusy(false); }
  }

  async function validateQr() {
    if (!qrFile.current || retrievalInFlight.current || decodeInFlight.current) return;
    decodeInFlight.current = true;
    setBusy(true);
    const reader = new BrowserQRCodeReader();
    const url = URL.createObjectURL(qrFile.current);
    try {
      const decoded = await reader.decodeFromImageUrl(url);
      await validatePayload(decoded.getText());
    } catch {
      dispatch({ type: "SET_ERROR", message: "No readable QR was found in this image. Try a clear PNG, JPEG, or WebP file." });
    } finally { URL.revokeObjectURL(url); decodeInFlight.current = false; setBusy(false); }
  }

  function tryAnotherQr() {
    clearImage("qr");
    qrFile.current = null;
    dispatch({ type: "TRY_ANOTHER_QR" });
  }

  async function retryUnlock() {
    // An explicit Retry click must not silently return because of a stale GET.
    // The backend/Pi still enforce authorization, replay and door interlocks.
    if (busy || retryInFlight.current || unlockStatus !== "unavailable") return;
    const assignment = state.screen.mode === "found" ? state.assignment : null;
    const retrieval = state.screen.mode === "retrieve" ? state.validatedRetrieval : null;
    if (!assignment && !retrieval) return;
    retryInFlight.current = true;
    setBusy(true);
    setUnlockError(null);
    setHardwareError(null);
    setUnlockStatus("queued");
    setUnlockCommandStatus(null);
    setLastUnlock(null);
    try {
      const result = assignment
        ? await requestFoundUnlock(assignment.item_id)
        : await requestRetrievalUnlock(retrieval!.id);
      if (["pending", "claimed", "acked"].includes(result.status)) {
        setUnlockStatus("queued");
        setUnlockError(null);
        dispatch({ type: "SET_ERROR", message: null });
      } else {
        setUnlockError(`Unlock was not acknowledged (${result.status}).`);
      }
    } catch (cause) {
      setUnlockStatus("unavailable");
      const reason = cause instanceof Error ? cause.message : "The door could not be requested. Please ask staff for help.";
      setUnlockError(cause instanceof SauliApiError && cause.code
        ? `${reason} (${cause.code})` : reason);
      dispatch({ type: "SET_ERROR", message: null });
    } finally { retryInFlight.current = false; setBusy(false); }
  }

  async function simulateRetrieval(event: "completion" | "wrong-item" | "item-returned") {
    const retrieval = state.validatedRetrieval;
    if (!retrieval || busy || retrievalInFlight.current) return;
    retrievalInFlight.current = true;
    setBusy(true);
    try {
      await simulateRetrievalEvent(retrieval.id, retrieval.action_token, event);
      dispatch({ type: event === "completion" ? "CORRECT_ITEM" : event === "wrong-item" ? "WRONG_ITEM" : "WRONG_ITEM_RETURNED" });
      if (event === "completion" && typeof BroadcastChannel !== "undefined") {
        const channel = new BroadcastChannel("sauli-storage-slots");
        channel.postMessage("retrieval-completed"); channel.close();
      }
    } catch (cause) {
      dispatch({ type: "SET_ERROR", message: cause instanceof Error ? cause.message : "The simulation could not be recorded." });
    } finally { retrievalInFlight.current = false; setBusy(false); }
  }

  async function simulateCorrectPlacement() {
    const assignment = state.assignment;
    if (!assignment || busy || placementInFlight.current) return;
    placementInFlight.current = true;
    setBusy(true);
    try {
      const placed = await simulateItemPlacement(assignment.item_id, assignment.slot_code);
      dispatch({ type: "PLACEMENT_SUCCEEDED", assignment: placed });
      if (typeof BroadcastChannel !== "undefined") {
        const channel = new BroadcastChannel("sauli-storage-slots");
        channel.postMessage("placement-updated");
        channel.close();
      }
    } catch (error) {
      dispatch({ type: "SET_ERROR", message: error instanceof Error ? error.message : "Placement could not be recorded." });
    } finally { placementInFlight.current = false; setBusy(false); }
  }

  return {
    state, slots, availableCount, availability, availabilityError, homeCapacity, hardwareOnline, hardwarePhase, hardwareDoor, hardwareError, unlockError, assignedPresent, assignedMovementStatus, expectedPresent, localPhase, locallyCompleted, syncPending, lastUnlock, unlockCommandStatus, unlockStatus, busy, analysis,
    setCaptureLightFault: setLightFault,
    selectFile, reset, retakePhotos, retakeSide, identify, confirmFound, saveReview, validateQr, validatePayload, tryAnotherQr, retryUnlock,
    startFound: () => { if (homeCapacity === "available") dispatch({ type: "START_FOUND" }); },
    startRetrieve: () => dispatch({ type: "START_RETRIEVE" }),
    acceptSide: (side: "front" | "back") => dispatch({ type: "SIDE_ACCEPTED", side }),
    setLocation: (value: string) => dispatch({ type: "LOCATION_CHANGED", value }),
    setCorrectionNote: (value: string) => dispatch({ type: "CORRECTION_NOTE_CHANGED", value }),
    setStorageSize: (size: StorageSize) => dispatch({ type: "SIZE_SELECTED", size }),
    simulateWrongPlacement: () => dispatch({ type: "WRONG_PLACEMENT" }),
    simulatePlacementRemoved: () => dispatch({ type: "WRONG_PLACEMENT_REMOVED" }),
    simulateCorrectPlacement,
    simulateDoorClosed: () => dispatch({ type: "DOOR_CLOSED" }),
    showItemLocation: () => dispatch({ type: "SHOW_ITEM_LOCATION" }),
    simulateWrongItem: () => void simulateRetrieval("wrong-item"),
    simulateItemReturned: () => void simulateRetrieval("item-returned"),
    simulateCorrectItem: () => void simulateRetrieval("completion"),
    requestCancel: () => dispatch({ type: "CANCEL_REQUESTED" }),
    stay: () => dispatch({ type: "CANCEL_STAY" }),
  };
}

type KioskContextValue = ReturnType<typeof useKioskFlow>;
const KioskContext = createContext<KioskContextValue | null>(null);

export function KioskProvider({ children, initialAvailability }: { children: ReactNode; initialAvailability: AllSlotAvailability | null }) {
  const value = useKioskFlow(initialAvailability);
  return <KioskContext.Provider value={value}>{children}</KioskContext.Provider>;
}

export function useKiosk() {
  const value = useContext(KioskContext);
  if (!value) throw new Error("Kiosk components must be inside KioskProvider");
  return value;
}
