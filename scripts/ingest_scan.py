#!/usr/bin/env python3
"""Read any scan input, say what each series is, and write the usable ones as NIfTI. Stage 0.

    python scripts/ingest_scan.py path/to/dicom-folder
    python scripts/ingest_scan.py study.zip --out build/case-0001
    python scripts/ingest_scan.py scan.nrrd --set-sequence 1=T1

Accepts a DICOM folder or zip, NIfTI (with its BIDS sidecar if present), NRRD or MetaImage.
Every series found is listed with its classification, confidence and the evidence for it, so
the guess is never applied silently. ``--set-sequence N=TYPE`` records a manual correction
for series N, and the output says it was corrected (docs/05, the three classification rules).
Series that are not turned into volumes are listed with the reason.

Output goes under ``build/`` by default, which is git-ignored. Each volume is written as
``series-N.nii.gz`` with a ``series-N.ingest.json`` sidecar holding the classification, the
whitelisted acquisition parameters and the provenance. No identifier from the input header is
written, and the input is recorded by SHA-256, not by path.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "pipeline"))

from corporea_pipeline.classify import Sequence  # noqa: E402
from corporea_pipeline.ingest import IngestError, ingest, write_volume  # noqa: E402


def _corrections(values: list[str]) -> dict[int, Sequence]:
    corrections: dict[int, Sequence] = {}
    for value in values:
        number, _, name = value.partition("=")
        try:
            corrections[int(number)] = Sequence(name.strip().upper())
        except ValueError as error:
            choices = ", ".join(s.value for s in Sequence)
            raise SystemExit(
                f"bad --set-sequence {value!r}: use N=TYPE, TYPE one of {choices}"
            ) from error
    return corrections


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("input", type=Path, help="DICOM folder or zip, NIfTI, NRRD or MHA")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "build" / "ingest")
    parser.add_argument(
        "--set-sequence",
        action="append",
        default=[],
        metavar="N=TYPE",
        help="correct the classification of series N (repeatable)",
    )
    parser.add_argument("--dry-run", action="store_true", help="list series, write nothing")
    args = parser.parse_args(argv)

    out = args.out.resolve()
    if out.is_relative_to(REPO_ROOT) and not out.is_relative_to((REPO_ROOT / "build").resolve()):
        raise SystemExit("refusing to write inside the repository outside build/ (rule 8)")

    try:
        result = ingest(args.input)
    except IngestError as error:
        raise SystemExit(f"cannot ingest: {error}") from error

    corrections = _corrections(args.set_sequence)
    volumes = [
        replace(v, classification=v.classification.corrected(corrections[v.record.series_number]))
        if v.record.series_number in corrections
        else v
        for v in result.volumes
    ]

    for volume in volumes:
        print(volume.describe())
        for line in volume.classification.evidence:
            print(f"    evidence: {line}")
        for gate in volume.record.quality_gates:
            print(f"    check {gate.name}: {'pass' if gate.passed else 'FAIL'} ({gate.detail})")
    for skipped in result.skipped:
        print(skipped.describe())
    if result.unreadable_files:
        print(f"{result.unreadable_files} non-DICOM file(s) ignored")

    unknown = [
        v.record.series_number for v in volumes if v.classification.sequence is Sequence.UNKNOWN
    ]
    if unknown:
        print(
            f"\nseries {unknown} could not be classified from metadata. If you know the type, "
            "rerun with --set-sequence N=TYPE."
        )
    if args.dry_run or not volumes:
        return 0

    for volume in volumes:
        nifti, sidecar = write_volume(volume, out, f"series-{volume.record.series_number}")
        print(f"wrote {nifti.relative_to(out.parent)} and {sidecar.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
