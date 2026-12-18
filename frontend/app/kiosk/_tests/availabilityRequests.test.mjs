import assert from "node:assert/strict";
import test from "node:test";
import { AvailabilityRequests } from "../_hooks/availabilityRequests.ts";
import { isAllowedKioskAction } from "../../../libs/api/kiosk-actions.ts";

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

test("combined availability is allowed only through the kiosk action proxy", () => {
  assert.equal(isAllowedKioskAction("storage-slots/availability/all"), true);
  assert.equal(isAllowedKioskAction("storage-slots/availability/all/other"), false);
});

test("availability requests coalesce polling and discard hidden-page responses", async () => {
  const first = deferred();
  const second = deferred();
  const queue = [first, second];
  const published = [];
  const requests = new AvailabilityRequests(() => queue.shift().promise,
    (value, failed) => published.push({ value, failed }));
  const one = requests.refresh();
  const joined = requests.refresh();
  requests.invalidate();
  first.resolve({ pocket: { available: 1 } });
  await Promise.all([one, joined]);
  assert.deepEqual(published, []);
  const fresh = requests.refresh(true);
  second.resolve({ pocket: { available: 2 } });
  await fresh;
  assert.deepEqual(published, [{ value: { pocket: { available: 2 } }, failed: false }]);
});

test("confirmation waits for a previous read and makes one fresh read", async () => {
  const first = deferred();
  const second = deferred();
  let calls = 0;
  const requests = new AvailabilityRequests(() => (++calls === 1 ? first : second).promise, () => {});
  const old = requests.refresh();
  const fresh = requests.refresh(true);
  assert.equal(calls, 1);
  first.resolve({ pocket: { available: 1 } });
  await old;
  await Promise.resolve();
  assert.equal(calls, 2);
  second.resolve({ pocket: { available: 0 } });
  assert.equal((await fresh).pocket.available, 0);
});

test("a current connection failure is published and a later read recovers", async () => {
  let calls = 0;
  const published = [];
  const requests = new AvailabilityRequests(() => ++calls === 1
    ? Promise.reject(new Error("offline")) : Promise.resolve({ medium: { available: 1 } }),
  (value, failed) => published.push({ value, failed }));
  await assert.rejects(requests.refresh(), /offline/);
  await requests.refresh();
  assert.deepEqual(published, [{ value: null, failed: true },
    { value: { medium: { available: 1 } }, failed: false }]);
});
