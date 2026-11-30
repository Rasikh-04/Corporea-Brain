// Run with: node --test viewer/tests
// The viewer's geometry is held to rule 5 like the pipeline's: patient left must land on view
// +X (screen right when facing the patient), and a cut must keep the side it says it keeps.

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  AXES,
  axisRange,
  cutPlane,
  labelAtRas,
  rasToView,
  sliceImage,
  sliceIndex,
  sliceQuad,
  viewToRas,
} from "../js/volume.js";

// 4 x 3 x 2 voxels at 2 mm from (-4, -2, 0): x -4..2, y -2..2, z 0..2.
const volume = { shape: [4, 3, 2], spacing_mm: 2, origin_ras_mm: [-4, -2, 0] };
const n = 4 * 3 * 2;
const at = (i, j, k) => (i * 3 + j) * 2 + k;

test("RAS to view is the glTF frame in mm, a rotation and not a mirror", () => {
  assert.deepEqual(rasToView([-16, 2.5, 8]), [16, 8, 2.5]); // patient left -> +X
  assert.deepEqual(viewToRas(rasToView([1, 2, 3])), [1, 2, 3]);
  // Columns of the RAS->view matrix: x->(-1,0,0), y->(0,0,1), z->(0,1,0). det = +1.
  const m = [[-1, 0, 0], [0, 0, 1], [0, 1, 0]];
  const det =
    m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) -
    m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
    m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
  assert.equal(det, 1);
});

test("axis end letters follow RAS+: x rises to Right, y to Anterior, z to Superior", () => {
  // Found by the first phantom screenshot: L and R were swapped on the letters and sliders
  // while the anatomy was on the correct side.
  assert.deepEqual(AXES.map((a) => [a.low, a.high]), [["L", "R"], ["P", "A"], ["I", "S"]]);
  // And the letter placed at the high-x end must sit where patient-right geometry lands.
  assert.ok(rasToView([10, 0, 0])[0] < 0, "patient right (+x) is view -X");
});

test("axis ranges and slice indices follow origin and spacing", () => {
  assert.deepEqual(axisRange(volume, 0), [-4, 2]);
  assert.equal(sliceIndex(volume, 0, -4), 0);
  assert.equal(sliceIndex(volume, 0, 0.9), 2);
  assert.equal(sliceIndex(volume, 0, 99), 3);
});

test("cut planes keep the side they claim", () => {
  const keeps = (plane, ras) => {
    const p = rasToView(ras);
    return plane.normal[0] * p[0] + plane.normal[1] * p[1] + plane.normal[2] * p[2] + plane.constant >= 0;
  };
  for (const axis of [0, 1, 2]) {
    const low = [0, 0, 0];
    const high = [0, 0, 0];
    low[axis] = -5;
    high[axis] = 5;
    const plane = cutPlane(axis, 0, false);
    assert.ok(keeps(plane, low) && !keeps(plane, high), `axis ${axis} keeps <= cut`);
    const flipped = cutPlane(axis, 0, true);
    assert.ok(!keeps(flipped, low) && keeps(flipped, high), `axis ${axis} flipped keeps >= cut`);
  }
});

test("slice quad texture corners land on the right voxels", () => {
  // Axial slice (axis 2): texture u runs along i (x), v along j (y).
  const quad = sliceQuad(volume, 2, 0);
  const corner = (n) => viewToRas(Array.from(quad.positions.slice(n * 3, n * 3 + 3)));
  assert.deepEqual(corner(0), [-5, -3, 0]); // uv (0,0): voxel (-0.5, -0.5) edge
  assert.deepEqual(corner(2), [3, 3, 0]); // uv (1,1): voxel (3.5, 2.5) edge
});

test("slice images read the labelled voxel at the right pixel", () => {
  const scan = new Uint8Array(n).fill(100);
  const labels = new Uint8Array(n);
  labels[at(3, 1, 1)] = 7;
  const colours = new Uint8Array(256 * 3);
  colours.set([255, 0, 0], 7 * 3);
  const visible = new Uint8Array(256).fill(1);
  const isFinding = new Uint8Array(256);
  const img = sliceImage(volume, scan, labels, 2, 1, { mode: "cap", colours, visible, isFinding });
  assert.equal(img.width, 4);
  assert.equal(img.height, 3);
  const pixel = (u, v) => Array.from(img.data.slice((v * img.width + u) * 4, (v * img.width + u) * 4 + 4));
  assert.deepEqual(pixel(3, 1), [224, 20, 20, 255]); // 0.8 * colour + 0.2 * grey
  assert.equal(pixel(0, 0)[3], 0); // unlabelled cap pixels are transparent
  visible[7] = 0;
  const hidden = sliceImage(volume, scan, labels, 2, 1, { mode: "scan", colours, visible, isFinding, overlay: 1 });
  assert.equal(hidden.data[(1 * 4 + 3) * 4], 100); // hidden structure shows plain scan
});

test("labelAtRas finds the voxel containing a point", () => {
  const labels = new Uint8Array(n);
  labels[at(3, 1, 1)] = 7;
  assert.equal(labelAtRas(volume, labels, [2.4, 0.3, 1.7]), 7);
  assert.equal(labelAtRas(volume, labels, [50, 0, 0]), 0);
});
