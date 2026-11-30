// Read-only movement hints for hardware debugging. Never used to authorize
// a door, finalize a transaction, or change physical item occupancy.
export type Direction = "increased" | "decreased";

export type WeightObservation = {
  reference: number;
  lastGrams: number;
  lastSampleId: number | null;
  pending: Direction | null;
  confirmations: number;
  lastDirection: Direction | null;
};

// Match the Pi’s category-wide HX711 detection thresholds (grams).
// This read-only indication does not complete deposit/retrieval workflows.
export const POCKET_CHANGE_THRESHOLD_G = 4;
export const MEDIUM_CHANGE_THRESHOLD_G = 8;
export function thresholdForSlot(code: string): number {
  return code.startsWith("P-") ? POCKET_CHANGE_THRESHOLD_G : MEDIUM_CHANGE_THRESHOLD_G;
}
const REQUIRED_READINGS = 2;

export function observeWeightChange(
  previous: WeightObservation | undefined,
  grams: number,
  sampleId: number | null,
  slotCode: string,
): WeightObservation {
  if (!Number.isFinite(grams)) throw new Error("Non-finite weight reading");
  if (!previous) {
    return { reference: grams, lastGrams: grams, lastSampleId: sampleId,
      pending: null, confirmations: 0, lastDirection: null };
  }
  // The API is polled more frequently than the ESP sends telemetry.
  // Do not count the same HX711 sample repeatedly as independent evidence.
  if (sampleId !== null && sampleId === previous.lastSampleId) return previous;
  if (sampleId === null && grams === previous.lastGrams) return previous;

  const difference = grams - previous.reference;
  const threshold = thresholdForSlot(slotCode);
  const direction = difference >= threshold ? "increased"
    : difference <= -threshold ? "decreased" : null;
  if (!direction) {
    return { ...previous, lastGrams: grams, lastSampleId: sampleId,
      pending: null, confirmations: 0 };
  }

  const confirmations = previous.pending === direction ? previous.confirmations + 1 : 1;
  if (confirmations >= REQUIRED_READINGS) {
    return { reference: grams, lastGrams: grams, lastSampleId: sampleId,
      pending: null, confirmations: 0, lastDirection: direction };
  }
  return { ...previous, lastGrams: grams, lastSampleId: sampleId,
    pending: direction, confirmations };
}
