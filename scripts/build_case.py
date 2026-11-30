#!/usr/bin/env python3
"""Build one viewer case file from a patient's own scan. Step 1, end to end.

    # The orientation phantom, with the left/right check run on the exported file.
    python scripts/build_case.py --phantom

    # Any MRI or CT: skull strip, crop, SynthSeg regions, one .glb for the viewer.
    python scripts/build_case.py scan.nii.gz --modality MR \\
        --work build/case-a --out build/case-a.glb

    # With a dataset's expert lesion outline added as a finding.
    python scripts/build_case.py ct_scans/049.nii --modality CT --dataset ct-ich \\
        --finding-mask masks/049.nii --work D:/fyp-data/work/049 --out D:/fyp-data/cases/049.glb

What runs: stage 0 ingest; SynthStrip; crop to the brain mask; SynthSeg ``--robust`` (with
``--ct`` for CT); then ``case_export.build_case``. FreeSurfer runs in WSL on Windows. Region
names and colours come from the installed FreeSurfer's ``FreeSurferColorLUT.txt``; finding
names from ``findings.DATASET_FINDINGS``, with their sources (rule 2).

Where output may go (rule 8): inside the repository only under ``build/``, which is
git-ignored. A case from a restricted dataset (``--dataset``) is also refused inside a
OneDrive folder, because a cloud-synced copy is a shared copy and the dataset terms forbid
sharing. Use a local folder such as ``C:/Users/<you>/fyp-data``.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

import numpy as np  # noqa: E402
from corporea_pipeline.case_export import (  # noqa: E402
    DisplayWindow,
    FindingInput,
    RegionInput,
    assert_case_orientation,
    build_case,
    file_sha256,
)
from corporea_pipeline.classify import Sequence  # noqa: E402
from corporea_pipeline.findings import categories_for  # noqa: E402
from corporea_pipeline.freesurfer import FreeSurfer, crop_to_mask  # noqa: E402
from corporea_pipeline.freesurfer_lut import parse_lut  # noqa: E402
from corporea_pipeline.ingest import ingest  # noqa: E402
from corporea_pipeline.phantom import PHANTOM_MARKERS, build_phantom  # noqa: E402

# Display windows a dataset documents for itself. Anything else uses a percentile window.
DATASET_WINDOWS: dict[str, tuple[float, float, str]] = {
    "ct-ich": (40.0, 120.0, "CT-ICH v1.3.1 Read_me.txt: brain window (level=40, width=120)"),
}

CT_REGION_CAVEAT = (
    "Brain regions on CT are approximate: SynthSeg is less accurate on CT than on MRI (Step 1 "
    "guide, 2026-10-20; ADR-011)."
)
DATASET_OUTLINE_CAVEAT = (
    "The finding outline is the dataset's own expert annotation, not produced by this software."
)
MR_SEQUENCES = {
    Sequence.T1,
    Sequence.T1CE,
    Sequence.T2,
    Sequence.FLAIR,
    Sequence.DWI,
    Sequence.ADC,
    Sequence.SWI,
}


def _safe_output(path: Path, restricted: bool) -> Path:
    resolved = path.resolve()
    build = (REPO_ROOT / "build").resolve()
    if resolved.is_relative_to(REPO_ROOT) and not resolved.is_relative_to(build):
        raise SystemExit(f"refusing to write {resolved}: inside the repository but outside build/")
    if restricted and any(part.lower().startswith("onedrive") for part in resolved.parts):
        raise SystemExit(
            f"refusing to write {resolved}: a restricted-dataset case in a cloud-synced folder "
            "is a shared copy. Write it to a local folder instead."
        )
    return resolved


def _load(path: Path, series: int) -> tuple[np.ndarray, np.ndarray, Sequence, str]:
    result = ingest(path)
    if not result.volumes:
        raise SystemExit(f"no usable volume in {path}:\n{result.describe()}")
    for volume in result.volumes:
        if volume.record.series_number == series or len(result.volumes) == 1:
            digest = volume.record.input_sha256[0] if volume.record.input_sha256 else ""
            return np.asarray(volume.data), volume.affine, volume.classification.sequence, digest
    raise SystemExit(f"series {series} not found:\n{result.describe()}")


def _save_nifti(data: np.ndarray, affine: np.ndarray, path: Path) -> None:
    import nibabel as nib

    image = nib.Nifti1Image(data, affine)
    image.header["descrip"] = b""
    nib.save(image, path)


def _load_nifti(path: Path) -> tuple[np.ndarray, np.ndarray]:
    import nibabel as nib

    image = nib.load(str(path))
    return np.asanyarray(image.dataobj), np.asarray(image.affine)  # type: ignore[attr-defined]


def _qc(path: Path) -> dict[str, float]:
    rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
    if len(rows) < 2:
        return {}
    return {name: float(value) for name, value in zip(rows[0][1:], rows[1][1:], strict=False)}


def _phantom(out: Path) -> int:
    phantom = build_phantom()
    lut_text = "\n".join(
        ["30 phantom-body 200 200 195 0"]
        + [
            f"{m.intensity} {m.label} {r} {g} {b} 0"
            for m, (r, g, b) in zip(
                PHANTOM_MARKERS, ((230, 25, 45), (60, 180, 75), (0, 130, 200)), strict=True
            )
        ]
    )
    case = build_case(
        np.asarray(phantom.data),
        phantom.affine,
        case_id="phantom",
        modality="synthetic",
        regions=RegionInput(
            labels=np.asarray(phantom.data).astype(np.int32),
            affine=phantom.affine,
            lut=parse_lut(lut_text, source="generated phantom table"),
            tool="corporea_pipeline.phantom (generated)",
        ),
        smoothing_sigma_mm=0.0,
        caveats=["Synthetic orientation phantom, not anatomy."],
    )
    assert_case_orientation(case.glb, PHANTOM_MARKERS)
    print("orientation: every marker on its expected side, in the meshes and the scan volume")
    return _write(case.glb, case.manifest, out)


def _write(glb: bytes, manifest: dict[str, Any], out: Path) -> int:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(glb)
    sidecar = out.with_suffix(".manifest.json")
    sidecar.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(glb) / 1e6:.1f} MB) and {sidecar.name}")
    for entry in manifest["legend"]:
        extra = f", {entry['components']} separate area(s)" if entry["components"] else ""
        print(f"  {entry['group']:8} {entry['name']}: {entry['volume_ml']:.2f} mL{extra}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("scan", type=Path, nargs="?", help="DICOM folder or zip, NIfTI, NRRD, MHA")
    parser.add_argument("--phantom", action="store_true", help="build the orientation phantom case")
    parser.add_argument("--series", type=int, default=1, help="series number, for DICOM studies")
    parser.add_argument("--modality", choices=["CT", "MR"], help="required if ingest cannot tell")
    parser.add_argument("--dataset", help="registry key for the finding mask, e.g. ct-ich")
    parser.add_argument("--finding-mask", type=Path, help="lesion mask to add as findings")
    parser.add_argument("--window", help="display window LEVEL,WIDTH (needs --window-source)")
    parser.add_argument("--window-source", help="where that window comes from")
    parser.add_argument("--work", type=Path, help="folder for intermediate files")
    parser.add_argument("--out", type=Path, help="output .glb")
    parser.add_argument("--case-id", help="display id; default is a hash prefix, never a name")
    parser.add_argument("--freesurfer-home", default="/usr/local/freesurfer/8.2.0")
    parser.add_argument(
        "--reuse-work",
        action="store_true",
        help="skip SynthStrip and SynthSeg if the work folder has them for this scan",
    )
    args = parser.parse_args(argv)

    if args.phantom:
        return _phantom(_safe_output(args.out or REPO_ROOT / "build" / "phantom-case.glb", False))
    if args.scan is None or args.work is None or args.out is None:
        parser.error("give a scan, --work and --out (or --phantom)")
    if bool(args.dataset) != bool(args.finding_mask):
        parser.error("--dataset and --finding-mask go together")
    restricted = bool(args.dataset)
    out = _safe_output(args.out, restricted)
    work = _safe_output(args.work, restricted)
    work.mkdir(parents=True, exist_ok=True)

    scan, affine, sequence, scan_sha = _load(args.scan, args.series)
    modality = args.modality or (
        "CT" if sequence is Sequence.CT else "MR" if sequence in MR_SEQUENCES else None
    )
    if modality is None:
        parser.error(f"ingest classified the scan as {sequence.value}; pass --modality CT or MR")

    fs = FreeSurfer(home=args.freesurfer_home)
    stamp = fs.build_stamp()
    print(f"FreeSurfer: {stamp}")
    done = (work / "synthseg.nii.gz").exists() and (work / "scan.sha256").exists()
    if args.reuse_work and done and (work / "scan.sha256").read_text().strip() == scan_sha:
        print("reusing SynthStrip and SynthSeg output from the work folder (same scan hash)")
    else:
        _save_nifti(scan, affine, work / "scan.nii.gz")
        print("skull strip (SynthStrip)...")
        fs.synthstrip(work / "scan.nii.gz", work / "stripped.nii.gz", work / "brainmask.nii.gz")
        stripped, stripped_affine = _load_nifti(work / "stripped.nii.gz")
        mask, _ = _load_nifti(work / "brainmask.nii.gz")
        cropped, cropped_affine = crop_to_mask(stripped, stripped_affine, mask)
        _save_nifti(cropped, cropped_affine, work / "cropped.nii.gz")
        print(f"crop {stripped.shape} -> {cropped.shape}; brain regions (SynthSeg robust)...")
        fs.synthseg(
            work / "cropped.nii.gz",
            work / "synthseg.nii.gz",
            qc=work / "qc.csv",
            volumes=work / "volumes.csv",
            ct=modality == "CT",
        )
        (work / "scan.sha256").write_text(scan_sha + "\n")
    seg, seg_affine = _load_nifti(work / "synthseg.nii.gz")
    lut_path = f"{args.freesurfer_home}/FreeSurferColorLUT.txt"
    lut = parse_lut(fs.read_text(lut_path), source=f"{lut_path} ({stamp})")
    qc = _qc(work / "qc.csv")

    findings = []
    hashes = {"scan": scan_sha}
    caveats = [CT_REGION_CAVEAT] if modality == "CT" else []
    if args.finding_mask:
        mask_data, mask_affine, _, mask_sha = _load(args.finding_mask, 1)
        # Round, never truncate: CT-ICH stores its outline so it reads back as 254.99999994,
        # and int() of that is 254, a value the dataset never meant (found 2026-11-30).
        mask_int = np.rint(mask_data)
        if float(np.max(np.abs(mask_int - mask_data))) > 1e-3:
            raise SystemExit(f"{args.finding_mask} holds non-integer values; not a label mask")
        mask_int = mask_int.astype(np.int32)
        values = {int(v) for v in np.unique(mask_int)}
        findings.append(
            FindingInput(
                mask=mask_int,
                affine=mask_affine,
                categories=categories_for(args.dataset, values),
                source_description=f"{args.dataset} mask, sha256 {mask_sha[:12]}",
            )
        )
        hashes["finding_mask"] = mask_sha
        caveats.append(DATASET_OUTLINE_CAVEAT)

    window = None
    if args.window:
        if not args.window_source:
            parser.error("--window needs --window-source saying where the values come from")
        level, width = (float(v) for v in args.window.split(","))
        window = DisplayWindow(
            level - width / 2,
            level + width / 2,
            f"level {level:g}, width {width:g}: {args.window_source}",
        )
    elif args.dataset in DATASET_WINDOWS:
        level, width, source = DATASET_WINDOWS[args.dataset]
        window = DisplayWindow(level - width / 2, level + width / 2, source)

    case = build_case(
        scan,
        affine,
        case_id=args.case_id or scan_sha[:12],
        modality=modality,
        regions=RegionInput(
            labels=np.rint(seg).astype(np.int32),
            affine=seg_affine,
            lut=lut,
            tool=f"mri_synthseg --robust{' --ct' if modality == 'CT' else ''}, {stamp}",
            qc=qc,
        ),
        findings=findings,
        window=window,
        caveats=caveats,
        input_sha256=hashes,
    )
    print(f"SynthSeg QC scores: {qc}")
    print(f"case file sha256 {file_sha256(case.glb)[:12]}")
    return _write(case.glb, case.manifest, out)


if __name__ == "__main__":
    raise SystemExit(main())
