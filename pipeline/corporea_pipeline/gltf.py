"""A minimal binary glTF (GLB) writer and reader for labelled surface meshes.

The Step 1 guide names glTF/GLB as the default export: it keeps colours, opacity, names and
hierarchy, and it opens in web viewers, VR runtimes and Blender. This module writes exactly
the subset we need (one triangle mesh per named node, one material per mesh) and reads that
same subset back, so the orientation round-trip test can load the exported file and check
where each structure landed.

Why our own writer rather than a library
----------------------------------------
The format is small and fully specified: a 12-byte header, a JSON chunk and a binary chunk.
Writing that subset is about a hundred lines of numpy, it adds no dependency to the commit
gate (``pipeline/requirements-ci.txt`` is held identical to the lock by a test, and the lock
is built on the pipeline's Python 3.12 environment), and every byte is auditable here. The
tests cross-check the output against an independent reader when one is installed.

The coordinate frame, stated once
---------------------------------
Pipeline geometry is NIfTI RAS+ millimetres: +x patient right, +y anterior, +z superior.
glTF 2.0 is right-handed, metres, +Y up, and "the front of an asset faces +Z". For a head
facing the viewer that makes +X the patient's left. So:

    glTF X = -x_RAS / 1000      (patient left)
    glTF Y = +z_RAS / 1000      (superior is up)
    glTF Z = +y_RAS / 1000      (anterior faces the viewer)

The linear part has determinant +1e-9: a rotation times a positive scale, never a
reflection. A reflection here is precisely the bug that puts the left hemisphere on the
right, and ``test_frame_is_a_rotation_not_a_mirror`` asserts it cannot happen silently.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any, Final

import numpy as np

__all__ = [
    "RAS_MM_TO_GLTF",
    "GLTF_TO_RAS_MM",
    "GltfMesh",
    "GltfError",
    "ras_to_gltf",
    "gltf_to_ras",
    "write_glb",
    "read_glb",
    "read_glb_blobs",
    "BLOBS_EXTRAS_KEY",
]

# Where ``write_glb`` records the buffer view index of each named raw blob. A blob is a
# buffer view no accessor points at, which glTF 2.0 permits; generic viewers skip it, and
# our viewer reads the display volume out of it.
BLOBS_EXTRAS_KEY: Final[str] = "corporea_blobs"

RAS_MM_TO_GLTF: Final[np.ndarray] = (
    np.array(
        [
            [-1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0],
            [0.0, 1.0, 0.0],
        ]
    )
    / 1000.0
)
RAS_MM_TO_GLTF.flags.writeable = False

GLTF_TO_RAS_MM: Final[np.ndarray] = np.linalg.inv(RAS_MM_TO_GLTF)
GLTF_TO_RAS_MM.flags.writeable = False

_MAGIC: Final[int] = 0x46546C67  # "glTF"
_VERSION: Final[int] = 2
_CHUNK_JSON: Final[int] = 0x4E4F534A  # "JSON"
_CHUNK_BIN: Final[int] = 0x004E4942  # "BIN\0"
_FLOAT: Final[int] = 5126
_UINT32: Final[int] = 5125
_UBYTE: Final[int] = 5121
_ARRAY_BUFFER: Final[int] = 34962
_ELEMENT_ARRAY_BUFFER: Final[int] = 34963


class GltfError(ValueError):
    """The bytes are not a GLB this module wrote, or the mesh cannot be written."""


@dataclass(frozen=True)
class GltfMesh:
    """One named, coloured triangle mesh, in RAS+ millimetres.

    The frame conversion happens inside ``write_glb`` and ``read_glb`` and nowhere else, so
    callers only ever see patient millimetres. ``rgba`` components are in [0, 1]; alpha
    below 1 is written with ``alphaMode: BLEND``.

    ``vertex_shade``, when given, is one value in [0, 1] per vertex, written as ``COLOR_0``
    (grey, normalised bytes). glTF multiplies ``COLOR_0`` into the base colour, so any viewer
    shows the same shading: darker in creases, the material colour on open surface.
    """

    name: str
    vertices_ras_mm: np.ndarray  # (n, 3) float
    faces: np.ndarray  # (m, 3) int, counter-clockwise seen from outside
    rgba: tuple[float, float, float, float]
    extras: dict[str, Any] | None = None
    vertex_shade: np.ndarray | None = None


def ras_to_gltf(points_ras_mm: np.ndarray) -> np.ndarray:
    """Map RAS+ millimetre points to glTF metres. See the module docstring."""
    return np.asarray(points_ras_mm, dtype=np.float64) @ RAS_MM_TO_GLTF.T


def gltf_to_ras(points_gltf: np.ndarray) -> np.ndarray:
    """Inverse of ``ras_to_gltf``."""
    return np.asarray(points_gltf, dtype=np.float64) @ GLTF_TO_RAS_MM.T


def write_glb(
    meshes: list[GltfMesh],
    asset_extras: dict[str, Any] | None = None,
    blobs: dict[str, bytes] | None = None,
) -> bytes:
    """Serialise ``meshes`` to GLB bytes. Each mesh becomes one named node.

    ``blobs`` are raw byte strings stored as buffer views with no accessor, each starting on a
    16-byte boundary so a reader can view them as any typed array. Their indices are recorded
    under ``asset.extras[BLOBS_EXTRAS_KEY]``.
    """
    if not meshes:
        raise GltfError("refusing to write a GLB with no meshes in it")
    if asset_extras and BLOBS_EXTRAS_KEY in asset_extras:
        raise GltfError(f"asset extras may not set {BLOBS_EXTRAS_KEY!r}; pass blobs instead")

    binary = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    gl_meshes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

    def add_view(payload: bytes, target: int) -> int:
        while len(binary) % 4:
            binary.append(0)
        buffer_views.append(
            {"buffer": 0, "byteOffset": len(binary), "byteLength": len(payload), "target": target}
        )
        binary.extend(payload)
        return len(buffer_views) - 1

    for mesh in meshes:
        vertices = np.asarray(mesh.vertices_ras_mm, dtype=np.float64)
        faces = np.asarray(mesh.faces)
        _validate_mesh(mesh.name, vertices, faces, mesh.rgba)

        positions = ras_to_gltf(vertices).astype(np.float32)
        normals = _vertex_normals(positions.astype(np.float64), faces).astype(np.float32)
        indices = faces.astype(np.uint32).reshape(-1)

        position_accessor = len(accessors)
        accessors.append(
            {
                "bufferView": add_view(positions.tobytes(), _ARRAY_BUFFER),
                "componentType": _FLOAT,
                "count": int(positions.shape[0]),
                "type": "VEC3",
                "min": [float(v) for v in positions.min(axis=0)],
                "max": [float(v) for v in positions.max(axis=0)],
            }
        )
        accessors.append(
            {
                "bufferView": add_view(normals.tobytes(), _ARRAY_BUFFER),
                "componentType": _FLOAT,
                "count": int(normals.shape[0]),
                "type": "VEC3",
            }
        )
        accessors.append(
            {
                "bufferView": add_view(indices.tobytes(), _ELEMENT_ARRAY_BUFFER),
                "componentType": _UINT32,
                "count": int(indices.shape[0]),
                "type": "SCALAR",
            }
        )

        attributes = {"POSITION": position_accessor, "NORMAL": position_accessor + 1}
        if mesh.vertex_shade is not None:
            shade = np.asarray(mesh.vertex_shade, dtype=np.float64).reshape(-1)
            if shade.shape[0] != positions.shape[0] or not np.all((shade >= 0) & (shade <= 1)):
                raise GltfError(f"mesh {mesh.name!r}: vertex_shade must be one [0, 1] per vertex")
            grey = np.rint(shade * 255).astype(np.uint8)
            rgba_bytes = np.column_stack([grey, grey, grey, np.full_like(grey, 255)])
            attributes["COLOR_0"] = len(accessors)
            accessors.append(
                {
                    "bufferView": add_view(rgba_bytes.tobytes(), _ARRAY_BUFFER),
                    "componentType": _UBYTE,
                    "normalized": True,
                    "count": int(rgba_bytes.shape[0]),
                    "type": "VEC4",
                }
            )

        red, green, blue, alpha = (float(c) for c in mesh.rgba)
        materials.append(
            {
                "name": mesh.name,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [red, green, blue, alpha],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.8,
                },
                "alphaMode": "BLEND" if alpha < 1.0 else "OPAQUE",
                "doubleSided": False,
            }
        )
        gl_meshes.append(
            {
                "name": mesh.name,
                "primitives": [
                    {
                        "attributes": attributes,
                        "indices": position_accessor + 2,
                        "material": len(materials) - 1,
                        "mode": 4,
                    }
                ],
            }
        )
        node: dict[str, Any] = {"name": mesh.name, "mesh": len(gl_meshes) - 1}
        if mesh.extras:
            node["extras"] = mesh.extras
        nodes.append(node)

    blob_views: dict[str, int] = {}
    for name, payload in (blobs or {}).items():
        while len(binary) % 16:
            binary.append(0)
        buffer_views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(payload)})
        binary.extend(payload)
        blob_views[name] = len(buffer_views) - 1

    while len(binary) % 4:
        binary.append(0)

    extras = dict(asset_extras or {})
    if blob_views:
        extras[BLOBS_EXTRAS_KEY] = blob_views

    document: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "corporea_pipeline.gltf"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": gl_meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(binary)}],
    }
    if extras:
        document["asset"]["extras"] = extras

    json_bytes = json.dumps(document, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * (-len(json_bytes) % 4)

    total = 12 + 8 + len(json_bytes) + 8 + len(binary)
    out = bytearray(struct.pack("<III", _MAGIC, _VERSION, total))
    out += struct.pack("<II", len(json_bytes), _CHUNK_JSON) + json_bytes
    out += struct.pack("<II", len(binary), _CHUNK_BIN) + binary
    return bytes(out)


def read_glb(data: bytes) -> tuple[list[GltfMesh], dict[str, Any]]:
    """Parse GLB bytes written by ``write_glb`` back into RAS+ millimetre meshes.

    Returns the meshes and the asset ``extras`` (the provenance record). Node transforms are
    not supported, because ``write_glb`` never writes one: a node that carries one was not
    written here, and silently ignoring it would misplace the mesh.
    """
    document, binary = _split_glb(data)

    def accessor_array(index: int, dtype: type, width: int) -> np.ndarray:
        accessor = document["accessors"][index]
        view = document["bufferViews"][accessor["bufferView"]]
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        count = accessor["count"] * width
        array: np.ndarray = np.frombuffer(binary, dtype=dtype, count=count, offset=start)
        return array.reshape(-1, width) if width > 1 else array

    meshes: list[GltfMesh] = []
    for node in document["nodes"]:
        if any(key in node for key in ("matrix", "translation", "rotation", "scale")):
            raise GltfError(f"node {node.get('name')!r} carries a transform this reader ignores")
        gl_mesh = document["meshes"][node["mesh"]]
        primitive = gl_mesh["primitives"][0]
        positions = accessor_array(primitive["attributes"]["POSITION"], np.float32, 3)
        indices = accessor_array(primitive["indices"], np.uint32, 1).reshape(-1, 3)
        material = document["materials"][primitive["material"]]
        rgba = material["pbrMetallicRoughness"]["baseColorFactor"]
        meshes.append(
            GltfMesh(
                name=node["name"],
                vertices_ras_mm=gltf_to_ras(positions.astype(np.float64)),
                faces=indices.astype(np.int64),
                rgba=(float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3])),
                extras=node.get("extras"),
            )
        )
    return meshes, document["asset"].get("extras", {})


def read_glb_blobs(data: bytes) -> dict[str, bytes]:
    """The raw blobs ``write_glb`` stored, by name. Empty when the file carries none."""
    document, binary = _split_glb(data)
    names = document["asset"].get("extras", {}).get(BLOBS_EXTRAS_KEY, {})
    out: dict[str, bytes] = {}
    for name, index in names.items():
        view = document["bufferViews"][index]
        start = view.get("byteOffset", 0)
        out[name] = bytes(binary[start : start + view["byteLength"]])
    return out


def _split_glb(data: bytes) -> tuple[dict[str, Any], bytes]:
    if len(data) < 20:
        raise GltfError("too short to be a GLB")
    magic, version, total = struct.unpack_from("<III", data, 0)
    if magic != _MAGIC or version != _VERSION or total != len(data):
        raise GltfError("not a glTF 2.0 binary, or the length header disagrees with the file")

    json_length, json_type = struct.unpack_from("<II", data, 12)
    if json_type != _CHUNK_JSON:
        raise GltfError("first chunk is not JSON")
    document: dict[str, Any] = json.loads(data[20 : 20 + json_length].decode("utf-8"))
    bin_offset = 20 + json_length
    bin_length, bin_type = struct.unpack_from("<II", data, bin_offset)
    if bin_type != _CHUNK_BIN:
        raise GltfError("second chunk is not BIN")
    return document, data[bin_offset + 8 : bin_offset + 8 + bin_length]


def _validate_mesh(
    name: str,
    vertices: np.ndarray,
    faces: np.ndarray,
    rgba: tuple[float, float, float, float],
) -> None:
    if vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.shape[0] == 0:
        raise GltfError(f"mesh {name!r}: vertices must be a non-empty (n, 3) array")
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.shape[0] == 0:
        raise GltfError(f"mesh {name!r}: faces must be a non-empty (m, 3) array")
    if faces.min() < 0 or faces.max() >= vertices.shape[0]:
        raise GltfError(f"mesh {name!r}: a face indexes a vertex that does not exist")
    if not np.all(np.isfinite(vertices)):
        raise GltfError(f"mesh {name!r}: non-finite vertex coordinates")
    if len(rgba) != 4 or not all(0.0 <= float(c) <= 1.0 for c in rgba):
        raise GltfError(f"mesh {name!r}: rgba must be four values in [0, 1], got {rgba}")


def _vertex_normals(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Area-weighted vertex normals from the face winding, unit length.

    Computed in the output frame from the winding, rather than carried through from the
    surface extractor, so they cannot disagree with the faces after any frame change.
    """
    a, b, c = (vertices[faces[:, k]] for k in range(3))
    face_normals = np.cross(b - a, c - a)
    normals = np.zeros_like(vertices)
    for k in range(3):
        np.add.at(normals, faces[:, k], face_normals)
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0.0] = 1.0
    return normals / lengths
