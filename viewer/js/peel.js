// Layer-by-layer peeling. Pure functions, no three.js.
//
// The layers come from the case file (case_export.py computes them from the patient's own
// segmentation: layer 0 is what makes up the outside, and so on inwards). The viewer only
// decides how the slider maps onto them: a layer with nothing currently switched on is
// skipped, and the innermost layer is never peeled, so there is always something to see.

// Layers that contain at least one entry currently switched on, outermost first.
export function activeLayers(peelLayers, visible) {
  return peelLayers.filter((layer) => layer.entries.some((index) => visible[index]));
}

// How many layers the slider can peel away: all but the innermost active one.
export function peelableCount(active) {
  return Math.max(0, active.length - 1);
}

// Opacity of the layer at position `position` (0 = outermost active) for slider value `p`.
// p = 0 shows everything; p = 1 has removed layer 0; between, layer 0 fades out.
export function layerOpacity(p, position) {
  return Math.min(1, Math.max(0, 1 - (p - position)));
}

// What the slider is doing at value p, for the caption under it.
export function peelState(p, active) {
  const count = peelableCount(active);
  const clamped = Math.min(Math.max(p, 0), count);
  if (count === 0 || clamped < 0.001) return { kind: "whole", removed: 0, fading: null, amount: 0 };
  const nearest = Math.round(clamped);
  if (Math.abs(clamped - nearest) < 0.001) {
    return { kind: "removed", removed: nearest, fading: null, amount: 1 };
  }
  const position = Math.floor(clamped);
  return { kind: "fading", removed: position, fading: position, amount: clamped - position };
}
