"""Step 1, stage 5: a label map to a coloured 3D model, exported as GLB.

The Step 1 guide (``Step 1 Guide: Any Scan to a Coloured 3D Brain Model``, 2026-10-20),
stage 5, route B, headless Python: "For each label: mask, ... marching cubes, map vertices
into patient millimetres with the volume's affine, smooth, decimate, check, colour, write."

What goes in is a **label map**: an integer volume in which each voxel holds a structure
number, plus the affine that puts it in RAS+ millimetres. That is what a parcellation tool
(SynthSeg, FastSurfer), a lesion segmenter, or the orientation phantom all produce, so this
stage is independent of which of them ran upstream and can be built and tested before any of
them is installed.

What this module does not do, and why
-------------------------------------
- **It does not decide what a label means.** Names and colours come in from the caller as
  ``LabelStyle`` entries. A label number from a segmentation tool means whatever that tool's
  documentation says; mapping it to an anatomical name is a cited lookup table, not code, and
  rule 2 keeps invented anatomy out of this file.
- **It does not smooth or decimate yet.** The guide's choices for both are VTK filters
  (``vtkWindowedSincPolyDataFilter``, which does not shrink the surface the way Laplacian
  smoothing does, and ``vtkQuadricDecimation``). VTK is not in the commit gate's dependency
  set. Until it is, surfaces are the raw marching-cubes output: faceted, but exactly where
  the voxels are, which is the property the orientation test needs.

Geometry, and the one thing that must not go wrong
--------------------------------------------------
Marching cubes runs in voxel-index space on the label's mask, padded by one empty voxel so a
structure touching the edge of the volume still closes. Vertices are then pushed through the
full affine, so oblique and anisotropic grids are handled by the same matrix that defines
them, with no separate spacing argument that could disagree with it. The winding is then set
from the mesh's own signed volume, so normals face outward whatever the handedness of the
source affine.

``assert_glb_orientation`` loads an exported file back and checks each phantom marker's
surface sits on its expected anatomical pole. The guide asks for exactly this (p. 11): "load
the GLB back and assert that the marker sits on the correct side". Rule 5.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

import numpy as np
from skimage.measure import marching_cubes

from . import __version__
from .gltf import RAS_MM_TO_GLTF, GltfMesh, read_glb, write_glb
from .orientation import (
    Axis,
    OrientationError,
    Pole,
    WorldPoint,
    axis_codes,
    determinant_sign,
    pole_of,
)
from .phantom import PhantomMarker

__all__ = [
    "TOOL_NAME",
    "FINDING_CONTEXT_RGBA",
    "FINDING_LESION_RGBA",
    "LabelStyle",
    "Surface",
    "LabelSurfaceRecord",
    "MeshExportRecord",
    "MeshExportResult",
    "MeshExportError",
    "GlbMarkerCheck",
    "extract_surface",
    "signed_volume_mm3",
    "export_label_map",
    "by_finding_styles",
    "assert_glb_orientation",
]

TOOL_NAME: Final[str] = "corporea_pipeline.mesh"

# The guide's "by finding" colouring: brain neutral and translucent (about 30% opacity),
# lesion opaque in one strong colour. Display choices, not clinical facts.
FINDING_CONTEXT_RGBA: Final[tuple[float, float, float, float]] = (0.80, 0.80, 0.78, 0.30)
FINDING_LESION_RGBA: Final[tuple[float, float, float, float]] = (0.85, 0.10, 0.10, 1.00)


class MeshExportError(ValueError):
    """The label map or styles cannot be turned into a model correctly."""


@dataclass(frozen=True)
class LabelStyle:
    """How one label value is drawn: its node name in the file and its colour.

    ``name`` is whatever the caller's lookup table says. This module never invents one.
    """

    label: int
    name: str
    rgba: tuple[float, float, float, float]


@dataclass(frozen=True)
class Surface:
    """A closed triangle surface in RAS+ millimetres, faces wound counter-clockwise outward."""

    vertices_ras_mm: np.ndarray
    faces: np.ndarray


@dataclass(frozen=True)
class LabelSurfaceRecord:
    """Per-label provenance and size, in primitives."""

    label: int
    name: str
    rgba: tuple[float, float, float, float]
    voxel_count: int
    vertex_count: int
    face_count: int
    enclosed_volume_mm3: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "name": self.name,
            "rgba": list(self.rgba),
            "voxel_count": self.voxel_count,
            "vertex_count": self.vertex_count,
            "face_count": self.face_count,
            "enclosed_volume_mm3": round(self.enclosed_volume_mm3, 3),
        }


@dataclass(frozen=True)
class MeshExportRecord:
    """Provenance for one export. Rule 6: source, tool, version, parameters, timestamp.

    ``labels_absent`` lists every requested label with no voxels. It is recorded, never
    dropped: a structure the segmenter did not find is a finding about the segmentation, and
    rule 4 says nothing is silently filtered.
    """

    tool: str
    tool_version: str
    timestamp_utc: str
    source_description: str
    source_sha256: str | None
    source_shape: tuple[int, int, int]
    source_axis_codes: str
    source_determinant_sign: int
    source_affine: tuple[tuple[float, ...], ...]
    frame: str
    ras_mm_to_gltf: tuple[tuple[float, ...], ...]
    smoothing: str
    surfaces: tuple[LabelSurfaceRecord, ...]
    labels_absent: tuple[int, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "tool_version": self.tool_version,
            "timestamp_utc": self.timestamp_utc,
            "source": {
                "description": self.source_description,
                "sha256": self.source_sha256,
                "shape": list(self.source_shape),
                "axis_codes": self.source_axis_codes,
                "determinant_sign": self.source_determinant_sign,
                "affine": [list(row) for row in self.source_affine],
            },
            "frame": self.frame,
            "ras_mm_to_gltf": [list(row) for row in self.ras_mm_to_gltf],
            "smoothing": self.smoothing,
            "surfaces": [surface.as_dict() for surface in self.surfaces],
            "labels_absent": list(self.labels_absent),
        }


@dataclass(frozen=True)
class MeshExportResult:
    glb: bytes
    record: MeshExportRecord
    surfaces: dict[int, Surface] = field(default_factory=dict)


@dataclass(frozen=True)
class GlbMarkerCheck:
    """One phantom marker, located in an exported file rather than in a volume."""

    label: str
    axis: Axis
    expected: Pole
    observed: Pole
    centre: WorldPoint
    vertex_count: int

    @property
    def passed(self) -> bool:
        return self.observed is self.expected

    def describe(self) -> str:
        verdict = "ok" if self.passed else "FLIPPED"
        return (
            f"{verdict}: mesh {self.label!r} expected {self.expected.value}, observed "
            f"{self.observed.value} at RAS ({self.centre.x:+.2f}, {self.centre.y:+.2f}, "
            f"{self.centre.z:+.2f}) mm, read back from the exported GLB"
        )


def extract_surface(labels: np.ndarray, affine: np.ndarray, label: int) -> Surface | None:
    """The closed surface of ``labels == label`` in RAS+ mm, or None if the label is absent."""
    mask = np.asarray(labels) == label
    if not mask.any():
        return None
    padded = np.pad(mask, 1, mode="constant", constant_values=False).astype(np.float32)
    vertices_padded, faces, _, _ = marching_cubes(padded, level=0.5)
    vertices_voxel = vertices_padded.astype(np.float64) - 1.0
    homogeneous = np.column_stack([vertices_voxel, np.ones(len(vertices_voxel))])
    vertices_ras = (homogeneous @ np.asarray(affine, dtype=np.float64).T)[:, :3]
    faces = np.asarray(faces, dtype=np.int64)
    if signed_volume_mm3(vertices_ras, faces) < 0.0:
        faces = faces[:, ::-1].copy()
    return Surface(vertices_ras_mm=vertices_ras, faces=faces)


def signed_volume_mm3(vertices: np.ndarray, faces: np.ndarray) -> float:
    """Enclosed volume of a closed mesh; positive when faces are wound outward."""
    a, b, c = (np.asarray(vertices)[faces[:, k]] for k in range(3))
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def by_finding_styles(
    context: list[tuple[int, str]],
    lesions: list[tuple[int, str]],
) -> list[LabelStyle]:
    """The guide's recommended demo colouring: neutral translucent context, opaque lesion."""
    return [LabelStyle(label, name, FINDING_CONTEXT_RGBA) for label, name in context] + [
        LabelStyle(label, name, FINDING_LESION_RGBA) for label, name in lesions
    ]


def export_label_map(
    labels: np.ndarray,
    affine: np.ndarray,
    styles: list[LabelStyle],
    *,
    source_description: str,
    source_bytes: bytes | None = None,
) -> MeshExportResult:
    """Build one surface per styled label and write them all to a single GLB.

    ``source_bytes``, when given, is hashed into the record so the model can be traced to
    the exact input file. The bytes themselves go nowhere.
    """
    array = np.asarray(labels)
    if array.ndim != 3:
        raise MeshExportError(f"label map must be 3D, got shape {array.shape}")
    if not np.issubdtype(array.dtype, np.integer):
        raise MeshExportError(
            f"label map must be an integer volume, got {array.dtype}. A float label map is "
            "usually one that was resampled with linear interpolation, which invents labels "
            "between neighbours. Resample with Interpolation.NEAREST."
        )
    if not styles:
        raise MeshExportError("no label styles given, so there is nothing to draw")
    seen = [style.label for style in styles]
    if len(seen) != len(set(seen)):
        raise MeshExportError(f"a label is styled more than once: {seen}")

    meshes: list[GltfMesh] = []
    records: list[LabelSurfaceRecord] = []
    surfaces: dict[int, Surface] = {}
    absent: list[int] = []
    for style in styles:
        surface = extract_surface(array, affine, style.label)
        if surface is None:
            absent.append(style.label)
            continue
        surfaces[style.label] = surface
        records.append(
            LabelSurfaceRecord(
                label=style.label,
                name=style.name,
                rgba=style.rgba,
                voxel_count=int((array == style.label).sum()),
                vertex_count=int(len(surface.vertices_ras_mm)),
                face_count=int(len(surface.faces)),
                enclosed_volume_mm3=signed_volume_mm3(surface.vertices_ras_mm, surface.faces),
            )
        )
        meshes.append(
            GltfMesh(
                name=style.name,
                vertices_ras_mm=surface.vertices_ras_mm,
                faces=surface.faces,
                rgba=style.rgba,
                extras={"label": style.label},
            )
        )
    if not meshes:
        raise MeshExportError(f"none of the styled labels occur in the volume: {seen}")

    record = MeshExportRecord(
        tool=TOOL_NAME,
        tool_version=__version__,
        timestamp_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        source_description=source_description,
        source_sha256=hashlib.sha256(source_bytes).hexdigest() if source_bytes else None,
        source_shape=(int(array.shape[0]), int(array.shape[1]), int(array.shape[2])),
        source_axis_codes="".join(axis_codes(affine)),
        source_determinant_sign=determinant_sign(affine),
        source_affine=tuple(tuple(float(v) for v in row) for row in np.asarray(affine)),
        frame="glTF 2.0: metres, +Y superior, +Z anterior, +X patient left",
        ras_mm_to_gltf=tuple(tuple(float(v) for v in row) for row in RAS_MM_TO_GLTF),
        smoothing="none (raw marching cubes, level 0.5, one-voxel zero padding)",
        surfaces=tuple(records),
        labels_absent=tuple(absent),
    )
    glb = write_glb(meshes, asset_extras={"corporea_provenance": record.as_dict()})
    return MeshExportResult(glb=glb, record=record, surfaces=surfaces)


def assert_glb_orientation(
    glb: bytes,
    markers: tuple[PhantomMarker, ...],
    tolerance_mm: float = 1.0,
) -> tuple[GlbMarkerCheck, ...]:
    """Read an exported phantom model back and check each marker is on its expected pole.

    The marker is located by its mesh's bounding-box centre, which for the phantom's boxes is
    exactly the box centre in millimetres and so hand-computable, the same way
    ``PHANTOM_MARKERS`` documents it. Raises ``OrientationError`` naming every failure.
    """
    meshes, _ = read_glb(glb)
    by_name = {mesh.name: mesh for mesh in meshes}
    checks: list[GlbMarkerCheck] = []
    for marker in markers:
        mesh = by_name.get(marker.label)
        if mesh is None:
            raise OrientationError(
                f"marker {marker.label!r} has no mesh in the exported file. It was not moved "
                "to the wrong side, it is gone."
            )
        low = mesh.vertices_ras_mm.min(axis=0)
        high = mesh.vertices_ras_mm.max(axis=0)
        centre = WorldPoint(*(float(v) for v in (low + high) / 2.0))
        checks.append(
            GlbMarkerCheck(
                label=marker.label,
                axis=marker.axis,
                expected=marker.expected_pole,
                observed=pole_of(centre, marker.axis, tolerance_mm),
                centre=centre,
                vertex_count=int(len(mesh.vertices_ras_mm)),
            )
        )
    failures = [check for check in checks if not check.passed]
    if failures:
        raise OrientationError(
            "orientation assertion failed on the exported model. Viewed in any 3D tool it "
            "would look normal and be mirrored.\n" + "\n".join(check.describe() for check in checks)
        )
    return tuple(checks)
