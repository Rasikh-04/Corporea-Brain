#!/usr/bin/env python3
"""Turn a label map into a coloured 3D model (GLB). Step 1, stage 5.

Two modes:

    # The orientation phantom, with the round-trip left/right check run on the output.
    python scripts/labels_to_glb.py --phantom

    # Any label map (for example SynthSeg output) plus a colour table you supply.
    python scripts/labels_to_glb.py --labels build/case/seg.nii.gz --lut build/case/lut.json

    # The guide's demo colouring: everything translucent grey, the listed labels opaque red.
    python scripts/labels_to_glb.py --labels seg.nii.gz --lut lut.json --finding 99

The colour table is a JSON list: ``[{"label": 2, "name": "...", "rgba": [r, g, b, a]}, ...]``
with components in [0, 1]. Names come from the segmentation tool's own documentation; this
script does not invent them (rule 2). Labels in the table but absent from the volume are
recorded in the provenance, not dropped (rule 4).

Output goes under ``build/`` by default, which is git-ignored, and the script refuses to
write anywhere else inside the repository: a model built from a real scan is patient-derived
data (rule 8). A provenance sidecar is written next to the model.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

from corporea_pipeline.mesh import (  # noqa: E402
    FINDING_CONTEXT_RGBA,
    FINDING_LESION_RGBA,
    LabelStyle,
    assert_glb_orientation,
    export_label_map,
)
from corporea_pipeline.phantom import (  # noqa: E402
    BACKGROUND_INTENSITY,
    PHANTOM_MARKERS,
    build_phantom,
)

PHANTOM_STYLES = [
    LabelStyle(BACKGROUND_INTENSITY, "phantom-body", (0.80, 0.80, 0.78, 0.30)),
    LabelStyle(200, "left-block", (0.90, 0.10, 0.10, 1.00)),
    LabelStyle(150, "anterior-wedge", (0.10, 0.70, 0.20, 1.00)),
    LabelStyle(100, "superior-cap", (0.10, 0.30, 0.90, 1.00)),
]


def _load_lut(path: Path) -> list[LabelStyle]:
    entries = json.loads(path.read_text(encoding="utf-8"))
    return [
        LabelStyle(int(e["label"]), str(e["name"]), tuple(float(c) for c in e["rgba"]))  # type: ignore[arg-type]
        for e in entries
    ]


def _safe_output(path: Path) -> Path:
    resolved = path.resolve()
    build = (REPO_ROOT / "build").resolve()
    if resolved.is_relative_to(REPO_ROOT) and not resolved.is_relative_to(build):
        raise SystemExit(
            f"refusing to write {resolved}: inside the repository but outside build/. A model "
            "from a real scan is patient-derived data (rule 8)."
        )
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--phantom", action="store_true", help="export the orientation phantom")
    source.add_argument("--labels", type=Path, help="integer label map, NIfTI")
    parser.add_argument("--lut", type=Path, help="colour table JSON (required with --labels)")
    parser.add_argument(
        "--finding",
        type=int,
        nargs="+",
        default=None,
        help="'by finding' mode: these labels opaque red, every other LUT label translucent",
    )
    parser.add_argument("--out", type=Path, default=None, help="output .glb (default build/)")
    args = parser.parse_args(argv)

    if args.phantom:
        phantom = build_phantom()
        data, affine, styles = phantom.data, phantom.affine, PHANTOM_STYLES
        description, source_bytes = "orientation phantom (generated)", None
        default_out = REPO_ROOT / "build" / "phantom.glb"
    else:
        if args.lut is None:
            parser.error("--lut is required with --labels")
        import nibabel as nib
        import numpy as np

        image = nib.load(str(args.labels))
        if not isinstance(image, nib.Nifti1Image | nib.Nifti2Image):
            parser.error(f"{args.labels} is not a NIfTI image")
        raw = np.asanyarray(image.dataobj)
        if not np.issubdtype(raw.dtype, np.integer):
            rounded = np.rint(raw)
            if not np.array_equal(rounded, raw):
                parser.error(f"{args.labels} holds non-integer values; it is not a label map")
            raw = rounded.astype(np.int32)
        data, affine = raw, image.affine
        styles = _load_lut(args.lut)
        if args.finding:
            lesions = set(args.finding)
            styles = [
                LabelStyle(
                    s.label,
                    s.name,
                    FINDING_LESION_RGBA if s.label in lesions else FINDING_CONTEXT_RGBA,
                )
                for s in styles
            ]
        description = f"label map {args.labels.name}"
        source_bytes = args.labels.read_bytes()
        default_out = REPO_ROOT / "build" / f"{args.labels.name.split('.')[0]}.glb"

    out = _safe_output(args.out or default_out)
    result = export_label_map(
        data, affine, styles, source_description=description, source_bytes=source_bytes
    )

    if args.phantom:
        for check in assert_glb_orientation(result.glb, PHANTOM_MARKERS):
            print(check.describe())

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(result.glb)
    sidecar = out.with_suffix(".provenance.json")
    sidecar.write_text(json.dumps(result.record.as_dict(), indent=2) + "\n", encoding="utf-8")

    for surface in result.record.surfaces:
        print(
            f"{surface.name}: {surface.voxel_count} voxels -> {surface.vertex_count} vertices, "
            f"{surface.enclosed_volume_mm3:.0f} mm3"
        )
    if result.record.labels_absent:
        print(f"labels in the colour table but not in the volume: {result.record.labels_absent}")
    print(f"\nwrote {out} ({len(result.glb) / 1024:.0f} KiB) and {sidecar.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
