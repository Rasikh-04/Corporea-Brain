"""Step 1 case export: one file holding surfaces, display volume, legend and provenance.

Known answers are worked out by hand from the phantom (see ``phantom.py``): voxels are
1 x 1.25 x 2 mm = 2.5 mm3, so the 13 x 13 x 13 left block is 2197 * 2.5 = 5492.5 mm3 =
5.4925 mL. The orientation check is watched failing on a deliberately flipped phantom,
because an assertion nobody has seen fail is not known to work (docs/16).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from corporea_pipeline.case_export import (
    CASE_SCHEMA,
    DISCLAIMER,
    CaseExportError,
    DisplayWindow,
    FindingInput,
    RegionInput,
    assert_case_orientation,
    build_case,
    read_case,
)
from corporea_pipeline.findings import FindingCategory
from corporea_pipeline.freesurfer_lut import parse_lut
from corporea_pipeline.gltf import read_glb
from corporea_pipeline.orientation import OrientationError
from corporea_pipeline.phantom import PHANTOM_MARKERS, break_orientation, build_phantom

REPO_ROOT = Path(__file__).resolve().parents[2]
PHANTOM_LUT = parse_lut(
    "30 phantom-body 200 200 195 0\n200 left-block 230 25 45 0\n"
    "150 anterior-wedge 60 180 75 0\n100 superior-cap 0 130 200 0\n",
    source="test table",
)
BLEED = FindingCategory("bleed", "Test bleed", (230, 25, 45), "test source")


def _phantom_case(data: np.ndarray | None = None, **kwargs):  # type: ignore[no-untyped-def]
    phantom = build_phantom()
    labels = np.asarray(phantom.data if data is None else data).astype(np.int32)
    return build_case(
        labels,
        phantom.affine,
        case_id="t",
        modality="synthetic",
        regions=RegionInput(labels, phantom.affine, PHANTOM_LUT, "phantom"),
        smoothing_sigma_mm=0.0,
        **kwargs,
    )


def test_phantom_case_orientation_passes_on_meshes_and_volume() -> None:
    case = _phantom_case()
    assert_case_orientation(case.glb, PHANTOM_MARKERS)
    assert case.manifest["schema"] == CASE_SCHEMA


def test_flipped_phantom_fails_the_case_orientation_check() -> None:
    phantom = build_phantom()
    flipped, _ = break_orientation(phantom.data, phantom.affine, voxel_axis=0)
    case = _phantom_case(flipped)
    with pytest.raises(OrientationError, match="left-block"):
        assert_case_orientation(case.glb, PHANTOM_MARKERS)


def test_volumes_are_hand_computed_from_source_voxels() -> None:
    legend = {e["name"]: e for e in _phantom_case().manifest["legend"]}
    assert legend["left block"]["volume_ml"] == pytest.approx(5.4925, abs=1e-3)
    assert legend["anterior wedge"]["volume_ml"] == pytest.approx(729 * 2.5 / 1000, abs=1e-3)
    assert legend["left block"]["parts"] == ["left-block"]


def test_display_volume_layout_is_c_order_ras_aligned() -> None:
    manifest, scan, labels = read_case(_phantom_case().glb)
    assert scan.dtype == np.uint8 and labels.shape == tuple(manifest["volume"]["shape"])
    affine = np.asarray(manifest["volume"]["affine_ras_mm"])
    assert np.allclose(affine[:3, :3], np.eye(3) * manifest["volume"]["spacing_mm"])
    # The left block's centre, RAS (-16, 2.5, 8), must hold the left block's legend index.
    index = next(e["index"] for e in manifest["legend"] if e["parts"] == ["left-block"])
    ijk = np.rint(np.linalg.solve(affine, [-16.0, 2.5, 8.0, 1.0])[:3]).astype(int)
    assert labels[tuple(ijk)] == index


def _blob_mask(shape: tuple[int, ...]) -> np.ndarray:
    mask = np.zeros(shape, dtype=np.int32)
    mask[10:14, 10:14, 10:14] = 254
    mask[40:42, 40:42, 30:32] = 254  # a second, separate area
    return mask


def test_findings_count_separate_areas_and_sit_on_top_of_regions() -> None:
    phantom = build_phantom()
    mask = _blob_mask(phantom.data.shape)
    case = _phantom_case(findings=[FindingInput(mask, phantom.affine, {254: BLEED}, "test mask")])
    legend = case.manifest["legend"]
    assert legend[0]["group"] == "finding", "findings are listed before anatomy (rule 4)"
    bleed = legend[0]
    assert bleed["components"] == 2
    assert bleed["volume_ml"] == pytest.approx((64 + 8) * 2.5 / 1000, abs=1e-4)
    _, _, labels = read_case(case.glb)
    assert (labels == bleed["index"]).any()


def test_single_voxel_finding_is_never_dropped() -> None:
    phantom = build_phantom()
    mask = np.zeros(phantom.data.shape, dtype=np.int32)
    mask[20, 20, 20] = 254
    case = build_case(
        np.asarray(phantom.data),
        phantom.affine,
        case_id="t",
        modality="synthetic",
        findings=[FindingInput(mask, phantom.affine, {254: BLEED}, "test mask")],
        spacing_mm=0.5,
        smoothing_sigma_mm=1.5,
    )
    meshes, _ = read_glb(case.glb)
    assert [m.name for m in meshes] == ["Test bleed"]
    assert "bleed" in case.manifest["provenance"]["surface_notes"]


def test_unknown_mask_value_is_an_error_not_a_silent_drop() -> None:
    phantom = build_phantom()
    mask = _blob_mask(phantom.data.shape)
    mask[0, 0, 0] = 7
    with pytest.raises(CaseExportError, match=r"\[7\]"):
        _phantom_case(findings=[FindingInput(mask, phantom.affine, {254: BLEED}, "m")])


def test_region_label_missing_from_the_table_is_an_error() -> None:
    phantom = build_phantom()
    data = np.asarray(phantom.data).astype(np.int32).copy()
    data[0, 0, 0] = 999
    with pytest.raises(CaseExportError, match="999"):
        _phantom_case(data)


def test_left_and_right_with_different_colours_keep_their_side_in_the_name() -> None:
    lut = parse_lut(
        "1 Left-Pallidum 12 48 255 0\n2 Right-Pallidum 13 48 255 0\n"
        "3 Left-Thalamus 0 118 14 0\n4 Right-Thalamus 0 118 14 0\n",
        source="test",
    )
    labels = np.zeros((20, 20, 20), dtype=np.int32)
    labels[2:5, 2:5, 2:5] = 1
    labels[12:15, 2:5, 2:5] = 2
    labels[2:5, 12:15, 2:5] = 3
    labels[12:15, 12:15, 2:5] = 4
    case = build_case(
        labels,
        np.eye(4),
        case_id="t",
        modality="MR",
        regions=RegionInput(labels, np.eye(4), lut, "test"),
    )
    names = sorted(e["name"] for e in case.manifest["legend"])
    assert names == ["Left Pallidum", "Right Pallidum", "Thalamus"]


def test_anisotropic_scan_gets_a_caveat_and_given_window_is_recorded() -> None:
    labels = np.zeros((20, 20, 6), dtype=np.int32)
    labels[5:15, 5:15, 2:4] = 1
    affine = np.diag([0.5, 0.5, 5.0, 1.0])
    lut = parse_lut("1 Brain 200 200 200 0\n", source="test")
    case = build_case(
        labels,
        affine,
        case_id="t",
        modality="CT",
        regions=RegionInput(labels, affine, lut, "test"),
        window=DisplayWindow(-20, 100, "test window"),
    )
    assert any("interpolated" in c for c in case.manifest["caveats"])
    assert case.manifest["volume"]["window"]["method"] == "test window"


def test_disclaimer_is_the_docs_13_text_verbatim() -> None:
    doc = (REPO_ROOT / "docs" / "13-LEGAL_AND_ETHICS.md").read_text(encoding="utf-8")
    section = doc.split('<a id="disclaimer"></a>', 1)[1].splitlines()
    first = next(i for i, line in enumerate(section) if line.startswith("> "))
    quote = []
    for line in section[first:]:
        if not line.startswith("> "):
            break
        quote.append(line[2:].strip())
    assert " ".join(" ".join(quote).replace("**", "").split()) == DISCLAIMER


def test_csf_shell_starts_hidden_and_everything_else_visible() -> None:
    lut = parse_lut("24 CSF 60 60 60 0\n2 Left-Cerebral-White-Matter 245 245 245 0\n", source="t")
    labels = np.zeros((16, 16, 16), dtype=np.int32)
    labels[2:14, 2:14, 2:14] = 24
    labels[5:11, 5:11, 5:11] = 2
    case = build_case(
        labels,
        np.eye(4),
        case_id="t",
        modality="MR",
        regions=RegionInput(labels, np.eye(4), lut, "t"),
    )
    shown = {e["name"]: e["visible_by_default"] for e in case.manifest["legend"]}
    assert shown == {"CSF": False, "Cerebral White Matter": True}


def test_nothing_to_draw_is_refused() -> None:
    with pytest.raises(CaseExportError):
        build_case(np.zeros((4, 4, 4)), np.eye(4), case_id="t", modality="MR")
