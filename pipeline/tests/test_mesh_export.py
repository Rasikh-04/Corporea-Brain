"""Step 1 stage 5: label map to coloured GLB, with the orientation asserted on the file.

The Step 1 guide's orientation trap (p. 11): "glTF is right-handed with Y up, while DICOM is
LPS and Slicer is RAS. One wrong axis sign gives a mirror image, so the left hemisphere lands
on the right. Extend your phantom test to the exported file: load the GLB back and assert
that the marker sits on the correct side." These tests are that extension, and like the
volume tests they prove the assertion can fail, not only that it passes.

Known answers are derived by hand from the phantom geometry in ``phantom.py``. For the
left-block, voxel i 6..18 maps to x = i - 28, so voxel centres run -22 to -10 mm, and a
marching-cubes surface at level 0.5 on a binary mask sits half a voxel outside them:
x in [-22.5, -9.5]. Likewise j 20..32 at 1.25 mm from -30 gives centres -5.0 to 10.0, so
y in [-5.625, 10.625]; k 18..30 at 2 mm from -40 gives centres -4 to 20, so z in [-5, 21].
"""

from __future__ import annotations

import hashlib
import io

import numpy as np
import pytest
from corporea_pipeline.gltf import (
    GLTF_TO_RAS_MM,
    RAS_MM_TO_GLTF,
    GltfError,
    GltfMesh,
    gltf_to_ras,
    ras_to_gltf,
    read_glb,
    write_glb,
)
from corporea_pipeline.mesh import (
    FINDING_CONTEXT_RGBA,
    FINDING_LESION_RGBA,
    LabelStyle,
    MeshExportError,
    assert_glb_orientation,
    by_finding_styles,
    export_label_map,
    extract_surface,
    signed_volume_mm3,
)
from corporea_pipeline.orientation import Axis, OrientationError, Pole
from corporea_pipeline.phantom import (
    BACKGROUND_INTENSITY,
    PHANTOM_MARKERS,
    break_orientation,
    build_phantom,
    reorient,
)

STYLES = [
    LabelStyle(BACKGROUND_INTENSITY, "phantom-body", (0.8, 0.8, 0.8, 0.3)),
    LabelStyle(200, "left-block", (0.9, 0.1, 0.1, 1.0)),
    LabelStyle(150, "anterior-wedge", (0.1, 0.7, 0.2, 1.0)),
    LabelStyle(100, "superior-cap", (0.1, 0.3, 0.9, 1.0)),
]


def _export(data: np.ndarray, affine: np.ndarray) -> bytes:
    return export_label_map(data, affine, STYLES, source_description="phantom").glb


# --- The frame ----------------------------------------------------------------------------


@pytest.mark.orientation
def test_frame_is_a_rotation_not_a_mirror() -> None:
    """A negative determinant here would mirror every exported model."""
    assert np.linalg.det(RAS_MM_TO_GLTF) == pytest.approx(1e-9)
    np.testing.assert_allclose(RAS_MM_TO_GLTF @ GLTF_TO_RAS_MM, np.eye(3), atol=1e-12)


@pytest.mark.orientation
@pytest.mark.known_answer
def test_frame_puts_each_pole_where_gltf_says_it_is() -> None:
    """glTF: +Y up, front faces +Z, so a head facing the viewer has its left at +X."""
    right, anterior, superior = ras_to_gltf(np.diag([10.0, 10.0, 10.0]))
    np.testing.assert_allclose(right, [-0.01, 0.0, 0.0])
    np.testing.assert_allclose(anterior, [0.0, 0.0, 0.01])
    np.testing.assert_allclose(superior, [0.0, 0.01, 0.0])
    np.testing.assert_allclose(gltf_to_ras(ras_to_gltf([[3.0, -4.0, 5.0]])), [[3.0, -4.0, 5.0]])


# --- Surface extraction -------------------------------------------------------------------


@pytest.mark.known_answer
def test_left_block_surface_bounds_known_answer() -> None:
    phantom = build_phantom()
    surface = extract_surface(phantom.data, phantom.affine, 200)
    assert surface is not None
    np.testing.assert_allclose(surface.vertices_ras_mm.min(axis=0), [-22.5, -5.625, -5.0])
    np.testing.assert_allclose(surface.vertices_ras_mm.max(axis=0), [-9.5, 10.625, 21.0])


@pytest.mark.parametrize("codes", [("R", "A", "S"), ("L", "A", "S"), ("P", "I", "R")])
def test_faces_wind_outward_whatever_the_source_handedness(codes: tuple[str, str, str]) -> None:
    """LAS has a negative determinant; marching cubes winding would come out inside-out.

    Box volume by hand: 13 x (13 x 1.25) x (13 x 2) = 5492.5 mm3. Marching cubes chamfers the
    edges and corners, so the enclosed volume is a little under that, never over it.
    """
    phantom = build_phantom()
    data, affine = reorient(phantom.data, phantom.affine, codes)
    surface = extract_surface(data, affine, 200)
    assert surface is not None
    volume = signed_volume_mm3(surface.vertices_ras_mm, surface.faces)
    assert 0.85 * 5492.5 < volume <= 5492.5


def test_absent_label_returns_none() -> None:
    phantom = build_phantom()
    assert extract_surface(phantom.data, phantom.affine, 7) is None


# --- The exported file, read back ---------------------------------------------------------


@pytest.mark.orientation
@pytest.mark.parametrize(
    "codes", [("R", "A", "S"), ("L", "A", "S"), ("L", "P", "S"), ("P", "I", "R")]
)
def test_round_trip_keeps_every_marker_on_its_pole(codes: tuple[str, str, str]) -> None:
    """Storage order must not matter: the file is in millimetres, not voxels."""
    phantom = build_phantom()
    data, affine = reorient(phantom.data, phantom.affine, codes)
    checks = assert_glb_orientation(_export(data, affine), PHANTOM_MARKERS)
    assert [check.observed for check in checks] == [Pole.LEFT, Pole.ANTERIOR, Pole.SUPERIOR]


@pytest.mark.orientation
@pytest.mark.known_answer
def test_round_trip_reproduces_the_hand_computed_centres() -> None:
    phantom = build_phantom()
    checks = assert_glb_orientation(_export(phantom.data, phantom.affine), PHANTOM_MARKERS)
    for check, marker in zip(checks, PHANTOM_MARKERS, strict=True):
        # float32 storage in the file costs about 1e-6 mm at these magnitudes.
        np.testing.assert_allclose(
            check.centre.as_tuple(), marker.expected_centre_mm.as_tuple(), atol=1e-4
        )


@pytest.mark.orientation
@pytest.mark.parametrize(
    ("voxel_axis", "moved_marker", "wrong_pole"),
    [
        (0, "left-block", Pole.RIGHT),
        (1, "anterior-wedge", Pole.POSTERIOR),
        (2, "superior-cap", Pole.INFERIOR),
    ],
)
def test_round_trip_catches_a_flip_in_every_axis(
    voxel_axis: int, moved_marker: str, wrong_pole: Pole
) -> None:
    """The assertion has to be watched failing, or it is not known to work."""
    phantom = build_phantom()
    data, affine = break_orientation(phantom.data, phantom.affine, voxel_axis)
    with pytest.raises(OrientationError) as raised:
        assert_glb_orientation(_export(data, affine), PHANTOM_MARKERS)
    message = str(raised.value)
    assert f"FLIPPED: mesh {moved_marker!r}" in message
    assert f"observed {wrong_pole.value}" in message


@pytest.mark.orientation
def test_missing_marker_mesh_is_reported_as_gone() -> None:
    phantom = build_phantom()
    styles = [style for style in STYLES if style.name != "superior-cap"]
    glb = export_label_map(phantom.data, phantom.affine, styles, source_description="x").glb
    with pytest.raises(OrientationError, match="'superior-cap' has no mesh"):
        assert_glb_orientation(glb, PHANTOM_MARKERS)


# --- Colour, provenance, refusals ---------------------------------------------------------


def test_colours_and_names_survive_the_file() -> None:
    phantom = build_phantom()
    meshes, _ = read_glb(_export(phantom.data, phantom.affine))
    assert {mesh.name: mesh.rgba for mesh in meshes} == {
        style.name: pytest.approx(style.rgba) for style in STYLES
    }


def test_provenance_is_embedded_and_hashes_the_source() -> None:
    phantom = build_phantom()
    source = b"the exact bytes of an input file"
    result = export_label_map(
        phantom.data, phantom.affine, STYLES, source_description="phantom", source_bytes=source
    )
    _, extras = read_glb(result.glb)
    provenance = extras["corporea_provenance"]
    assert provenance["tool"] == "corporea_pipeline.mesh"
    assert provenance["source"]["sha256"] == hashlib.sha256(source).hexdigest()
    assert provenance["source"]["axis_codes"] == "RAS"
    assert [s["name"] for s in provenance["surfaces"]] == [style.name for style in STYLES]


def test_absent_labels_are_recorded_not_dropped() -> None:
    """Rule 4: a structure the segmenter did not find is information, not noise."""
    phantom = build_phantom()
    styles = [*STYLES, LabelStyle(7, "not-in-volume", (0.5, 0.5, 0.5, 1.0))]
    result = export_label_map(phantom.data, phantom.affine, styles, source_description="x")
    assert result.record.labels_absent == (7,)
    _, extras = read_glb(result.glb)
    assert extras["corporea_provenance"]["labels_absent"] == [7]


def test_float_label_map_is_refused() -> None:
    """A float label map is the fingerprint of a linear resample that invented labels."""
    phantom = build_phantom()
    with pytest.raises(MeshExportError, match="Interpolation.NEAREST"):
        export_label_map(
            phantom.data.astype(np.float32), phantom.affine, STYLES, source_description="x"
        )


def test_no_label_present_is_refused() -> None:
    phantom = build_phantom()
    with pytest.raises(MeshExportError, match="none of the styled labels"):
        export_label_map(
            phantom.data,
            phantom.affine,
            [LabelStyle(7, "nothing", (1.0, 1.0, 1.0, 1.0))],
            source_description="x",
        )


def test_by_finding_styles_are_translucent_context_and_opaque_lesion() -> None:
    styles = by_finding_styles(context=[(2, "brain")], lesions=[(9, "lesion")])
    assert styles[0].rgba == FINDING_CONTEXT_RGBA and styles[0].rgba[3] < 1.0
    assert styles[1].rgba == FINDING_LESION_RGBA and styles[1].rgba[3] == 1.0


def test_writer_refuses_a_face_pointing_at_no_vertex() -> None:
    bad = GltfMesh("bad", np.zeros((3, 3)), np.array([[0, 1, 3]]), (1.0, 1.0, 1.0, 1.0))
    with pytest.raises(GltfError, match="does not exist"):
        write_glb([bad])


# --- Independent reader cross-check -------------------------------------------------------


def test_an_independent_glb_reader_agrees() -> None:
    """Our reader and writer could share a bug. trimesh is an unrelated implementation."""
    trimesh = pytest.importorskip("trimesh")
    phantom = build_phantom()
    result = export_label_map(phantom.data, phantom.affine, STYLES, source_description="x")
    scene = trimesh.load(io.BytesIO(result.glb), file_type="glb", force="scene")
    geometries = list(scene.geometry.values())
    assert len(geometries) == len(STYLES)
    for geometry in geometries:
        assert geometry.is_watertight
        assert geometry.volume > 0.0
    left = next(g for name, g in scene.geometry.items() if "left-block" in name)
    # In glTF metres the patient's left is +X: x_RAS [-22.5, -9.5] mm -> X [0.0095, 0.0225].
    np.testing.assert_allclose(left.bounds[:, 0], [0.0095, 0.0225], atol=1e-7)


def test_marker_axis_assignment_matches_the_phantom() -> None:
    """Guards the parametrisation above against a reordering of PHANTOM_MARKERS."""
    assert [(m.label, m.axis) for m in PHANTOM_MARKERS] == [
        ("left-block", Axis.LEFT_RIGHT),
        ("anterior-wedge", Axis.POSTERIOR_ANTERIOR),
        ("superior-cap", Axis.INFERIOR_SUPERIOR),
    ]
