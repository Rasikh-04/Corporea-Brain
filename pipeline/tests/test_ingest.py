"""Stage 0 ingest: every input path lands in RAS+ with left still on the left, and no PHI.

No scan files are committed (rule 8), so DICOM series are written here at test time from the
orientation phantom. The phantom is RAS+; DICOM is LPS, so each slice's ImagePositionPatient
is the phantom's world point with x and y negated, and the in-plane direction cosines are the
phantom's i and j axes in LPS:

    row direction (column index increases) = +i = RAS (1, 0, 0) = LPS (-1, 0, 0)
    column direction (row index increases) = +j = RAS (0, 1, 0) = LPS (0, -1, 0)
    slice normal = row x column = LPS (0, 0, 1), superior, and slices advance along +k.

If the reader's LPS-to-RAS crossing were wrong, the left-block would come back on the right.
"""

from __future__ import annotations

import json
import logging
import zipfile
from datetime import date
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
import SimpleITK as sitk
from corporea_pipeline.classify import Sequence
from corporea_pipeline.ingest import IngestError, ingest, write_volume
from corporea_pipeline.orientation import assert_no_flip
from corporea_pipeline.phantom import build_phantom, orientation_report
from corporea_pipeline.phi import SEEDED_STUDY, assert_no_phi
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

MR_STORAGE = "1.2.840.10008.5.1.4.1.1.4"
CT_STORAGE = "1.2.840.10008.5.1.4.1.1.2"


def write_series(
    folder: Path,
    volume: np.ndarray,
    affine_ras: np.ndarray,
    *,
    modality: str = "MR",
    extra: dict[str, object] | None = None,
    slopes: tuple[float, float] | None = None,
    positions: list[int] | None = None,
    reverse_names: bool = False,
    image_type: str = "ORIGINAL\\PRIMARY\\AXIAL",
) -> list[Path]:
    """Write ``volume`` (indexed i, j, k) as one DICOM file per k slice."""
    folder.mkdir(parents=True, exist_ok=True)
    study_uid, series_uid = generate_uid(), generate_uid()
    spacing_i, spacing_j, spacing_k = np.linalg.norm(affine_ras[:3, :3], axis=0)
    ks = positions if positions is not None else list(range(volume.shape[2]))
    paths = []
    for n, k in enumerate(ks):
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = CT_STORAGE if modality == "CT" else MR_STORAGE
        meta.MediaStorageSOPInstanceUID = generate_uid()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        name = f"slice_{(len(ks) - n) if reverse_names else n:04d}.dcm"
        ds = FileDataset(str(folder / name), {}, file_meta=meta, preamble=b"\0" * 128)
        ds.SOPClassUID = meta.MediaStorageSOPClassUID
        ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
        ds.Modality = modality
        ds.ImageType = image_type
        ds.InstanceNumber = n + 1
        world = affine_ras @ np.array([0.0, 0.0, float(k), 1.0])
        ds.ImagePositionPatient = [f"{-world[0]:.4f}", f"{-world[1]:.4f}", f"{world[2]:.4f}"]
        ds.ImageOrientationPatient = ["-1", "0", "0", "0", "-1", "0"]
        ds.PixelSpacing = [f"{spacing_j:g}", f"{spacing_i:g}"]
        ds.SliceThickness = f"{spacing_k:g}"
        pixels = np.ascontiguousarray(volume[:, :, k].T)
        if slopes is not None:
            ds.RescaleSlope, ds.RescaleIntercept = f"{slopes[0]:g}", f"{slopes[1]:g}"
            ds.RescaleType = "HU"
        ds.Rows, ds.Columns = pixels.shape
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
        ds.PixelRepresentation = 0
        ds.PixelData = pixels.astype(np.uint16).tobytes()
        for key, value in (extra or {}).items():
            setattr(ds, key, value)
        ds.save_as(folder / name, enforce_file_format=True)
        paths.append(folder / name)
    return paths


def phantom_series(folder: Path, **kwargs: object) -> list[Path]:
    phantom = build_phantom()
    return write_series(folder, np.asarray(phantom.data), phantom.affine, **kwargs)  # type: ignore[arg-type]


T1_TAGS = {"RepetitionTime": "500", "EchoTime": "15"}


# --- Orientation through every input path -------------------------------------------------


@pytest.mark.orientation
@pytest.mark.parametrize("reverse_names", [False, True])
def test_dicom_folder_keeps_left_on_the_left(tmp_path: Path, reverse_names: bool) -> None:
    """File names in reverse slice order must not matter: slices sort by position."""
    phantom_series(tmp_path / "series", extra=T1_TAGS, reverse_names=reverse_names)
    result = ingest(tmp_path / "series")
    assert len(result.volumes) == 1 and not result.skipped
    volume = result.volumes[0]
    assert_no_flip(orientation_report(volume.data, volume.affine))
    assert volume.data.shape == (64, 56, 48)
    np.testing.assert_allclose(volume.spacing_mm, (1.0, 1.25, 2.0), atol=1e-4)


@pytest.mark.orientation
def test_dicom_zip_keeps_left_on_the_left(tmp_path: Path) -> None:
    files = phantom_series(tmp_path / "series", extra=T1_TAGS)
    archive = tmp_path / "study.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        for path in files:
            handle.write(path, f"export/{path.name}")
    volume = ingest(archive).volumes[0]
    assert_no_flip(orientation_report(volume.data, volume.affine))


@pytest.mark.orientation
def test_nifti_keeps_left_on_the_left(tmp_path: Path) -> None:
    phantom = build_phantom()
    nib.save(phantom.to_nifti(), tmp_path / "scan.nii.gz")
    volume = ingest(tmp_path / "scan.nii.gz").volumes[0]
    assert_no_flip(orientation_report(volume.data, volume.affine))


@pytest.mark.orientation
@pytest.mark.parametrize("suffix", [".nrrd", ".mha"])
def test_itk_formats_keep_left_on_the_left(tmp_path: Path, suffix: str) -> None:
    """Written through SimpleITK's own NIfTI reader, then saved as NRRD/MHA (LPS on disk)."""
    phantom = build_phantom()
    nib.save(phantom.to_nifti(), tmp_path / "scan.nii.gz")
    sitk.WriteImage(sitk.ReadImage(str(tmp_path / "scan.nii.gz")), str(tmp_path / f"scan{suffix}"))
    volume = ingest(tmp_path / f"scan{suffix}").volumes[0]
    assert_no_flip(orientation_report(volume.data, volume.affine))
    np.testing.assert_allclose(volume.affine, phantom.affine, atol=1e-6)


@pytest.mark.orientation
def test_dicom_affine_matches_an_independent_conversion(tmp_path: Path) -> None:
    """SimpleITK's own NIfTI writer does its own LPS-to-RAS conversion. Ours must agree."""
    phantom_series(tmp_path / "series", extra=T1_TAGS)
    volume = ingest(tmp_path / "series").volumes[0]
    reader = sitk.ImageSeriesReader()
    reader.SetFileNames(reader.GetGDCMSeriesFileNames(str(tmp_path / "series")))
    sitk.WriteImage(reader.Execute(), str(tmp_path / "independent.nii.gz"))
    independent = nib.load(str(tmp_path / "independent.nii.gz"))
    np.testing.assert_allclose(volume.affine, independent.affine, atol=1e-4)  # type: ignore[attr-defined]


# --- Values, classification, quality gates ------------------------------------------------


def test_ct_comes_out_in_hounsfield_units(tmp_path: Path) -> None:
    """Stored 1024 with intercept -1024 is 0 HU (water). Hand-computed, not recorded."""
    volume = np.full((8, 8, 4), 1024, dtype=np.uint16)
    volume[2:4, 2:4, :] = 1424  # 1424 - 1024 = 400 HU
    affine = np.diag([1.0, 1.0, 2.0, 1.0])
    write_series(tmp_path / "ct", volume, affine, modality="CT", slopes=(1.0, -1024.0))
    result = ingest(tmp_path / "ct").volumes[0]
    assert result.classification.sequence is Sequence.CT
    assert result.record.intensity_unit.startswith("HU")
    assert float(result.data.min()) == 0.0 and float(result.data.max()) == 400.0


def test_mr_series_is_classified_from_its_tags(tmp_path: Path) -> None:
    phantom_series(tmp_path / "s", extra={**T1_TAGS, "SeriesDescription": "AX T1"})
    classification = ingest(tmp_path / "s").volumes[0].classification
    assert classification.sequence is Sequence.T1 and classification.confidence == 0.9


def test_localiser_is_reported_not_dropped(tmp_path: Path) -> None:
    phantom_series(tmp_path / "s", image_type="ORIGINAL\\PRIMARY\\LOCALIZER", extra=T1_TAGS)
    result = ingest(tmp_path / "s")
    assert not result.volumes
    assert "localiser" in result.skipped[0].reason


def test_missing_slice_is_caught(tmp_path: Path) -> None:
    phantom = build_phantom()
    ks = [k for k in range(48) if k != 20]
    write_series(tmp_path / "s", np.asarray(phantom.data), phantom.affine, positions=ks)
    result = ingest(tmp_path / "s")
    assert not result.volumes and "not uniform" in result.skipped[0].reason


def test_repeated_positions_are_4d_and_never_flattened(tmp_path: Path) -> None:
    phantom = build_phantom()
    write_series(
        tmp_path / "s", np.asarray(phantom.data), phantom.affine, positions=[*range(48)] * 2
    )
    result = ingest(tmp_path / "s")
    assert not result.volumes and "4D" in result.skipped[0].reason


def test_projection_radiograph_is_2d_only(tmp_path: Path) -> None:
    phantom_series(tmp_path / "s", modality="CR")
    result = ingest(tmp_path / "s")
    assert not result.volumes
    assert result.skipped[0].classification is not None
    assert result.skipped[0].classification.sequence is Sequence.PROJECTION_2D


def test_plain_image_is_2d_only(tmp_path: Path) -> None:
    (tmp_path / "xray.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    result = ingest(tmp_path / "xray.png")
    assert not result.volumes and "2D" in result.skipped[0].reason


def test_two_series_in_one_folder_are_both_found(tmp_path: Path) -> None:
    phantom_series(tmp_path / "study" / "a", extra=T1_TAGS)
    phantom_series(tmp_path / "study" / "b", extra={"RepetitionTime": "4000", "EchoTime": "100"})
    (tmp_path / "study" / "notes.txt").write_text("not dicom")
    result = ingest(tmp_path / "study")
    assert sorted(v.classification.sequence.value for v in result.volumes) == ["T1", "T2"]
    assert result.unreadable_files == 1


def test_bids_sidecar_times_are_seconds(tmp_path: Path) -> None:
    phantom = build_phantom()
    nib.save(phantom.to_nifti(), tmp_path / "sub-01_FLAIR.nii.gz")
    (tmp_path / "sub-01_FLAIR.json").write_text(
        json.dumps(
            {"Modality": "MR", "RepetitionTime": 9.0, "EchoTime": 0.12, "InversionTime": 2.5}
        )
    )
    volume = ingest(tmp_path / "sub-01_FLAIR.nii.gz").volumes[0]
    assert volume.classification.sequence is Sequence.FLAIR


def test_nothing_readable_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_text("hello")
    with pytest.raises(IngestError):
        ingest(tmp_path)


def test_zip_slip_is_refused(tmp_path: Path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("../../outside.dcm", b"x")
    with pytest.raises(IngestError, match="outside"):
        ingest(archive)


# --- PHI ----------------------------------------------------------------------------------


@pytest.mark.phi
def test_no_seeded_identifier_survives_ingest(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Every identifying DICOM field and the export folder name carry the synthetic patient."""
    s = SEEDED_STUDY
    folder = tmp_path / "VASQUEZ-FERRAND_19740302" / "study-1" / "series-3"
    phantom_series(
        folder,
        extra={
            **T1_TAGS,
            "PatientName": s.patient_name_dicom,
            "PatientID": s.mrn,
            "PatientBirthDate": s.birth_date.strftime("%Y%m%d"),
            "PatientAddress": s.address,
            "PatientTelephoneNumbers": s.phone,
            "PatientMotherBirthName": s.mother_family_name,
            "InstitutionName": s.facility,
            "StudyDescription": s.study_description,
            "SeriesDescription": s.series_description,
            "StudyDate": date(2026, 1, 15).strftime("%Y%m%d"),
            "Manufacturer": "SIEMENS",
        },
    )
    caplog.set_level(logging.DEBUG)
    result = ingest(tmp_path / "VASQUEZ-FERRAND_19740302")
    volume = result.volumes[0]
    assert volume.classification.sequence is Sequence.T1CE  # "POST" in the description
    nifti, sidecar = write_volume(volume, tmp_path / "out", "case-0001")

    assert_no_phi(json.dumps(volume.acquisition), source="acquisition whitelist")
    assert_no_phi(json.dumps(volume.record.as_dict()), source="provenance")
    assert_no_phi(json.dumps(volume.classification.as_dict()), source="classification")
    assert_no_phi(result.describe(), source="ingest summary")
    assert_no_phi(sidecar.read_text(encoding="utf-8"), source="sidecar")
    assert_no_phi(bytes(nib.load(str(nifti)).header.binaryblock).decode("latin-1"), source="nifti")
    assert_no_phi(caplog.text, source="log")
    assert volume.acquisition["Manufacturer"] == "SIEMENS"  # whitelisted fields do survive
    assert "StudyDate" not in json.dumps(volume.acquisition)
