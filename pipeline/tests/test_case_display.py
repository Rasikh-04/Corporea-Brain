"""Display aids in the case file: legend groups, peel layers, crease shading, smoothing.

None of these change a measurement. They are tested because each one could still mislead a
reader if it were wrong: a structure in the wrong group, a layer peeled before what covers
it, a smoothing step that drifts the anatomy or flips it.
"""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest
from corporea_pipeline import case_export
from corporea_pipeline.case_export import (
    RegionInput,
    _crease_shade,
    _display_surface,
    _peel_layers,
    _taubin,
    assert_case_orientation,
    build_case,
)
from corporea_pipeline.freesurfer_lut import base_structure_name, parse_lut
from corporea_pipeline.gltf import GltfMesh, write_glb
from corporea_pipeline.mesh import signed_volume_mm3
from corporea_pipeline.phantom import PHANTOM_MARKERS, build_phantom
from corporea_pipeline.region_groups import OTHER_GROUP, REGION_GROUPS, group_for

# Every structure SynthSeg 2.0 writes, as named in FreeSurferColorLUT.txt (read from the
# installed FreeSurfer 8.2.0 models/synthseg_segmentation_labels_2.0.npy, 2026-11-30).
SYNTHSEG_NAMES = [
    "Left-Cerebral-White-Matter", "Left-Cerebral-Cortex", "Left-Lateral-Ventricle",
    "Left-Inf-Lat-Vent", "Left-Cerebellum-White-Matter", "Left-Cerebellum-Cortex",
    "Left-Thalamus", "Left-Caudate", "Left-Putamen", "Left-Pallidum", "3rd-Ventricle",
    "4th-Ventricle", "Brain-Stem", "Left-Hippocampus", "Left-Amygdala", "CSF",
    "Left-Accumbens-area", "Left-VentralDC",
]  # fmt: skip


def test_every_synthseg_structure_has_a_cited_group() -> None:
    for name in SYNTHSEG_NAMES:
        group = group_for(base_structure_name(name))
        assert group is not OTHER_GROUP, f"{name} has no group"
        assert group.mesh_descriptor and group.mesh_tree, f"{group.name} has no MeSH citation"
        assert group.members[base_structure_name(name)], f"{name} has no recorded reason"


def test_groups_do_not_overlap_and_unknowns_go_to_other() -> None:
    seen: set[str] = set()
    for group in REGION_GROUPS:
        assert not seen & set(group.members), "a structure is in two groups"
        seen |= set(group.members)
    assert group_for("Some-New-Structure") is OTHER_GROUP


def _nested_cubes() -> np.ndarray:
    index = np.zeros((30, 30, 30), dtype=np.uint8)
    index[3:27, 3:27, 3:27] = 1  # outer shell
    index[8:22, 8:22, 8:22] = 2  # middle
    index[12:18, 12:18, 12:18] = 3  # core
    return index


def test_peel_layers_go_from_outside_in() -> None:
    assert _peel_layers(_nested_cubes()) == [[1], [2], [3]]


def test_every_structure_gets_a_layer_even_when_none_is_exposed_enough() -> None:
    index = _nested_cubes()
    index[0:2, 0:2, 0:2] = 4  # a tiny separate piece, fully exposed
    layers = _peel_layers(index)
    assert sorted(v for layer in layers for v in layer) == [1, 2, 3, 4]
    assert layers[0] == [1, 4]


def test_crease_shade_darkens_inside_corners_not_flat_faces() -> None:
    context = np.zeros((40, 40, 40), dtype=bool)
    context[:, :20, :] = True  # half space: a flat face at j = 19.5
    context[:20, 20:30, :] = True  # a step: inside corner along i = 20, j = 20
    # Surface vertices sit on voxel boundaries (x.5), where marching cubes puts them.
    flat = np.array([[30.0, 19.5, 20.0]])
    corner = np.array([[19.5, 19.5, 20.0]])
    shade_flat = _crease_shade(context, flat, sigma_vox=2.5)[0]
    shade_corner = _crease_shade(context, corner, sigma_vox=2.5)[0]
    assert shade_flat == pytest.approx(1.0, abs=0.05)
    assert shade_corner < shade_flat - 0.15
    assert case_export.SHADE_MIN <= shade_corner <= 1.0


def test_taubin_smoothing_keeps_size_and_smooths_steps() -> None:
    i, j, k = np.ogrid[:40, :40, :40]
    ball = ((i - 20) ** 2 + (j - 20) ** 2 + (k - 20) ** 2) < 12**2
    surface = _display_surface(ball, np.eye(4), sigma_vox=0.0)
    assert surface is not None
    vertices, faces, _, _ = surface
    smoothed = _taubin(vertices, faces)
    before = signed_volume_mm3(vertices, faces)
    after = signed_volume_mm3(smoothed, faces)
    assert after == pytest.approx(before, rel=0.03), "Taubin must not shrink the surface"
    radius = np.linalg.norm(smoothed - 20.0, axis=1)
    assert radius.std() < np.linalg.norm(vertices - 20.0, axis=1).std(), "should be rounder"


def test_phantom_orientation_still_holds_with_smoothing_on() -> None:
    phantom = build_phantom()
    labels = np.asarray(phantom.data).astype(np.int32)
    lut = parse_lut(
        "30 phantom-body 200 200 195 0\n200 left-block 230 25 45 0\n"
        "150 anterior-wedge 60 180 75 0\n100 superior-cap 0 130 200 0\n",
        source="test",
    )
    case = build_case(labels, phantom.affine, case_id="t", modality="synthetic",
                      regions=RegionInput(labels, phantom.affine, lut, "phantom"),
                      smoothing_sigma_mm=0.6)  # fmt: skip
    assert_case_orientation(case.glb, PHANTOM_MARKERS)
    layers = case.manifest["peel_layers"]
    body = next(e["index"] for e in case.manifest["legend"] if e["parts"] == ["phantom-body"])
    assert body in layers[0]["entries"], "the body encloses the markers, so it peels first"


def test_vertex_shade_is_written_as_normalised_colour_0() -> None:
    mesh = GltfMesh("t", np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0.0]]), np.array([[0, 1, 2]]),
                    (1, 0, 0, 1), vertex_shade=np.array([1.0, 0.5, 0.0]))  # fmt: skip
    glb = write_glb([mesh])
    length = struct.unpack_from("<I", glb, 12)[0]
    doc = json.loads(glb[20 : 20 + length])
    accessor = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["COLOR_0"]]
    assert accessor["componentType"] == 5121 and accessor["normalized"] is True
    assert accessor["type"] == "VEC4" and accessor["count"] == 3
