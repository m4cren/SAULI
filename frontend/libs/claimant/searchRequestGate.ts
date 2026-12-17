export function runSearchOnce<T>(
  inFlight: Set<string>,
  runId: string,
  request: () => Promise<T>,
): Promise<T> | null {
  if (inFlight.has(runId)) return null;
  inFlight.add(runId);
  try {
    return request().finally(() => inFlight.delete(runId));
  } catch (error) {
    inFlight.delete(runId);
    throw error;
  }
}
