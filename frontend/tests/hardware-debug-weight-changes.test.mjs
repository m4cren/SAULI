import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";

// Transpile this small, pure TS helper to exercise the exact code used by the UI.
const require = createRequire(import.meta.url);
const source = readFileSync(new URL("../app/hardware-debug/_components/weightChanges.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const exports = {};
const module = { exports };
new Function("module", "exports", "require", compiled)(module, exports, require);
const { observeWeightChange } = module.exports;

function sequence(readings, starting, code = "P-01") {
  return readings.reduce((state, [grams, raw]) => observeWeightChange(state, grams, raw, code), starting);
}

test("shows increase after two fresh readings, not the first spike", () => {
  const start = sequence([[0, 1]]);
  const spike = sequence([[120, 2]], start);
  assert.equal(spike.lastDirection, null);
  const confirmed = sequence([[120, 3]], spike);
  assert.equal(confirmed.lastDirection, "increased");
});

test("does not count duplicate poll of the same HX711 sample", () => {
  const start = sequence([[0, 1]]);
  const once = sequence([[120, 2]], start);
  const duplicate = sequence([[120, 2]], once);
  assert.deepEqual(duplicate, once);
  assert.equal(duplicate.lastDirection, null);
});

test("after +120 g placement, returning to zero is a decrease", () => {
  const placed = sequence([[0, 1], [120, 2], [120, 3]]);
  const lifted = sequence([[0, 4], [0, 5]], placed);
  assert.equal(placed.lastDirection, "increased");
  assert.equal(lifted.lastDirection, "decreased");
  assert.equal(lifted.reference, 0);
});

test("pocket tolerates changes below 4 g in both directions", () => {
  const state = sequence([[0, 1], [2, 2], [-2, 3], [3.9, 4], [-3.9, 5]]);
  assert.equal(state.lastDirection, null);
});

test("medium tolerates changes below 8 g but confirms 8 g change", () => {
  const start = sequence([[0, 1], [6, 2], [7.9, 3], [-7.9, 4]], undefined, "M-01");
  assert.equal(start.lastDirection, null);
  const increased = sequence([[8, 5], [8.2, 6]], start, "M-01");
  assert.equal(increased.lastDirection, "increased");
  const decreased = sequence([[-0.1, 7], [-0.2, 8]], increased, "M-01");
  assert.equal(decreased.lastDirection, "decreased");
});

test("starting a new observation after boot does not invent a change", () => {
  const state = sequence([[0, 10]]); // start a fresh reference, including occupied boot tare
  assert.equal(state.lastDirection, null);
});


test("two distinct telemetry frames confirm a stable weight even with identical grams", () => {
  const initial = sequence([[0, 10]]);
  const first = sequence([[4.2, 11]], initial);
  assert.equal(first.lastDirection, null);
  const second = sequence([[4.2, 12]], first);
  assert.equal(second.lastDirection, "increased");
});
