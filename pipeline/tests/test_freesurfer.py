"""The FreeSurfer runner, LUT reader and finding registry, without running FreeSurfer."""

from __future__ import annotations

import numpy as np
import pytest
from corporea_pipeline.findings import DATASET_FINDINGS, UnknownMaskValueError, categories_for
from corporea_pipeline.freesurfer import FreeSurfer, FreeSurferError, crop_to_mask, to_wsl_path
from corporea_pipeline.freesurfer_lut import LutError, base_structure_name, parse_lut
from corporea_pipeline.gltf import GltfMesh, read_glb, read_glb_blobs, write_glb


def test_windows_paths_map_into_wsl() -> None:
    assert to_wsl_path(r"C:\Users\x\fyp data\scan.nii.gz") == "/mnt/c/Users/x/fyp data/scan.nii.gz"
    assert to_wsl_path("/home/x/scan.nii.gz") == "/home/x/scan.nii.gz"


def test_script_is_lf_only_and_quotes_paths_with_spaces() -> None:
    fs = FreeSurfer(wsl_distro="Ubuntu-22.04")
    script = fs.script(
        fs.synthseg_command(
            __import__("pathlib").Path(r"C:\a b\in.nii.gz"),
            __import__("pathlib").Path(r"C:\a b\o.nii.gz"),
            qc=__import__("pathlib").Path(r"C:\q.csv"),
            volumes=__import__("pathlib").Path(r"C:\v.csv"),
            ct=True,
        )
    )
    assert "\r" not in script, "a CR makes bash read 'set -e\\r' (seen 2026-11-30)"
    assert "'/mnt/c/a b/in.nii.gz'" in script
    assert "--ct" in script and "--robust" in script
    assert script.splitlines()[0] == "set -e"


def test_mr_does_not_pass_the_ct_flag() -> None:
    from pathlib import Path

    fs = FreeSurfer(wsl_distro=None)
    command = fs.synthseg_command(
        Path("/i.nii.gz"), Path("/o.nii.gz"), qc=Path("/q"), volumes=Path("/v"), ct=False
    )
    assert "--ct" not in command
    assert FreeSurfer(wsl_distro=None).argv() == ["bash", "-s"]


def test_crop_keeps_every_voxel_at_its_world_coordinate() -> None:
    data = np.arange(20 * 22 * 24).reshape(20, 22, 24)
    mask = np.zeros_like(data)
    mask[5:9, 6:10, 7:11] = 1
    affine = np.array([[0, -2.0, 0, 30], [1.5, 0, 0, -10], [0, 0, 3.0, 5], [0, 0, 0, 1]])
    cropped, new_affine = crop_to_mask(data, affine, mask, margin_vox=2)
    assert cropped.shape == (8, 8, 8)
    ijk_old = np.array([6, 7, 8, 1.0])
    ijk_new = ijk_old - np.array([3, 4, 5, 0])
    assert np.allclose(affine @ ijk_old, new_affine @ ijk_new)
    assert cropped[tuple(ijk_new[:3].astype(int))] == data[6, 7, 8]
    with pytest.raises(FreeSurferError):
        crop_to_mask(data, affine, np.zeros_like(data))


def test_lut_parses_and_strips_hemisphere_prefixes() -> None:
    lut = parse_lut(
        "# comment\n\n0 Unknown 0 0 0 0\n17 Left-Hippocampus 220 216 20 0\n", source="t"
    )
    assert lut[17].name == "Left-Hippocampus" and lut[17].rgb == (220, 216, 20)
    assert base_structure_name("Right-Thalamus") == "Thalamus"
    assert base_structure_name("ctx-lh-insula") == "insula"
    assert base_structure_name("CSF") == "CSF"
    assert len(lut.sha256) == 64
    with pytest.raises(LutError):
        parse_lut("1 A 0 0 0 0\n1 B 0 0 0 0\n", source="t")
    with pytest.raises(LutError):
        parse_lut("1 A 0 0 300 0\n", source="t")


def test_finding_registry_sources_every_entry_and_refuses_unknown_values() -> None:
    for dataset, table in DATASET_FINDINGS.items():
        for value, category in table.items():
            assert category.source, f"{dataset} {value} has no source (rule 2)"
            if category.source.startswith("NEEDS_SOURCE"):
                assert "NEEDS_SOURCE" in category.name, "an unsourced meaning must say so"
    assert categories_for("ct-ich", {0, 255})[255].key == "intracranial-haemorrhage"
    with pytest.raises(UnknownMaskValueError, match=r"\[1\]"):
        categories_for("ct-ich", {0, 1, 255})
    with pytest.raises(UnknownMaskValueError):
        categories_for("no-such-dataset", {1})


def test_glb_blobs_round_trip_aligned_and_ignored_by_mesh_reader() -> None:
    mesh = GltfMesh(
        "t", np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0.0]]), np.array([[0, 1, 2]]), (1, 0, 0, 1)
    )
    payload = bytes(range(256)) * 3
    glb = write_glb([mesh], asset_extras={"a": 1}, blobs={"x": payload, "y": b"\x07"})
    blobs = read_glb_blobs(glb)
    assert blobs == {"x": payload, "y": b"\x07"}
    meshes, extras = read_glb(glb)
    assert len(meshes) == 1 and extras["a"] == 1
