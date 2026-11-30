// Slice geometry and slice images for the display volume. Pure functions, no three.js.
//
// Frames, stated once:
// - RAS+ millimetres: +x patient right, +y anterior, +z superior (the pipeline's frame).
// - View millimetres: the glTF frame scaled to mm. X = -x (patient left), Y = z (up),
//   Z = y (anterior, towards a default camera). Same matrix as gltf.RAS_MM_TO_GLTF, x1000.
//   It is a rotation, not a mirror, which test_volume.mjs checks.
// - Volume: C order [i, j, k], k fastest; voxel (i, j, k) at origin + spacing * (i, j, k),
//   axis-aligned with RAS (case_export.py builds it so).

// RAS+: coordinates increase towards the patient's Right, Anterior and Superior, so the low
// end of x is the patient's Left. (Getting this backwards labels the sides wrongly while the
// anatomy stays put, which is the bug test_volume.mjs pins.)
export const AXES = [
  // `reverse`: drawn right-to-left so the slider matches the default front view, in which
  // the patient's right is on the screen's left.
  { key: "x", name: "Side to side", low: "L", high: "R", plane: "sagittal", reverse: true },
  { key: "y", name: "Back to front", low: "P", high: "A", plane: "coronal" },
  { key: "z", name: "Bottom to top", low: "I", high: "S", plane: "axial" },
];

// RAS unit axis a, expressed in view coordinates.
const AXIS_IN_VIEW = [
  [-1, 0, 0],
  [0, 0, 1],
  [0, 1, 0],
];

export function rasToView([x, y, z]) {
  return [-x, z, y];
}

export function viewToRas([X, Y, Z]) {
  return [-X, Z, Y];
}

export function axisRange(volume, axis) {
  const lo = volume.origin_ras_mm[axis];
  return [lo, lo + volume.spacing_mm * (volume.shape[axis] - 1)];
}

export function sliceIndex(volume, axis, mm) {
  const index = Math.round((mm - volume.origin_ras_mm[axis]) / volume.spacing_mm);
  return Math.min(volume.shape[axis] - 1, Math.max(0, index));
}

function otherAxes(axis) {
  return [0, 1, 2].filter((a) => a !== axis);
}

// A quad covering the whole slice at `mm` along `axis`, with texture coordinates such that
// texel (column u, row v) is voxel u along the first other axis, v along the second.
export function sliceQuad(volume, axis, mm) {
  const [ua, va] = otherAxes(axis);
  const s = volume.spacing_mm;
  const o = volume.origin_ras_mm;
  const corners = [
    [-0.5, -0.5],
    [volume.shape[ua] - 0.5, -0.5],
    [volume.shape[ua] - 0.5, volume.shape[va] - 0.5],
    [-0.5, volume.shape[va] - 0.5],
  ];
  const positions = new Float32Array(12);
  corners.forEach(([cu, cv], n) => {
    const ras = [0, 0, 0];
    ras[axis] = mm;
    ras[ua] = o[ua] + s * cu;
    ras[va] = o[va] + s * cv;
    positions.set(rasToView(ras), n * 3);
  });
  return {
    positions,
    uvs: new Float32Array([0, 0, 1, 0, 1, 1, 0, 1]),
    indices: [0, 1, 2, 0, 2, 3],
  };
}

// RGBA pixels for one slice.
// mode "scan": the grey scan, with visible legend colours blended over it by `overlay`.
// mode "cap":  legend colours only, transparent where there is no visible structure; drawn on
//              a cut face so the cut looks solid.
export function sliceImage(volume, scan, labels, axis, index, options) {
  const [ni, nj, nk] = volume.shape;
  const [ua, va] = otherAxes(axis);
  const width = volume.shape[ua];
  const height = volume.shape[va];
  const stride = [nj * nk, nk, 1];
  const { colours, visible, overlay = 0.5, findingOverlay = 0.85, isFinding } = options;
  const data = new Uint8Array(width * height * 4);
  const base = index * stride[axis];
  for (let v = 0; v < height; v++) {
    for (let u = 0; u < width; u++) {
      const at = base + u * stride[ua] + v * stride[va];
      const label = labels[at];
      const out = (v * width + u) * 4;
      const shown = label !== 0 && visible[label];
      if (options.mode === "cap") {
        if (shown) {
          const grey = scan[at];
          data[out] = Math.round(colours[label * 3] * 0.8 + grey * 0.2);
          data[out + 1] = Math.round(colours[label * 3 + 1] * 0.8 + grey * 0.2);
          data[out + 2] = Math.round(colours[label * 3 + 2] * 0.8 + grey * 0.2);
          data[out + 3] = 255;
        }
        continue;
      }
      const grey = scan[at];
      const a = shown ? (isFinding[label] ? findingOverlay : overlay) : 0;
      data[out] = Math.round(grey * (1 - a) + colours[label * 3] * a);
      data[out + 1] = Math.round(grey * (1 - a) + colours[label * 3 + 1] * a);
      data[out + 2] = Math.round(grey * (1 - a) + colours[label * 3 + 2] * a);
      data[out + 3] = 255;
    }
  }
  return { width, height, data };
}

// The clipping plane that keeps RAS points with coordinate <= mm on `axis` (or >= when
// flipped), as a normal and constant in view coordinates: kept where normal . p + constant >= 0.
export function cutPlane(axis, mm, flipped) {
  const d = AXIS_IN_VIEW[axis];
  return flipped ? { normal: [...d], constant: -mm } : { normal: d.map((c) => -c), constant: mm };
}

export function labelAtRas(volume, labels, ras) {
  const [ni, nj, nk] = volume.shape;
  const idx = ras.map((c, a) => Math.round((c - volume.origin_ras_mm[a]) / volume.spacing_mm));
  if (idx[0] < 0 || idx[1] < 0 || idx[2] < 0 || idx[0] >= ni || idx[1] >= nj || idx[2] >= nk) {
    return 0;
  }
  return labels[(idx[0] * nj + idx[1]) * nk + idx[2]];
}
