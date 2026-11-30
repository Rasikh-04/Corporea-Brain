"""Stage 0: any scan input to one internal ``Volume``, de-identified at the door.

The Step 1 guide, stage 1: "Convert every input into one internal object before anything
else touches it, and decide the modality from metadata, never from a file name." The object
holds the voxel array, an affine to patient millimetres, the modality, cleaned-up metadata,
and a provenance record. Everything downstream only ever sees it.

Inputs accepted: a DICOM folder or ``.zip``; NIfTI (``.nii``, ``.nii.gz``), optionally with
the BIDS JSON sidecar dcm2niix writes; and NRRD or MetaImage (``.nrrd``, ``.nhdr``, ``.mha``,
``.mhd``). Plain images (PNG, JPEG, TIFF) are recognised and reported as 2D only, because
they carry no spatial calibration and "do not fake a volume".

Coordinates
-----------
Every ``Volume.affine`` maps voxel indices to **RAS+ millimetres**, the convention the rest
of the pipeline asserts against. DICOM and ITK (NRRD, MetaImage) are **LPS**: the same
physical point has its x and y negated. The conversion happens in exactly one function,
``_itk_to_ras``, and the phantom round-trip tests push a known-asymmetric volume through each
input path to prove left stays left. Rule 5.

De-identification at the door
-----------------------------
A ``Volume`` keeps a **whitelist** of acquisition parameters (``ACQUISITION_FIELDS``) and
nothing else: no names, IDs, dates, UIDs, institution, free-text descriptions, or input
paths, because a DICOM export path is conventionally named after the patient. Inputs are
identified by SHA-256 only. The series description is read for classification and dropped.
The logger records counts and opaque series numbers, never a value from a header. The PHI
test seeds a synthetic patient into every identifying DICOM field and the directory name,
and asserts none of it reaches the volume, its provenance, the written files or the log.

Defacing is not here. A volume can still contain a face until skull stripping or defacing
runs (stage 2), and ``mesh.py`` must not be fed a whole-head label. That stage needs
SynthStrip, which is not installed on the commit gate.

What is refused, and said so
----------------------------
Nothing is dropped silently (rule 4). Every series that is not turned into a volume comes back
as a ``SkippedSeries`` with its reason: localisers, 2D projections, single slices, 4D series
(repeated slice positions, never flattened), non-uniform or missing slices, gantry tilt
(detected; correction is not implemented yet), and enhanced multi-frame DICOM (not supported
yet). PET SUV conversion is not implemented, so PET intensity is marked as stored units.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

import numpy as np

from . import __version__
from .classify import AcquisitionTags, Classification, Sequence, classify
from .orientation import axis_codes, voxel_sizes_mm

__all__ = [
    "TOOL_NAME",
    "ACQUISITION_FIELDS",
    "InputKind",
    "IngestError",
    "QualityGate",
    "IngestRecord",
    "Volume",
    "SkippedSeries",
    "IngestResult",
    "ingest",
    "write_volume",
]

log = logging.getLogger(__name__)

TOOL_NAME: Final[str] = "corporea_pipeline.ingest"

# The only acquisition parameters a Volume keeps. Each is a property of the scanner run,
# not of the person. Anything not listed here is not carried, whatever it is.
ACQUISITION_FIELDS: Final[tuple[str, ...]] = (
    "Modality",
    "Manufacturer",
    "MagneticFieldStrength",
    "RepetitionTime",
    "EchoTime",
    "InversionTime",
    "FlipAngle",
    "ImageType",
    "ScanningSequence",
    "SequenceVariant",
    "SliceThickness",
)

# A slice gap may differ from the median by this fraction before the series is called
# non-uniform. Loose enough for the rounding in ImagePositionPatient, tight enough that one
# missing slice (a 100% gap) can never pass.
SPACING_TOLERANCE: Final[float] = 0.01
# Degrees between the slice normal and the direction the slices actually advance. Above this
# the series was acquired with gantry tilt and is a sheared volume, not a box.
GANTRY_TILT_TOLERANCE_DEG: Final[float] = 0.5

_NIFTI_SUFFIXES: Final[tuple[str, ...]] = (".nii", ".nii.gz")
_ITK_SUFFIXES: Final[tuple[str, ...]] = (".nrrd", ".nhdr", ".mha", ".mhd")
_IMAGE_2D_SUFFIXES: Final[tuple[str, ...]] = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
_LPS_TO_RAS: Final[np.ndarray] = np.diag([-1.0, -1.0, 1.0, 1.0])


class InputKind(StrEnum):
    DICOM = "dicom"
    NIFTI = "nifti"
    ITK = "itk"
    IMAGE_2D = "image_2d"


class IngestError(ValueError):
    """The input cannot be read at all. Per-series problems are SkippedSeries instead."""


@dataclass(frozen=True)
class QualityGate:
    name: str
    passed: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass(frozen=True)
class IngestRecord:
    """Provenance for one ingested series. Rule 6. Inputs by hash, never by path."""

    tool: str
    tool_version: str
    reader: str
    timestamp_utc: str
    input_kind: InputKind
    series_number: int
    input_sha256: tuple[str, ...]
    file_count: int
    intensity_unit: str
    quality_gates: tuple[QualityGate, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "tool_version": self.tool_version,
            "reader": self.reader,
            "timestamp_utc": self.timestamp_utc,
            "input_kind": self.input_kind.value,
            "series_number": self.series_number,
            "input_sha256": list(self.input_sha256),
            "file_count": self.file_count,
            "intensity_unit": self.intensity_unit,
            "quality_gates": [gate.as_dict() for gate in self.quality_gates],
        }


@dataclass(frozen=True)
class Volume:
    """The one internal object every later stage sees. ``affine`` is RAS+ millimetres."""

    data: np.ndarray
    affine: np.ndarray
    classification: Classification
    acquisition: dict[str, Any]
    record: IngestRecord

    @property
    def orientation_code(self) -> str:
        return "".join(axis_codes(self.affine))

    @property
    def spacing_mm(self) -> tuple[float, float, float]:
        return voxel_sizes_mm(self.affine)

    def describe(self) -> str:
        c = self.classification
        shape = "x".join(str(n) for n in self.data.shape)
        spacing = ", ".join(f"{s:.3g}" for s in self.spacing_mm)
        return (
            f"series {self.record.series_number}: {c.sequence.value} "
            f"(confidence {c.confidence:.2f}, {c.method}), {shape} voxels at ({spacing}) mm, "
            f"{self.orientation_code}, intensity {self.record.intensity_unit}"
        )


@dataclass(frozen=True)
class SkippedSeries:
    """A series that was found and deliberately not turned into a volume, and why."""

    series_number: int
    reason: str
    modality: str | None
    file_count: int
    classification: Classification | None = None

    def describe(self) -> str:
        kind = self.classification.sequence.value if self.classification else "-"
        return (
            f"series {self.series_number} skipped ({self.modality or 'unknown modality'}, "
            f"{kind}, {self.file_count} file(s)): {self.reason}"
        )


@dataclass(frozen=True)
class IngestResult:
    volumes: tuple[Volume, ...]
    skipped: tuple[SkippedSeries, ...]
    unreadable_files: int = 0

    def describe(self) -> str:
        lines = [volume.describe() for volume in self.volumes]
        lines += [skip.describe() for skip in self.skipped]
        if self.unreadable_files:
            lines.append(f"{self.unreadable_files} file(s) were not DICOM and were ignored")
        return "\n".join(lines) if lines else "nothing found"


def ingest(path: Path) -> IngestResult:
    """Read every series at ``path`` into Volumes, and report everything that was not."""
    path = Path(path)
    if not path.exists():
        raise IngestError("input does not exist")
    name = path.name.lower()
    if path.is_dir():
        return _ingest_dicom(sorted(p for p in path.rglob("*") if p.is_file()))
    if name.endswith(".zip"):
        with tempfile.TemporaryDirectory(prefix="corporea-ingest-") as scratch:
            with zipfile.ZipFile(path) as archive:
                _safe_extract(archive, Path(scratch))
            files = sorted(p for p in Path(scratch).rglob("*") if p.is_file())
            return _ingest_dicom(files)
    if name.endswith(_NIFTI_SUFFIXES):
        return _ingest_nifti(path)
    if name.endswith(_ITK_SUFFIXES):
        return _ingest_itk(path)
    if name.endswith(_IMAGE_2D_SUFFIXES):
        return IngestResult(
            volumes=(),
            skipped=(
                SkippedSeries(
                    1,
                    "plain 2D image: no spatial calibration, so no 3D is possible",
                    None,
                    1,
                    Classification(
                        Sequence.PROJECTION_2D, 1.0, "rule", ("file is a plain 2D image",)
                    ),
                ),
            ),
        )
    if name.endswith(".dcm"):
        return _ingest_dicom([path])
    raise IngestError("unrecognised input type; give a DICOM folder or zip, NIfTI, NRRD or MHA")


def write_volume(volume: Volume, out_dir: Path, stem: str) -> tuple[Path, Path]:
    """Write ``<stem>.nii.gz`` and ``<stem>.ingest.json``. The NIfTI header carries no text."""
    import nibabel as nib

    out_dir.mkdir(parents=True, exist_ok=True)
    image = nib.Nifti1Image(np.asarray(volume.data), volume.affine)
    image.header["descrip"] = b""
    image.header["db_name"] = b""
    image.header["aux_file"] = b""
    nifti_path = out_dir / f"{stem}.nii.gz"
    nib.save(image, nifti_path)
    sidecar = out_dir / f"{stem}.ingest.json"
    payload = {
        "classification": volume.classification.as_dict(),
        "acquisition": volume.acquisition,
        "orientation_code": volume.orientation_code,
        "spacing_mm": list(volume.spacing_mm),
        "shape": list(volume.data.shape),
        "provenance": volume.record.as_dict(),
        "output_sha256": hashlib.sha256(nifti_path.read_bytes()).hexdigest(),
    }
    sidecar.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return nifti_path, sidecar


# --- DICOM ---------------------------------------------------------------------------------


@dataclass
class _DicomFile:
    path: Path
    position: np.ndarray | None
    header: Any


@dataclass
class _Series:
    files: list[_DicomFile] = field(default_factory=list)


def _ingest_dicom(paths: list[Path]) -> IngestResult:
    import pydicom
    from pydicom.errors import InvalidDicomError

    groups: dict[str, _Series] = {}
    unreadable = 0
    for path in paths:
        try:
            header = pydicom.dcmread(path, stop_before_pixels=True)
        except (InvalidDicomError, OSError, ValueError):
            unreadable += 1
            continue
        if "Rows" not in header or "Columns" not in header:
            unreadable += 1  # DICOMDIR, structured reports and other non-image objects
            continue
        uid = str(getattr(header, "SeriesInstanceUID", "") or "no-series-uid")
        position = getattr(header, "ImagePositionPatient", None)
        groups.setdefault(uid, _Series()).files.append(
            _DicomFile(
                path,
                np.asarray([float(v) for v in position]) if position is not None else None,
                header,
            )
        )
    log.info("dicom input: %d series, %d unreadable file(s)", len(groups), unreadable)
    if not groups:
        raise IngestError("no DICOM image files found in the input")

    volumes: list[Volume] = []
    skipped: list[SkippedSeries] = []
    # Series are numbered in a deterministic order that does not depend on any identifier:
    # by file count, then by the hash of the first file's bytes.
    ordered = sorted(
        groups.values(), key=lambda s: (-len(s.files), _sha256(min(f.path for f in s.files)))
    )
    for number, series in enumerate(ordered, start=1):
        outcome = _dicom_series(number, series)
        if isinstance(outcome, Volume):
            volumes.append(outcome)
        else:
            skipped.append(outcome)
    return IngestResult(tuple(volumes), tuple(skipped), unreadable)


def _dicom_series(number: int, series: _Series) -> Volume | SkippedSeries:
    first = series.files[0].header
    modality = str(getattr(first, "Modality", "") or "") or None
    tags = _dicom_tags(first)
    classification = classify(tags)
    count = len(series.files)

    def skip(reason: str) -> SkippedSeries:
        log.info("series %d skipped: %s", number, reason)
        return SkippedSeries(number, reason, modality, count, classification)

    image_type = {v.upper() for v in tags.image_type}
    if "LOCALIZER" in image_type:
        return skip("localiser (scout) image, not a diagnostic series")
    if classification.sequence is Sequence.PROJECTION_2D:
        return skip("projection radiograph: displayed as 2D only, no 3D is possible")
    if int(getattr(first, "NumberOfFrames", 1) or 1) > 1:
        return skip("enhanced multi-frame DICOM is not supported yet")
    if count < 2:
        return skip("single slice: not a volume")

    orientation = getattr(first, "ImageOrientationPatient", None)
    if orientation is None or any(f.position is None for f in series.files):
        return skip("ImageOrientationPatient or ImagePositionPatient missing")
    row = np.asarray([float(v) for v in orientation[:3]])
    col = np.asarray([float(v) for v in orientation[3:]])
    normal = np.cross(row, col)
    positions = np.stack([f.position for f in series.files])  # type: ignore[misc]
    along = positions @ normal
    order = np.argsort(along, kind="stable")
    along_sorted = along[order]

    gates: list[QualityGate] = []
    if np.unique(np.round(along_sorted, 3)).size != along_sorted.size:
        return skip("repeated slice positions: a 4D series (time or diffusion), never flattened")
    gaps = np.diff(along_sorted)
    median_gap = float(np.median(gaps))
    worst = float(np.max(np.abs(gaps - median_gap)) / median_gap)
    uniform = worst <= SPACING_TOLERANCE
    gates.append(
        QualityGate(
            "uniform_slice_spacing",
            uniform,
            f"median gap {median_gap:.4g} mm, worst deviation {worst:.2%}",
        )
    )
    if not uniform:
        return skip(f"slice spacing is not uniform (worst deviation {worst:.1%}): missing slices?")

    advance = positions[order[-1]] - positions[order[0]]
    cosine = float(np.dot(advance, normal) / np.linalg.norm(advance))
    tilt = float(np.degrees(np.arccos(min(1.0, abs(cosine)))))
    gates.append(
        QualityGate("gantry_tilt", tilt <= GANTRY_TILT_TOLERANCE_DEG, f"{tilt:.2f} degrees")
    )
    if tilt > GANTRY_TILT_TOLERANCE_DEG:
        return skip(f"gantry tilt of {tilt:.1f} degrees detected; correction not implemented")

    import SimpleITK as sitk

    reader = sitk.ImageSeriesReader()
    reader.SetFileNames([str(series.files[i].path) for i in order])
    image = reader.Execute()
    data, affine = _itk_to_ras(image)

    intensity = {
        "CT": "HU (RescaleSlope and RescaleIntercept applied)",
        "PT": "stored PET units; SUV not computed",
    }.get(modality or "", "arbitrary units")
    gates.append(QualityGate("not_4d", True, "one position per slice"))
    record = IngestRecord(
        tool=TOOL_NAME,
        tool_version=__version__,
        reader=f"SimpleITK {sitk.Version_VersionString()} ImageSeriesReader",
        timestamp_utc=_now(),
        input_kind=InputKind.DICOM,
        series_number=number,
        input_sha256=tuple(sorted(_sha256(f.path) for f in series.files)),
        file_count=count,
        intensity_unit=intensity,
        quality_gates=tuple(gates),
    )
    log.info("series %d read: %d slices", number, count)
    return Volume(data, affine, classification, _whitelist(first), record)


def _dicom_tags(header: Any) -> AcquisitionTags:
    def number(name: str) -> float | None:
        value = getattr(header, name, None)
        try:
            return float(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def values(name: str) -> tuple[str, ...]:
        value = getattr(header, name, None)
        if value is None:
            return ()
        if isinstance(value, str):
            return tuple(v for v in value.split("\\") if v)
        return tuple(str(v) for v in value)

    agent = getattr(header, "ContrastBolusAgent", None)
    return AcquisitionTags(
        modality=str(getattr(header, "Modality", "") or "") or None,
        image_type=values("ImageType"),
        scanning_sequence=values("ScanningSequence"),
        repetition_time_ms=number("RepetitionTime"),
        echo_time_ms=number("EchoTime"),
        inversion_time_ms=number("InversionTime"),
        contrast_agent=bool(str(agent).strip()) if agent is not None else None,
        description=str(getattr(header, "SeriesDescription", "") or "") or None,
    )


def _whitelist(header: Any) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    for name in ACQUISITION_FIELDS:
        value = getattr(header, name, None)
        if value in (None, ""):
            continue
        if isinstance(value, str | int | float):
            kept[name] = value if isinstance(value, int | float) else str(value)
        else:
            try:
                kept[name] = [str(v) for v in value]
            except TypeError:
                kept[name] = str(value)
    return kept


# --- NIfTI and ITK formats -----------------------------------------------------------------


def _ingest_nifti(path: Path) -> IngestResult:
    import nibabel as nib

    image = nib.load(str(path))
    if not isinstance(image, nib.Nifti1Image | nib.Nifti2Image):
        raise IngestError("not a NIfTI image")
    data = np.asanyarray(image.dataobj)
    if data.ndim == 4 and data.shape[3] == 1:
        data = data[..., 0]
    tags, acquisition = _bids_sidecar(path)
    classification = classify(tags)
    if data.ndim != 3:
        reason = f"{data.ndim}D image: 4D series are split explicitly, never flattened"
        return IngestResult((), (SkippedSeries(1, reason, tags.modality, 1, classification),))
    record = _single_file_record(path, InputKind.NIFTI, f"nibabel {nib.__version__}", tags.modality)
    volume = Volume(
        data, np.asarray(image.affine, dtype=np.float64), classification, acquisition, record
    )
    log.info("nifti input read")
    return IngestResult((volume,), ())


def _ingest_itk(path: Path) -> IngestResult:
    import SimpleITK as sitk

    image = sitk.ReadImage(str(path))
    classification = classify(AcquisitionTags())
    if image.GetDimension() != 3 or image.GetNumberOfComponentsPerPixel() != 1:
        reason = (
            f"{image.GetDimension()}D image with {image.GetNumberOfComponentsPerPixel()} "
            "component(s): only scalar 3D volumes are ingested"
        )
        return IngestResult((), (SkippedSeries(1, reason, None, 1, classification),))
    data, affine = _itk_to_ras(image)
    record = _single_file_record(
        path, InputKind.ITK, f"SimpleITK {sitk.Version_VersionString()} ReadImage", None
    )
    log.info("itk-format input read")
    return IngestResult((Volume(data, affine, classification, {}, record),), ())


def _bids_sidecar(path: Path) -> tuple[AcquisitionTags, dict[str, Any]]:
    """Read the BIDS JSON dcm2niix writes beside a NIfTI. Times there are in seconds."""
    name = path.name
    stem = name[: -len(".nii.gz")] if name.endswith(".nii.gz") else name[: -len(".nii")]
    sidecar = path.with_name(f"{stem}.json")
    if not sidecar.exists():
        return AcquisitionTags(), {}
    meta = json.loads(sidecar.read_text(encoding="utf-8"))

    def ms(key: str) -> float | None:
        value = meta.get(key)
        return float(value) * 1000.0 if isinstance(value, int | float) else None

    def listed(key: str) -> tuple[str, ...]:
        value = meta.get(key)
        if isinstance(value, list):
            return tuple(str(v) for v in value)
        return (str(value),) if value else ()

    agent = meta.get("ContrastBolusAgent")
    tags = AcquisitionTags(
        modality=meta.get("Modality"),
        image_type=listed("ImageType"),
        scanning_sequence=listed("ScanningSequence"),
        repetition_time_ms=ms("RepetitionTime"),
        echo_time_ms=ms("EchoTime"),
        inversion_time_ms=ms("InversionTime"),
        contrast_agent=bool(agent) if "ContrastBolusAgent" in meta else None,
        description=meta.get("SeriesDescription"),
    )
    acquisition = {key: meta[key] for key in ACQUISITION_FIELDS if meta.get(key) not in ("", None)}
    return tags, acquisition


def _single_file_record(
    path: Path, kind: InputKind, reader: str, modality: str | None
) -> IngestRecord:
    return IngestRecord(
        tool=TOOL_NAME,
        tool_version=__version__,
        reader=reader,
        timestamp_utc=_now(),
        input_kind=kind,
        series_number=1,
        input_sha256=(_sha256(path),),
        file_count=1,
        intensity_unit="HU" if (modality or "").upper() == "CT" else "as stored",
        quality_gates=(
            QualityGate("slice_checks", True, "not applicable: input is already a volume"),
        ),
    )


# --- Shared --------------------------------------------------------------------------------


def _itk_to_ras(image: Any) -> tuple[np.ndarray, np.ndarray]:
    """A SimpleITK image to (array indexed i, j, k, RAS+ affine). The one LPS crossing.

    ``GetArrayFromImage`` returns axes in (k, j, i) order, so it is transposed back to the
    ITK index order the direction matrix describes. The ITK affine maps that index to LPS
    millimetres; negating its first two rows gives RAS.
    """
    import SimpleITK as sitk

    data = np.ascontiguousarray(sitk.GetArrayFromImage(image).transpose(2, 1, 0))
    direction = np.asarray(image.GetDirection(), dtype=np.float64).reshape(3, 3)
    lps = np.eye(4)
    lps[:3, :3] = direction * np.asarray(image.GetSpacing(), dtype=np.float64)
    lps[:3, 3] = np.asarray(image.GetOrigin(), dtype=np.float64)
    return data, _LPS_TO_RAS @ lps


def _safe_extract(archive: zipfile.ZipFile, target: Path) -> None:
    """Extract a zip, refusing members that would land outside ``target``."""
    root = target.resolve()
    for member in archive.infolist():
        destination = (root / member.filename).resolve()
        if not destination.is_relative_to(root):
            raise IngestError("zip member points outside the extraction folder; refusing")
    archive.extractall(root)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
