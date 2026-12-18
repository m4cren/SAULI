/** One availability read at a time; obsolete reads never replace newer UI state. */
export class AvailabilityRequests<T> {
  private inFlight: Promise<T> | null = null;
  private generation = 0;
  private readonly fetchValue: () => Promise<T>;
  private readonly publish: (value: T | null, failed: boolean) => void;

  constructor(fetchValue: () => Promise<T>, publish: (value: T | null, failed: boolean) => void) {
    this.fetchValue = fetchValue;
    this.publish = publish;
  }

  invalidate() { this.generation++; }

  async refresh(fresh = false): Promise<T> {
    if (this.inFlight) {
      if (!fresh) return this.inFlight;
      try { await this.inFlight; } catch { /* A fresh read still follows. */ }
      if (this.inFlight) return this.inFlight;
    }
    const generation = ++this.generation;
    const request = this.fetchValue();
    this.inFlight = request;
    try {
      const result = await request;
      if (generation === this.generation) this.publish(result, false);
      return result;
    } catch (error) {
      if (generation === this.generation) this.publish(null, true);
      throw error;
    } finally {
      if (this.inFlight === request) this.inFlight = null;
    }
  }
}
