"""Step 1: one patient's scan, regions and findings packed into a single viewer file.

The output is one GLB that holds everything the case viewer shows, and nothing it would have
to compute:

- **One coloured surface per legend entry.** Brain regions come from a label map (SynthSeg)
  named and coloured by FreeSurfer's lookup table; findings come from a lesion mask named and
  coloured by ``findings.DATASET_FINDINGS``. One category is one colour, everywhere.
- **A display volume.** The scan, windowed to 8 bits, and a legend-index label volume, both on
  one RAS-aligned isotropic grid, so the viewer's "scan view" and its cut-plane caps are plain
  array slices. Stored as raw blobs in the same file.
- **The legend and its numbers.** Volume in millilitres and, for findings, the number of
  separate connected areas. Computed here, on the source grid, so the viewer computes nothing
  (ADR-009's thin-viewer boundary, ADR-012).
- **Provenance and caveats.** Tool versions, input hashes, window, smoothing, and any
  statement about the scan that the reader needs, such as thick slices.

Everything stays in the patient's own space (ADR-011). Nothing is registered to a template.

Geometry
--------
The display grid is axis-aligned in RAS+ with spacing ``spacing_mm`` and covers the scan's
world bounding box. Each input is sampled onto it through ``inv(A_in) @ A_grid``, the same
construction as stage 3, so the arrays and the affine cannot disagree. Labels use nearest
neighbour, the scan linear. Surfaces are built on this grid; the mask is Gaussian-smoothed
for display first, and a structure too small to survive the smoothing falls back to its raw
voxel surface rather than disappearing (rule 4). Volumes and counts are always taken from the
unsmoothed source grid, never from a mesh.

``assert_case_orientation`` reads an exported phantom case back and checks the markers on both
the meshes and the display volume, so the scan view is held to rule 5 as well as the model.

Array layout, stated once: blobs are C-order ``[i, j, k]``, ``k`` fastest, so the flat index
of voxel ``(i, j, k)`` is ``(i * nj + j) * nk + k``. Voxel ``(i, j, k)`` sits at RAS
``origin + spacing * (i, j, k)``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import numpy as np
from scipy.ndimage import (
    affine_transform,
    binary_erosion,
    gaussian_filter,
    generate_binary_structure,
    label,
    map_coordinates,
)
from scipy.sparse import coo_matrix, diags
from skimage.measure import marching_cubes

from . import __version__
from .findings import FindingCategory
from .freesurfer_lut import ColourLut, base_structure_name
from .gltf import RAS_MM_TO_GLTF, GltfMesh, read_glb, read_glb_blobs, write_glb
from .mesh import signed_volume_mm3
from .orientation import OrientationError, WorldPoint, pole_of, voxel_sizes_mm
from .phantom import PhantomMarker
from .region_groups import OTHER_GROUP, REGION_GROUPS, group_for
from .resample import world_bounding_box

__all__ = [
    "CASE_SCHEMA",
    "DISCLAIMER",
    "MAX_DISPLAY_VOXELS",
    "CaseExportError",
    "RegionInput",
    "FindingInput",
    "DisplayWindow",
    "CaseExport",
    "build_case",
    "read_case",
    "assert_case_orientation",
    "file_sha256",
]

CASE_SCHEMA: Final[str] = "corporea-case/1"
TOOL_NAME: Final[str] = "corporea_pipeline.case_export"
MAX_DISPLAY_VOXELS: Final[int] = 40_000_000

# Large smoothed structures are meshed at every second grid point. At 1 mm the cortex, white
# matter and CSF otherwise make an 80 MB file (sample MRI, 2026-11-30) that no viewer handles
# smoothly; after the Gaussian, a 2-voxel step loses no visible shape. Small structures, and
# every finding, keep the full grid.
COARSE_ABOVE_VOXELS: Final[int] = 50_000
COARSE_STEP: Final[int] = 2

# Peel layers, computed from this patient's segmentation, never from anatomy recalled: layer 0
# is every structure making up the outside of the segmented brain; remove it and layer 1 is
# what is then on the outside; and so on. A structure joins the current layer when at least
# this fraction of its voxels sits on the current outer surface. If none reaches it, the most
# exposed one does, so every structure gets a layer (rule 4).
PEEL_EXPOSED_FRACTION: Final[float] = 0.10

# Display surfaces: Taubin smoothing (which, unlike plain Laplacian smoothing, does not shrink
# the surface) after marching cubes, and crease shading so folds and grooves read as shape.
# Shade at a vertex is from how much of the structure, together with everything deeper than
# it, lies within a few millimetres: open surface stays at its colour, creases darken.
TAUBIN_ITERATIONS: Final[int] = 10
TAUBIN_LAMBDA: Final[float] = 0.5
TAUBIN_MU: Final[float] = -0.53
SHADE_SIGMA_MM: Final[float] = 2.5
SHADE_STRENGTH: Final[float] = 1.8
SHADE_MIN: Final[float] = 0.35

# Display defaults, not anatomy: entries named here start hidden in the viewer and can be
# shown with one click. The SynthSeg "CSF" label is the fluid shell around the brain, and
# drawn as a surface it hides every structure inside it.
HIDDEN_BY_DEFAULT: Final[frozenset[str]] = frozenset({"CSF"})

# docs/13-LEGAL_AND_ETHICS.md#disclaimer, verbatim. Exports carry it as well as the app.
DISCLAIMER: Final[str] = (
    "Not for clinical use. Corporea-Brain is a research prototype developed as an "
    "undergraduate final year project. It has not been evaluated or approved by any regulatory "
    "authority and is not a medical device. It does not provide a diagnosis. All measurements "
    "are automated estimates carrying uncertainty, and all clinical correlates shown are "
    "literature-derived hypotheses, not findings. Every output requires independent "
    "verification by a qualified clinician. Do not use this software to make or support a "
    "decision about a patient's care."
)


class CaseExportError(ValueError):
    """The inputs cannot be packed into a correct case file."""


@dataclass(frozen=True)
class RegionInput:
    """A brain-region label map, the table that names it, and what produced it."""

    labels: np.ndarray
    affine: np.ndarray
    lut: ColourLut
    tool: str
    qc: dict[str, float] | None = None


@dataclass(frozen=True)
class FindingInput:
    """A lesion mask and the registry meaning of each of its non-zero values."""

    mask: np.ndarray
    affine: np.ndarray
    categories: dict[int, FindingCategory]
    source_description: str


@dataclass(frozen=True)
class DisplayWindow:
    """Scan intensities mapped to grey: ``low`` to black, ``high`` to white."""

    low: float
    high: float
    method: str


@dataclass(frozen=True)
class CaseExport:
    glb: bytes
    manifest: dict[str, Any]


@dataclass
class _Entry:
    index: int
    key: str
    name: str
    group: str
    rgb: tuple[int, int, int]
    source_values: list[int]
    parts: list[str]
    volume_ml: float
    components: int | None
    source: str
    anatomy_group: str | None = None
    peel_layer: int | None = None


def build_case(
    scan: np.ndarray,
    scan_affine: np.ndarray,
    *,
    case_id: str,
    modality: str,
    regions: RegionInput | None = None,
    findings: Sequence[FindingInput] = (),
    spacing_mm: float = 1.0,
    window: DisplayWindow | None = None,
    smoothing_sigma_mm: float = 0.6,
    caveats: Sequence[str] = (),
    input_sha256: dict[str, str] | None = None,
) -> CaseExport:
    """Pack one case. See the module docstring for what goes in the file and why."""
    scan_array = np.asarray(scan)
    if scan_array.ndim != 3:
        raise CaseExportError(f"scan must be 3D, got shape {scan_array.shape}")
    if spacing_mm <= 0:
        raise CaseExportError("spacing_mm must be positive")
    if regions is None and not findings:
        raise CaseExportError("nothing to draw: give a region map, a finding mask, or both")

    grid_shape, grid_affine = _display_grid(scan_array.shape, scan_affine, spacing_mm)
    if window is None:
        window = _percentile_window(scan_array)
    scan_u8 = _to_u8(
        _sample(
            scan_array.astype(np.float32),
            scan_affine,
            grid_shape,
            grid_affine,
            order=1,
            cval=float(scan_array.min()),
        ),
        window,
    )

    entries: list[_Entry] = []
    finding_grids: list[tuple[np.ndarray, dict[int, int]]] = []
    for finding in findings:
        _check_label_volume(finding.mask, "finding mask")
        values = {int(v) for v in np.unique(finding.mask)} - {0}
        missing = values - set(finding.categories)
        if missing:
            raise CaseExportError(
                f"finding mask values {sorted(missing)} have no category; never dropped (rule 4)"
            )
        voxel_ml = _voxel_ml(finding.affine)
        value_to_index: dict[int, int] = {}
        for value in sorted(values):
            category = finding.categories[value]
            if any(e.key == category.key for e in entries):
                raise CaseExportError(f"finding category {category.key!r} given twice")
            region = np.asarray(finding.mask) == value
            _, components = label(region, structure=np.ones((3, 3, 3), dtype=bool))
            entries.append(
                _Entry(
                    index=len(entries) + 1,
                    key=category.key,
                    name=category.name,
                    group="finding",
                    rgb=category.rgb,
                    source_values=[value],
                    parts=[],
                    volume_ml=float(region.sum()) * voxel_ml,
                    components=int(components),
                    source=f"{category.source} Mask: {finding.source_description}",
                )
            )
            value_to_index[value] = entries[-1].index
        sampled = _sample(
            np.asarray(finding.mask), finding.affine, grid_shape, grid_affine, order=0
        )
        finding_grids.append((sampled, value_to_index))

    region_grid: np.ndarray | None = None
    region_lookup: np.ndarray | None = None
    if regions is not None:
        _check_label_volume(regions.labels, "region map")
        region_entries, region_lookup = _region_entries(regions, start=len(entries) + 1)
        entries.extend(region_entries)
        region_grid = _sample(
            np.asarray(regions.labels), regions.affine, grid_shape, grid_affine, order=0
        )

    if len(entries) > 255:
        raise CaseExportError(f"{len(entries)} legend entries do not fit an 8-bit label volume")

    labels_u8 = np.zeros(grid_shape, dtype=np.uint8)
    if region_grid is not None and region_lookup is not None:
        labels_u8 = region_lookup[np.clip(region_grid, 0, len(region_lookup) - 1)].astype(np.uint8)
    for sampled, value_to_index in finding_grids:
        for value, index in value_to_index.items():
            labels_u8[sampled == value] = index

    region_index: np.ndarray | None = None
    peel_layers: list[list[int]] = []
    if region_grid is not None and region_lookup is not None:
        region_index = region_lookup[np.clip(region_grid, 0, len(region_lookup) - 1)]
        peel_layers = _peel_layers(region_index)
        for depth, members in enumerate(peel_layers):
            for entry in entries:
                if entry.index in members:
                    entry.peel_layer = depth

    meshes: list[GltfMesh] = []
    smoothing_notes: dict[str, str] = {}
    shade_sigma_vox = SHADE_SIGMA_MM / spacing_mm
    for entry in entries:
        if entry.group == "finding":
            mask = next(
                (s == v for s, m in finding_grids for v, i in m.items() if i == entry.index)
            )
            context = mask
        else:
            assert region_index is not None
            mask = region_index == entry.index
            deeper = [e.index for e in entries if (e.peel_layer or 0) > (entry.peel_layer or 0)]
            context = mask | np.isin(region_index, deeper)
        surface = _display_surface(mask, grid_affine, smoothing_sigma_mm / spacing_mm)
        if surface is None:
            smoothing_notes[entry.key] = "absent on the display grid (smaller than one voxel)"
            continue
        vertices, faces, voxel_coords, smoothed = surface
        if not smoothed:
            smoothing_notes[entry.key] = "too small to smooth; raw voxel surface shown"
        elif smoothing_sigma_mm > 0:
            vertices = _taubin(vertices, faces)
        meshes.append(
            GltfMesh(
                name=entry.name,
                vertices_ras_mm=vertices,
                faces=faces,
                rgba=(entry.rgb[0] / 255, entry.rgb[1] / 255, entry.rgb[2] / 255, 1.0),
                extras={"legend_index": entry.index, "key": entry.key, "group": entry.group},
                vertex_shade=_crease_shade(context, voxel_coords, shade_sigma_vox),
            )
        )
    if not meshes:
        raise CaseExportError("no structure produced a surface")

    groups_present = []
    for group in (*REGION_GROUPS, OTHER_GROUP):
        if any(e.anatomy_group == group.key for e in entries):
            groups_present.append(
                {
                    "key": group.key,
                    "name": group.name,
                    "source": group.source,
                    "members": group.members,
                }
            )

    all_caveats = list(caveats) + _spacing_caveats(scan_affine)
    manifest: dict[str, Any] = {
        "schema": CASE_SCHEMA,
        "case_id": case_id,
        "modality": modality,
        "disclaimer": DISCLAIMER,
        "caveats": all_caveats,
        "legend": [_entry_dict(e) for e in entries],
        "groups": groups_present,
        "peel_layers": [{"index": i, "entries": members} for i, members in enumerate(peel_layers)],
        "volume": {
            "shape": list(grid_shape),
            "spacing_mm": spacing_mm,
            "origin_ras_mm": [float(v) for v in grid_affine[:3, 3]],
            "affine_ras_mm": [[float(v) for v in row] for row in grid_affine],
            "layout": "C order [i, j, k], k fastest; voxel (i,j,k) at origin + spacing*(i,j,k)",
            "scan_blob": "scan_u8",
            "labels_blob": "labels_u8",
            "window": {"low": window.low, "high": window.high, "method": window.method},
        },
        "provenance": {
            "tool": TOOL_NAME,
            "tool_version": __version__,
            "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "space": "patient native (ADR-011); no template registration",
            "frame": "glTF 2.0: metres, +Y superior, +Z anterior, +X patient left",
            "ras_mm_to_gltf": [[float(v) for v in row] for row in RAS_MM_TO_GLTF],
            "input_sha256": dict(input_sha256 or {}),
            "regions": None
            if regions is None
            else {
                "tool": regions.tool,
                "qc": regions.qc,
                "lut_source": regions.lut.source,
                "lut_sha256": regions.lut.sha256,
            },
            "findings": [f.source_description for f in findings],
            "surface": (
                f"marching cubes at 0.5 on the display grid after a Gaussian of sigma "
                f"{smoothing_sigma_mm} mm, then {TAUBIN_ITERATIONS} Taubin iterations "
                f"(lambda {TAUBIN_LAMBDA}, mu {TAUBIN_MU}) when smoothing is on; structures over "
                f"{COARSE_ABOVE_VOXELS} voxels meshed at step {COARSE_STEP}; crease shading from "
                f"a {SHADE_SIGMA_MM} mm Gaussian; display only, volumes from unsmoothed source "
                "voxels"
            ),
            "peel": (
                "onion peel on the display grid: a structure joins the current layer when at "
                f"least {PEEL_EXPOSED_FRACTION:.0%} of its voxels are on the outer surface of "
                "the structures not yet peeled (6-connected), else the most exposed one does"
            ),
            "groups": "legend groups from MeSH (NLM); see corporea_pipeline/region_groups.py",
            "surface_notes": smoothing_notes,
        },
    }
    glb = write_glb(
        meshes,
        asset_extras={"corporea_case": manifest},
        blobs={"scan_u8": scan_u8.tobytes(order="C"), "labels_u8": labels_u8.tobytes(order="C")},
    )
    return CaseExport(glb=glb, manifest=manifest)


def read_case(glb: bytes) -> tuple[dict[str, Any], np.ndarray, np.ndarray]:
    """The manifest and the two display volumes, as the viewer would see them."""
    _, extras = read_glb(glb)
    manifest = extras.get("corporea_case")
    if not manifest or manifest.get("schema") != CASE_SCHEMA:
        raise CaseExportError("not a Corporea case file")
    blobs = read_glb_blobs(glb)
    shape = tuple(manifest["volume"]["shape"])
    scan = np.frombuffer(blobs["scan_u8"], dtype=np.uint8).reshape(shape)
    labels = np.frombuffer(blobs["labels_u8"], dtype=np.uint8).reshape(shape)
    return manifest, scan, labels


def assert_case_orientation(
    glb: bytes, markers: tuple[PhantomMarker, ...], tolerance_mm: float = 1.0
) -> None:
    """Rule 5 on both halves of an exported phantom case: the meshes and the display volume.

    Markers are matched to legend entries through ``parts``, the lookup-table names, so the
    check does not depend on how a display name was formatted.
    """
    meshes, _ = read_glb(glb)
    manifest, _, labels = read_case(glb)
    affine = np.asarray(manifest["volume"]["affine_ras_mm"], dtype=np.float64)
    failures = []
    for marker in markers:
        entry = next((e for e in manifest["legend"] if marker.label in e["parts"]), None)
        if entry is None:
            failures.append(f"{marker.label}: not in the legend")
            continue
        mesh = next(
            (m for m in meshes if (m.extras or {}).get("legend_index") == entry["index"]), None
        )
        voxels = np.argwhere(labels == entry["index"])
        if mesh is None or voxels.size == 0:
            failures.append(f"{marker.label}: missing from the meshes or the display volume")
            continue
        mesh_centre = (mesh.vertices_ras_mm.min(axis=0) + mesh.vertices_ras_mm.max(axis=0)) / 2
        volume_centre = (affine @ np.append(voxels.mean(axis=0), 1.0))[:3]
        for where, centre in (("mesh", mesh_centre), ("display volume", volume_centre)):
            point = WorldPoint(float(centre[0]), float(centre[1]), float(centre[2]))
            observed = pole_of(point, marker.axis, tolerance_mm)
            if observed is not marker.expected_pole:
                failures.append(
                    f"{marker.label}: expected {marker.expected_pole.value}, the {where} puts it "
                    f"{observed.value}"
                )
    if failures:
        raise OrientationError("case orientation failed:\n" + "\n".join(failures))


def _display_grid(
    shape: tuple[int, ...], affine: np.ndarray, spacing_mm: float
) -> tuple[tuple[int, int, int], np.ndarray]:
    low, high = world_bounding_box((int(shape[0]), int(shape[1]), int(shape[2])), affine)
    lo = np.array([low.x, low.y, low.z])
    hi = np.array([high.x, high.y, high.z])
    counts = np.floor((hi - lo) / spacing_mm + 1e-6).astype(int) + 1
    if int(np.prod(counts)) > MAX_DISPLAY_VOXELS:
        raise CaseExportError(
            f"display grid {tuple(counts)} exceeds {MAX_DISPLAY_VOXELS} voxels; use a larger "
            "spacing_mm"
        )
    grid = np.eye(4)
    grid[:3, :3] *= spacing_mm
    grid[:3, 3] = lo
    return (int(counts[0]), int(counts[1]), int(counts[2])), grid


def _sample(
    data: np.ndarray,
    affine: np.ndarray,
    shape: tuple[int, int, int],
    grid_affine: np.ndarray,
    *,
    order: int,
    cval: float = 0.0,
) -> np.ndarray:
    combined = np.linalg.inv(np.asarray(affine, dtype=np.float64)) @ grid_affine
    source = data if order == 1 else data.astype(np.int32, copy=False)
    out = affine_transform(
        source,
        matrix=combined[:3, :3],
        offset=combined[:3, 3],
        output_shape=shape,
        order=order,
        mode="constant",
        cval=cval,
        prefilter=False,
    )
    return np.asarray(out)


def _percentile_window(scan: np.ndarray) -> DisplayWindow:
    values = scan[scan > scan.min()]
    if values.size == 0:
        values = scan.reshape(-1)
    low, high = (float(v) for v in np.percentile(values, [0.5, 99.5]))
    if high <= low:
        high = low + 1.0
    return DisplayWindow(low, high, "0.5th to 99.5th percentile of non-background voxels")


def _to_u8(values: np.ndarray, window: DisplayWindow) -> np.ndarray:
    scaled = (values.astype(np.float32) - window.low) / (window.high - window.low)
    return np.clip(np.rint(scaled * 255.0), 0, 255).astype(np.uint8)


def _check_label_volume(array: np.ndarray, what: str) -> None:
    a = np.asarray(array)
    if a.ndim != 3:
        raise CaseExportError(f"{what} must be 3D, got shape {a.shape}")
    if not np.issubdtype(a.dtype, np.integer):
        raise CaseExportError(f"{what} must be integer, got {a.dtype}; resample labels NEAREST")


def _voxel_ml(affine: np.ndarray) -> float:
    return abs(float(np.linalg.det(np.asarray(affine, dtype=np.float64)[:3, :3]))) / 1000.0


def _region_entries(regions: RegionInput, start: int) -> tuple[list[_Entry], np.ndarray]:
    labels = np.asarray(regions.labels)
    present, counts = np.unique(labels, return_counts=True)
    voxel_ml = _voxel_ml(regions.affine)
    unknown = [int(v) for v in present if v != 0 and int(v) not in regions.lut]
    if unknown:
        raise CaseExportError(
            f"region labels {unknown} are not in the colour table {regions.lut.source}"
        )
    groups: dict[tuple[str, tuple[int, int, int]], list[tuple[int, int]]] = {}
    for value, count in zip(present.tolist(), counts.tolist(), strict=True):
        if value == 0:
            continue
        lut_entry = regions.lut[int(value)]
        groups.setdefault((base_structure_name(lut_entry.name), lut_entry.rgb), []).append(
            (int(value), int(count))
        )
    base_counts: dict[str, int] = {}
    for name, _ in groups:
        base_counts[name] = base_counts.get(name, 0) + 1
    entries: list[_Entry] = []
    for (name, rgb), members in sorted(groups.items()):
        # Left and right copies with different table colours stay separate entries, and then
        # the table's own full name says which side each is.
        shown = name if base_counts[name] == 1 else regions.lut[members[0][0]].name
        entries.append(
            _Entry(
                index=start + len(entries),
                key="region-" + "-".join(str(v) for v, _ in members),
                name=shown.replace("-", " ").replace("_", " "),
                group="region",
                rgb=rgb,
                source_values=[v for v, _ in members],
                parts=[regions.lut[v].name for v, _ in members],
                volume_ml=sum(c for _, c in members) * voxel_ml,
                components=None,
                source=f"{regions.tool}; names and colours from {regions.lut.source}",
                anatomy_group=group_for(name).key,
            )
        )
    lookup = np.zeros(int(present.max()) + 1, dtype=np.uint8)
    for entry in entries:
        lookup[entry.source_values] = entry.index
    return entries, lookup


def _peel_layers(index: np.ndarray) -> list[list[int]]:
    """Onion layers of legend indices, outermost first. See PEEL_EXPOSED_FRACTION."""
    alive = index > 0
    remaining = {int(v) for v in np.unique(index[alive])}
    size = int(index.max()) + 1
    structure = generate_binary_structure(3, 1)
    layers: list[list[int]] = []
    while remaining:
        exposed = alive & ~binary_erosion(alive, structure=structure, border_value=0)
        on_surface = np.bincount(index[exposed], minlength=size)
        total = np.bincount(index[alive], minlength=size)
        fraction = {v: on_surface[v] / total[v] for v in remaining if total[v] > 0}
        pick = sorted(v for v, f in fraction.items() if f >= PEEL_EXPOSED_FRACTION)
        if not pick:
            pick = [max(fraction, key=lambda v: fraction[v])] if fraction else sorted(remaining)
        layers.append(pick)
        alive &= ~np.isin(index, pick)
        remaining -= set(pick)
    return layers


def _taubin(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Taubin smoothing: alternating shrink and inflate steps, so the surface keeps its size."""
    n = len(vertices)
    i = np.concatenate(
        [faces[:, 0], faces[:, 1], faces[:, 2], faces[:, 1], faces[:, 2], faces[:, 0]]
    )
    j = np.concatenate(
        [faces[:, 1], faces[:, 2], faces[:, 0], faces[:, 0], faces[:, 1], faces[:, 2]]
    )
    adjacency = coo_matrix((np.ones(len(i)), (i, j)), shape=(n, n)).tocsr()
    adjacency.data[:] = 1.0
    degree = np.asarray(adjacency.sum(axis=1)).ravel()
    degree[degree == 0] = 1.0
    average = diags(1.0 / degree) @ adjacency
    out = vertices.copy()
    for _ in range(TAUBIN_ITERATIONS):
        out = out + TAUBIN_LAMBDA * (average @ out - out)
        out = out + TAUBIN_MU * (average @ out - out)
    return out


def _crease_shade(context: np.ndarray, voxel_coords: np.ndarray, sigma_vox: float) -> np.ndarray:
    """One grey value per vertex: darker where more of ``context`` surrounds the vertex."""
    lo = np.maximum(np.floor(voxel_coords.min(0)).astype(int) - int(3 * sigma_vox) - 2, 0)
    hi = np.minimum(
        np.ceil(voxel_coords.max(0)).astype(int) + int(3 * sigma_vox) + 3, context.shape
    )
    crop = context[lo[0] : hi[0], lo[1] : hi[1], lo[2] : hi[2]].astype(np.float32)
    field = gaussian_filter(crop, sigma=sigma_vox)
    occupancy = map_coordinates(field, (voxel_coords - lo).T, order=1, mode="nearest")
    return np.clip(1.0 - SHADE_STRENGTH * (occupancy - 0.5), SHADE_MIN, 1.0)


def _display_surface(
    mask: np.ndarray, affine: np.ndarray, sigma_vox: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray, bool] | None:
    if not mask.any():
        return None
    idx = np.argwhere(mask)
    pad = int(np.ceil(3 * sigma_vox)) + 2
    lo = np.maximum(idx.min(0) - pad, 0)
    hi = np.minimum(idx.max(0) + pad + 1, mask.shape)
    crop = np.zeros(tuple(int(v) for v in hi - lo + 2), dtype=np.float32)
    crop[1:-1, 1:-1, 1:-1] = mask[lo[0] : hi[0], lo[1] : hi[1], lo[2] : hi[2]]
    smoothed = True
    field = gaussian_filter(crop, sigma=sigma_vox) if sigma_vox > 0 else crop
    if field.max() <= 0.5:
        field, smoothed = crop, False
    step = COARSE_STEP if smoothed and int(mask.sum()) > COARSE_ABOVE_VOXELS else 1
    vertices, faces, _, _ = marching_cubes(field, level=0.5, step_size=step)
    voxel = vertices.astype(np.float64) - 1.0 + lo
    ras = (np.column_stack([voxel, np.ones(len(voxel))]) @ affine.T)[:, :3]
    faces = np.asarray(faces, dtype=np.int64)
    if signed_volume_mm3(ras, faces) < 0:
        faces = faces[:, ::-1].copy()
    return ras, faces, voxel, smoothed


def _spacing_caveats(affine: np.ndarray) -> list[str]:
    spacing = voxel_sizes_mm(affine)
    if max(spacing) >= 2.0 * min(spacing):
        return [
            f"This scan's voxels are {min(spacing):.2g} to {max(spacing):.2g} mm, so detail "
            f"between its thickest slices is interpolated for display."
        ]
    return []


def _entry_dict(entry: _Entry) -> dict[str, Any]:
    return {
        "index": entry.index,
        "key": entry.key,
        "name": entry.name,
        "group": entry.group,
        "rgb": list(entry.rgb),
        "source_values": entry.source_values,
        "parts": entry.parts,
        "volume_ml": round(entry.volume_ml, 3),
        "components": entry.components,
        "visible_by_default": not any(p in HIDDEN_BY_DEFAULT for p in entry.parts),
        "anatomy_group": entry.anatomy_group,
        "peel_layer": entry.peel_layer,
        "source": entry.source,
    }


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
