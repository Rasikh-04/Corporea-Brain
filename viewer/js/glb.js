// Reads a Corporea case file (GLB) into plain arrays. No three.js here, so it runs under
// `node --test` as well as in the browser.
//
// The file format is written by pipeline/corporea_pipeline/case_export.py. This reader only
// unpacks it: every name, colour and number shown in the viewer comes from the file
// (ADR-009, ADR-012: the viewer computes nothing).

const MAGIC = 0x46546c67; // "glTF"
const CHUNK_JSON = 0x4e4f534a;
const CHUNK_BIN = 0x004e4942;
export const CASE_SCHEMA = "corporea-case/1";

export function parseGlb(buffer) {
  const view = new DataView(buffer);
  if (buffer.byteLength < 20 || view.getUint32(0, true) !== MAGIC) {
    throw new Error("This is not a GLB file.");
  }
  if (view.getUint32(4, true) !== 2 || view.getUint32(8, true) !== buffer.byteLength) {
    throw new Error("Unsupported glTF version, or the file is truncated.");
  }
  const jsonLength = view.getUint32(12, true);
  if (view.getUint32(16, true) !== CHUNK_JSON) throw new Error("First chunk is not JSON.");
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, jsonLength)));
  const binHeader = 20 + jsonLength;
  const binLength = view.getUint32(binHeader, true);
  if (view.getUint32(binHeader + 4, true) !== CHUNK_BIN) throw new Error("Second chunk is not BIN.");
  return { json, binOffset: binHeader + 8, binLength };
}

function accessorArray(buffer, glb, index, Type, width) {
  const accessor = glb.json.accessors[index];
  const bufferView = glb.json.bufferViews[accessor.bufferView];
  const offset = glb.binOffset + (bufferView.byteOffset || 0) + (accessor.byteOffset || 0);
  return new Type(buffer, offset, accessor.count * width);
}

export function readCase(buffer) {
  const glb = parseGlb(buffer);
  const extras = (glb.json.asset && glb.json.asset.extras) || {};
  const manifest = extras.corporea_case;
  if (!manifest || manifest.schema !== CASE_SCHEMA) {
    throw new Error("This GLB is not a Corporea case file (no case manifest inside).");
  }
  const meshes = glb.json.nodes.map((node) => {
    if (node.matrix || node.translation || node.rotation || node.scale) {
      throw new Error(`Node ${node.name} carries a transform this viewer does not apply.`);
    }
    const primitive = glb.json.meshes[node.mesh].primitives[0];
    const material = glb.json.materials[primitive.material];
    return {
      name: node.name,
      extras: node.extras || {},
      positions: accessorArray(buffer, glb, primitive.attributes.POSITION, Float32Array, 3),
      normals: accessorArray(buffer, glb, primitive.attributes.NORMAL, Float32Array, 3),
      indices: accessorArray(buffer, glb, primitive.indices, Uint32Array, 1),
      // Crease shading, grey RGBA bytes per vertex; absent in files without it.
      shade:
        primitive.attributes.COLOR_0 === undefined
          ? null
          : accessorArray(buffer, glb, primitive.attributes.COLOR_0, Uint8Array, 4),
      rgba: material.pbrMetallicRoughness.baseColorFactor,
    };
  });
  const blobs = extras.corporea_blobs || {};
  const blob = (name) => {
    const bufferView = glb.json.bufferViews[blobs[name]];
    return new Uint8Array(buffer, glb.binOffset + (bufferView.byteOffset || 0), bufferView.byteLength);
  };
  const volume = manifest.volume;
  const [ni, nj, nk] = volume.shape;
  const scan = blob(volume.scan_blob);
  const labels = blob(volume.labels_blob);
  if (scan.length !== ni * nj * nk || labels.length !== ni * nj * nk) {
    throw new Error("The display volume does not match its declared shape.");
  }
  return { manifest, meshes, scan, labels };
}
