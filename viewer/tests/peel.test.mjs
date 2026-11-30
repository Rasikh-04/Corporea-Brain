import assert from "node:assert/strict";
import { test } from "node:test";
import { activeLayers, layerOpacity, peelableCount, peelState } from "../js/peel.js";

const layers = [
  { index: 0, entries: [9] }, // e.g. a CSF shell, hidden by default
  { index: 1, entries: [1, 2] },
  { index: 2, entries: [3] },
  { index: 3, entries: [4, 5] },
];

test("layers with nothing switched on are skipped", () => {
  const visible = new Uint8Array(16);
  [1, 2, 3, 4, 5].forEach((i) => (visible[i] = 1));
  const active = activeLayers(layers, visible);
  assert.deepEqual(active.map((l) => l.index), [1, 2, 3]);
  assert.equal(peelableCount(active), 2, "the innermost layer is never peeled");
});

test("opacity fades one layer at a time, outermost first", () => {
  assert.equal(layerOpacity(0, 0), 1);
  assert.equal(layerOpacity(0.25, 0), 0.75);
  assert.equal(layerOpacity(0.25, 1), 1, "the next layer stays solid while the outer fades");
  assert.equal(layerOpacity(1, 0), 0);
  assert.equal(layerOpacity(1.5, 1), 0.5);
});

test("the caption state says what is happening", () => {
  const active = layers.slice(1);
  assert.equal(peelState(0, active).kind, "whole");
  assert.deepEqual(peelState(0.4, active), { kind: "fading", removed: 0, fading: 0, amount: 0.4 });
  assert.equal(peelState(1, active).kind, "removed");
  assert.equal(peelState(2, active).removed, 2);
  assert.equal(peelState(9, active).removed, 2, "clamped to what can be peeled");
});
