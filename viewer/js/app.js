// Corporea case viewer: shows one case file, computes nothing (ADR-009, ADR-012).
//
// Two modes over the same file:
// - 3D model: solid coloured surfaces. "Peel away layers" fades the outermost layer, then the
//   next, until the core is showing; the layers come from the file. Three sliders cut the
//   model; each cut face is filled with the colours of that slice.
// - Scan view: the patient's own scan on three movable slices in 3D, with the same colours
//   optionally laid over it.
// Every name, colour, group, layer and number comes from the file's manifest.
//
// Why surfaces are opaque unless they are being peeled: several see-through shells drawn over
// one another have to be sorted by distance, and the order changes as the model turns, so
// structures appeared and vanished while rotating. Opaque surfaces need no sorting. Only the
// one layer that is fading is transparent, and it is always drawn last.

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { readCase } from "./glb.js";
import { activeLayers, layerOpacity, peelState, peelableCount } from "./peel.js";
import {
  AXES,
  axisRange,
  cutPlane,
  labelAtRas,
  rasToView,
  sliceImage,
  sliceIndex,
  sliceQuad,
  viewToRas,
} from "./volume.js";

const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const svgIcon = (id, className) => {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  if (className) svg.setAttribute("class", className);
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
};

// ---- renderer, scene, camera, light ------------------------------------------------------
const canvas = $("view");
const renderer = new THREE.WebGLRenderer({
  canvas,
  antialias: true,
  alpha: true,
  preserveDrawingBuffer: true,
});
renderer.setPixelRatio(window.devicePixelRatio);
renderer.localClippingEnabled = true;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(35, 1, 1, 5000);
const controls = new OrbitControls(camera, canvas);
scene.add(camera);

// Soft sky/ground fill, a key light over the viewer's shoulder, and a cool rim light from
// behind that outlines each structure's silhouette. All ride with the camera.
scene.add(new THREE.HemisphereLight(0xffffff, 0x2d313b, 1.15));
const key = new THREE.DirectionalLight(0xffffff, 1.9);
key.position.set(0.45, 0.75, 1);
key.target.position.set(0, 0, -1);
const rim = new THREE.DirectionalLight(0xc8d8ff, 0.9);
rim.position.set(-0.3, 0.4, -2);
rim.target.position.set(0, 0, 0);
camera.add(key, key.target, rim, rim.target);

let needsRender = true;
const requestRender = () => (needsRender = true);
controls.addEventListener("change", requestRender);
function loop() {
  if (needsRender) {
    needsRender = false;
    renderer.render(scene, camera);
  }
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);
// The controls card sits over the right of the stage, so the view is shifted left by half
// its width: the model is centred in the space the reader can actually see.
function fitView() {
  const { clientWidth: w, clientHeight: h } = canvas;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  const card = document.getElementById("controls");
  const shift = card && !card.hidden ? Math.min(card.offsetWidth / 2, w / 6) : 0;
  if (shift) camera.setViewOffset(w, h, shift, 0, w, h);
  else camera.clearViewOffset();
  camera.updateProjectionMatrix();
  requestRender();
}
new ResizeObserver(fitView).observe(canvas);

// ---- state ------------------------------------------------------------------------------
let current = null; // { manifest, scan, labels, volume }
const state = {
  mode: "model",
  peel: 0,
  cuts: [null, null, null], // per axis: { mm, flipped } in model mode
  slices: [0, 0, 0], // per axis: mm, in scan mode
  visible: new Uint8Array(256),
  overlayOn: true,
  overlay: 0.45,
  findings3d: true,
  xray: true, // findings drawn faintly through the anatomy in front of them
};
const colours = new Uint8Array(256 * 3);
const isFinding = new Uint8Array(256);

const meshGroup = new THREE.Group();
meshGroup.scale.setScalar(1000); // the file is in glTF metres; the scene works in millimetres
scene.add(meshGroup);
const meshesByIndex = new Map();
const caps = [];
const slicePlanes = [];
const markers = new THREE.Group();
scene.add(markers);

// ---- materials ---------------------------------------------------------------------------
// Darken each surface towards its silhouette, so overlapping structures read as separate
// shapes. Purely how light is drawn; nothing about the anatomy is computed.
function addEdgeShading(material, strength) {
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uEdge = { value: strength };
    shader.fragmentShader = shader.fragmentShader
      .replace("#include <common>", "#include <common>\nuniform float uEdge;")
      .replace(
        "#include <normal_fragment_maps>",
        [
          "#include <normal_fragment_maps>",
          "float edgeTerm = pow(1.0 - abs(dot(normal, normalize(vViewPosition))), 2.2);",
          "diffuseColor.rgb *= mix(1.0, uEdge, edgeTerm);",
        ].join("\n"),
      );
  };
  material.customProgramCacheKey = () => `edge-${strength}`;
}

function addMesh(source, entry) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(source.positions, 3));
  geometry.setAttribute("normal", new THREE.BufferAttribute(source.normals, 3));
  if (source.shade) geometry.setAttribute("color", new THREE.BufferAttribute(source.shade, 4, true));
  geometry.setIndex(new THREE.BufferAttribute(source.indices, 1));
  const finding = source.extras.group === "finding";
  const layer = entry && entry.peel_layer != null ? entry.peel_layer : 0;
  const colour = new THREE.Color().setRGB(source.rgba[0], source.rgba[1], source.rgba[2], THREE.SRGBColorSpace);
  const material = new THREE.MeshStandardMaterial({
    color: colour,
    roughness: 0.55,
    metalness: 0,
    side: THREE.DoubleSide,
    vertexColors: Boolean(source.shade),
    // Deeper layers are pushed back a hair, so where two surfaces nearly touch the outer one
    // always wins instead of the two flickering through each other.
    polygonOffset: true,
    polygonOffsetFactor: finding ? -1 : layer,
    polygonOffsetUnits: finding ? -1 : layer,
    emissive: finding ? colour.clone().multiplyScalar(0.3) : new THREE.Color(0x000000),
  });
  addEdgeShading(material, finding ? 0.7 : 0.45);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.userData = { index: source.extras.legend_index, finding, baseEmissive: material.emissive.clone() };
  meshGroup.add(mesh);
  meshesByIndex.set(source.extras.legend_index, mesh);
  if (finding) {
    // A finding is usually inside the brain, so solid anatomy would hide it until peeled.
    // Missing a finding is the failure that matters most (rule 4), so it is also drawn as a
    // faint ghost through everything in front of it, and the solid copy shows where it is
    // in plain view.
    const ghost = new THREE.Mesh(
      geometry,
      new THREE.MeshBasicMaterial({
        // Lightened, so a red finding still stands out against the red-toned cortex.
        color: colour.clone().lerp(new THREE.Color(0xffffff), 0.3),
        transparent: true,
        opacity: 0.65,
        depthTest: false,
        depthWrite: false,
      }),
    );
    ghost.renderOrder = 50;
    meshGroup.add(ghost);
    mesh.userData.ghost = ghost;
  }
}

function makeQuad(isCap) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(12), 3));
  geometry.setAttribute("uv", new THREE.BufferAttribute(new Float32Array(8), 2));
  geometry.setIndex([0, 1, 2, 0, 2, 3]);
  const material = new THREE.MeshBasicMaterial({
    map: new THREE.DataTexture(new Uint8Array(4), 1, 1, THREE.RGBAFormat),
    side: THREE.DoubleSide,
    transparent: isCap,
    alphaTest: isCap ? 0.5 : 0,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.renderOrder = 5;
  mesh.userData = { isCap };
  mesh.visible = false;
  scene.add(mesh);
  return mesh;
}

function setQuad(quad, axis, mm, mode, shownMask) {
  const { volume, scan, labels } = current;
  const geometry = sliceQuad(volume, axis, mm);
  quad.geometry.attributes.position.array.set(geometry.positions);
  quad.geometry.attributes.position.needsUpdate = true;
  quad.geometry.attributes.uv.array.set(geometry.uvs);
  quad.geometry.attributes.uv.needsUpdate = true;
  quad.geometry.computeBoundingSphere();
  const image = sliceImage(volume, scan, labels, axis, sliceIndex(volume, axis, mm), {
    mode,
    colours,
    visible: shownMask,
    overlay: state.overlayOn ? state.overlay : 0,
    findingOverlay: state.overlayOn ? Math.max(0.85, state.overlay) : 0,
    isFinding,
  });
  const old = quad.material.map;
  if (old.image.width === image.width && old.image.height === image.height) {
    old.image.data.set(image.data);
    old.needsUpdate = true;
  } else {
    old.dispose();
    const texture = new THREE.DataTexture(image.data, image.width, image.height, THREE.RGBAFormat);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.magFilter = THREE.LinearFilter;
    texture.minFilter = THREE.LinearFilter;
    texture.needsUpdate = true;
    quad.material.map = texture;
    quad.material.needsUpdate = true;
  }
  quad.userData.axis = axis;
}

// ---- loading ----------------------------------------------------------------------------
const nextFrame = () => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0)));

function showLoading(name) {
  $("load-error").hidden = true;
  $("load-status").hidden = false;
  $("drop-area").hidden = true;
  $("load-name").textContent = name;
  setProgress(0, "Opening");
}

function setProgress(fraction, step) {
  $("load-bar").style.width = `${Math.round(fraction * 100)}%`;
  $("load-pct").textContent = `${Math.round(fraction * 100)}%`;
  $("load-step").textContent = step;
}

function showError(message) {
  $("dropzone").hidden = false;
  $("load-status").hidden = true;
  $("drop-area").hidden = false;
  $("load-error-text").textContent = message;
  $("load-error").hidden = false;
}

async function loadFile(file) {
  if (!file) return;
  if (!/\.glb$/i.test(file.name)) {
    showError(`${file.name} is not a case file. Case files end in .glb; a raw scan has to go through the pipeline first (see below).`);
    return;
  }
  $("dropzone").hidden = false;
  showLoading(file.name);
  setProgress(0.15, "Reading the file");
  await nextFrame();
  const buffer = await file.arrayBuffer();
  setProgress(0.6, "Building the 3D model");
  await nextFrame();
  loadBuffer(buffer, file.name);
}

async function loadUrl(url) {
  showLoading(url.split("/").pop());
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`the server answered ${response.status}`);
    const total = Number(response.headers.get("Content-Length")) || 0;
    const reader = response.body.getReader();
    const chunks = [];
    let received = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      received += value.length;
      if (total) setProgress(0.05 + 0.55 * (received / total), `Downloading from this computer, ${(received / 1e6).toFixed(0)} of ${(total / 1e6).toFixed(0)} MB`);
    }
    const bytes = new Uint8Array(received);
    let offset = 0;
    for (const chunk of chunks) {
      bytes.set(chunk, offset);
      offset += chunk.length;
    }
    setProgress(0.65, "Building the 3D model");
    await nextFrame();
    loadBuffer(bytes.buffer, url);
  } catch (error) {
    showError(`Could not load ${url}: ${error.message}.`);
  }
}

function loadBuffer(buffer, label) {
  let data;
  try {
    data = readCase(buffer);
  } catch (error) {
    showError(`${label}: ${error.message}`);
    return;
  }
  clearScene();
  current = { ...data, volume: data.manifest.volume };
  const legend = data.manifest.legend;
  colours.fill(0);
  isFinding.fill(0);
  state.visible.fill(0);
  for (const entry of legend) {
    colours.set(entry.rgb, entry.index * 3);
    isFinding[entry.index] = entry.group === "finding" ? 1 : 0;
    state.visible[entry.index] = entry.visible_by_default === false ? 0 : 1;
  }
  const byIndex = new Map(legend.map((e) => [e.index, e]));
  for (const mesh of data.meshes) addMesh(mesh, byIndex.get(mesh.extras.legend_index));
  for (let axis = 0; axis < 3; axis++) {
    caps[axis] = makeQuad(true);
    slicePlanes[axis] = makeQuad(false);
    const [lo, hi] = axisRange(current.volume, axis);
    state.slices[axis] = (lo + hi) / 2;
    state.cuts[axis] = { mm: hi, flipped: false };
  }
  state.peel = 0;
  addOrientationLetters();
  buildLegend(data.manifest);
  buildSliders();
  fillHeader(data.manifest);
  $("dropzone").hidden = true;
  $("load-status").hidden = true;
  $("drop-area").hidden = false;
  $("legend").hidden = false;
  $("controls").hidden = false;
  $("about-btn").disabled = false;
  $("mode-model").disabled = false;
  $("mode-scan").disabled = false;
  frameCamera();
  applyAll();
}

function clearScene() {
  for (const mesh of meshesByIndex.values()) {
    mesh.geometry.dispose();
    mesh.material.dispose();
    mesh.userData.ghost?.material.dispose();
  }
  meshGroup.clear();
  meshesByIndex.clear();
  for (const quad of [...caps, ...slicePlanes]) {
    if (!quad) continue;
    scene.remove(quad);
    quad.geometry.dispose();
    quad.material.map?.dispose();
    quad.material.dispose();
  }
  caps.length = 0;
  slicePlanes.length = 0;
  markers.clear();
}

// ---- peeling ----------------------------------------------------------------------------
function currentPeel() {
  const layers = current.manifest.peel_layers || [];
  const active = activeLayers(layers, state.visible);
  const count = peelableCount(active);
  const p = Math.min(state.peel, count);
  const opacity = new Map();
  active.forEach((layer, position) => {
    const o = position === active.length - 1 ? 1 : layerOpacity(p, position);
    for (const index of layer.entries) opacity.set(index, o);
  });
  return { active, count, p, opacity };
}

function namesOf(layer, limit = 3) {
  const legend = current.manifest.legend;
  // Largest first, so the caption names what is actually seen, not the smallest pieces.
  const names = layer.entries
    .filter((index) => state.visible[index])
    .map((index) => legend.find((e) => e.index === index))
    .filter(Boolean)
    .sort((a, b) => b.volume_ml - a.volume_ml)
    .map((e) => e.name);
  if (names.length <= limit) return names.join(", ");
  return `${names.slice(0, limit).join(", ")} and ${names.length - limit} more`;
}

function updatePeelControls(peel) {
  const input = $("peel");
  input.max = String(Math.max(peel.count, 0.01));
  input.disabled = peel.count === 0;
  input.value = String(peel.p);
  const s = peelState(peel.p, peel.active);
  $("peel-count").textContent = peel.count ? `${s.removed} of ${peel.count} layers off` : "";
  const caption = $("peel-caption");
  caption.replaceChildren();
  const strong = (text) => el("strong", null, text);
  if (peel.count === 0) {
    caption.append("Only one layer is switched on, so there is nothing to peel.");
  } else if (s.kind === "whole") {
    caption.append("Whole brain. Slide right to fade the outside: ", strong(namesOf(peel.active[0])), ".");
  } else if (s.kind === "fading") {
    caption.append("Fading ", strong(namesOf(peel.active[s.fading])), ` (${Math.round(s.amount * 100)}%).`);
  } else {
    caption.append("Now on the outside: ", strong(namesOf(peel.active[s.removed])), ".");
  }
}

// ---- applying state ---------------------------------------------------------------------
function cutActive(axis) {
  const cut = state.cuts[axis];
  const [lo, hi] = axisRange(current.volume, axis);
  return cut.flipped ? cut.mm > lo : cut.mm < hi;
}

function activePlanes() {
  const planes = [];
  for (let axis = 0; axis < 3; axis++) {
    if (!cutActive(axis)) continue;
    const { normal, constant } = cutPlane(axis, state.cuts[axis].mm, state.cuts[axis].flipped);
    const plane = new THREE.Plane(new THREE.Vector3(...normal), constant);
    plane.userData = { axis };
    planes.push(plane);
  }
  return planes;
}

function applyAll() {
  if (!current) return;
  const model = state.mode === "model";
  const planes = model ? activePlanes() : [];
  const peel = currentPeel();
  const shownInModel = new Uint8Array(256);
  for (let i = 0; i < 256; i++) {
    shownInModel[i] = state.visible[i] && (peel.opacity.get(i) ?? 1) > 0.001 ? 1 : 0;
  }
  for (const [index, mesh] of meshesByIndex) {
    const material = mesh.material;
    const opacity = mesh.userData.finding || !model ? 1 : (peel.opacity.get(index) ?? 1);
    const shown = state.visible[index] === 1 && opacity > 0.001;
    mesh.visible = shown && (model || (mesh.userData.finding && state.findings3d));
    const fading = opacity < 0.999;
    if (material.transparent !== fading) material.needsUpdate = true;
    material.transparent = fading;
    material.opacity = opacity;
    material.depthWrite = !fading;
    material.side = fading ? THREE.FrontSide : THREE.DoubleSide;
    mesh.renderOrder = fading ? 10 : mesh.userData.finding ? 0 : 1;
    if (material.clippingPlanes?.length !== planes.length || planes.length) {
      material.clippingPlanes = planes;
      material.needsUpdate = true;
    }
    const ghost = mesh.userData.ghost;
    if (ghost) {
      ghost.visible = mesh.visible && state.xray;
      ghost.material.clippingPlanes = planes;
      ghost.material.needsUpdate = true;
    }
  }
  for (let axis = 0; axis < 3; axis++) {
    const cap = caps[axis];
    const plane = planes.find((p) => p.userData.axis === axis);
    cap.visible = model && Boolean(plane);
    if (cap.visible) {
      setQuad(cap, axis, state.cuts[axis].mm, "cap", shownInModel);
      cap.material.clippingPlanes = planes.filter((p) => p !== plane);
      cap.material.needsUpdate = true;
    }
    const slice = slicePlanes[axis];
    slice.visible = !model;
    if (!model) setQuad(slice, axis, state.slices[axis], "scan", state.visible);
  }
  $("stage").classList.toggle("scan", !model);
  updatePeelControls(peel);
  syncSliders();
  updateGroupBoxes();
  requestRender();
}

// ---- legend -----------------------------------------------------------------------------
const rowBoxes = new Map(); // legend index -> { box, item }
const groupBoxes = []; // { box, members }

function makeRow(entry, finding) {
  const item = el("li");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = state.visible[entry.index] === 1;
  box.setAttribute("aria-label", `Show ${entry.name}`);
  const swatch = el("span", "swatch");
  swatch.style.background = `rgb(${entry.rgb.join(",")})`;
  const text = el("span");
  text.append(el("span", "name", entry.name), el("span", "detail", describeNumbers(entry)));
  item.append(box, swatch, text);
  if (finding) item.style.borderLeftColor = `rgb(${entry.rgb.join(",")})`;
  item.classList.toggle("off", !box.checked);
  box.addEventListener("change", () => {
    state.visible[entry.index] = box.checked ? 1 : 0;
    item.classList.toggle("off", !box.checked);
    applyAll();
  });
  item.addEventListener("mouseenter", () => highlight([entry.index], true));
  item.addEventListener("mouseleave", () => highlight([entry.index], false));
  rowBoxes.set(entry.index, { box, item });
  return item;
}

function buildLegend(manifest) {
  rowBoxes.clear();
  groupBoxes.length = 0;
  const legend = manifest.legend;
  const findings = legend.filter((e) => e.group === "finding");
  const regions = legend.filter((e) => e.group === "region");
  $("findings-section").hidden = findings.length === 0;
  $("regions-section").hidden = regions.length === 0;
  $("xray-row").hidden = findings.length === 0;
  $("findings").replaceChildren(...findings.map((e) => makeRow(e, true)));

  // Files written before groups existed get one group holding every region.
  const groups = manifest.groups?.length
    ? manifest.groups
    : [{ key: null, name: "All regions", source: "" }];
  const host = $("region-groups");
  host.replaceChildren();
  groups.forEach((group, n) => {
    const members = regions.filter((e) => (group.key === null ? true : e.anatomy_group === group.key));
    if (!members.length) return;
    const details = el("details", "group");
    if (n === 0 && findings.length === 0) details.open = true;
    const summary = el("summary");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.setAttribute("aria-label", `Show all of ${group.name}`);
    box.addEventListener("click", (event) => event.stopPropagation());
    box.addEventListener("change", () => {
      for (const entry of members) state.visible[entry.index] = box.checked ? 1 : 0;
      syncRows();
      applyAll();
    });
    const name = el("span", "gname", group.name);
    name.append(el("small", null, `${members.length} structure${members.length === 1 ? "" : "s"}`));
    if (group.source) name.title = group.source;
    const dots = el("span", "dots");
    for (const entry of members.slice(0, 6)) {
      const dot = el("span");
      dot.style.background = `rgb(${entry.rgb.join(",")})`;
      dots.append(dot);
    }
    summary.append(svgIcon("i-chevron", "chev"), box, name, dots);
    summary.addEventListener("mouseenter", () => highlight(members.map((e) => e.index), true));
    summary.addEventListener("mouseleave", () => highlight(members.map((e) => e.index), false));
    const list = el("ul", "legend-list");
    list.append(...members.map((e) => makeRow(e, false)));
    details.append(summary, list);
    host.append(details);
    groupBoxes.push({ box, members });
  });
}

function syncRows() {
  for (const [index, { box, item }] of rowBoxes) {
    box.checked = state.visible[index] === 1;
    item.classList.toggle("off", !box.checked);
  }
}

function updateGroupBoxes() {
  for (const { box, members } of groupBoxes) {
    const on = members.filter((e) => state.visible[e.index]).length;
    box.checked = on === members.length;
    box.indeterminate = on > 0 && on < members.length;
  }
  const regions = current.manifest.legend.filter((e) => e.group === "region");
  $("toggle-all").textContent = regions.some((e) => state.visible[e.index]) ? "Hide all" : "Show all";
}

$("toggle-all").addEventListener("click", () => {
  const regions = current.manifest.legend.filter((e) => e.group === "region");
  const show = !regions.some((e) => state.visible[e.index]);
  for (const entry of regions) state.visible[entry.index] = show ? 1 : 0;
  syncRows();
  applyAll();
});

function describeNumbers(entry) {
  const parts = [`${entry.volume_ml.toFixed(entry.volume_ml < 10 ? 2 : 1)} mL`];
  if (entry.components != null) {
    parts.push(`${entry.components} separate area${entry.components === 1 ? "" : "s"}`);
  }
  return parts.join(" · ");
}

function highlight(indices, on) {
  for (const index of indices) {
    const mesh = meshesByIndex.get(index);
    if (!mesh) continue;
    if (on) mesh.material.emissive.copy(mesh.material.color).multiplyScalar(0.55);
    else mesh.material.emissive.copy(mesh.userData.baseEmissive);
  }
  requestRender();
}

// ---- sliders ----------------------------------------------------------------------------
const sliderInputs = [];
function buildSliders() {
  const host = $("sliders");
  host.replaceChildren();
  sliderInputs.length = 0;
  AXES.forEach((axisInfo, axis) => {
    const [lo, hi] = axisRange(current.volume, axis);
    const row = el("div", "slider-row");
    const label = el("label", null, axisInfo.name);
    const input = document.createElement("input");
    input.type = "range";
    input.min = String(lo);
    input.max = String(hi);
    input.step = String(current.volume.spacing_mm);
    input.setAttribute("aria-label", `${axisInfo.name} (${axisInfo.plane})`);
    label.htmlFor = input.id = `slider-${axis}`;
    const flip = el("button", null, "⇄");
    flip.title = "Keep the other side of the cut";
    flip.addEventListener("click", () => {
      const cut = state.cuts[axis];
      const wasActive = cutActive(axis);
      cut.flipped = !cut.flipped;
      if (!wasActive) cut.mm = cut.flipped ? lo : hi;
      applyAll();
    });
    const ends = el("div", "ends");
    ends.append(
      el("span", null, endName(axisInfo.reverse ? axisInfo.high : axisInfo.low)),
      el("span", null, endName(axisInfo.reverse ? axisInfo.low : axisInfo.high)),
    );
    if (axisInfo.reverse) input.style.direction = "rtl";
    input.addEventListener("input", () => {
      const mm = Number(input.value);
      if (state.mode === "model") state.cuts[axis].mm = mm;
      else state.slices[axis] = mm;
      applyAll();
    });
    row.append(label, input, flip, ends);
    host.append(row);
    sliderInputs[axis] = { input, flip };
  });
}

function endName(letter) {
  return { R: "Right", L: "Left", P: "Back", A: "Front", I: "Bottom", S: "Top" }[letter];
}

function syncSliders() {
  const model = state.mode === "model";
  $("cut-title").textContent = model ? "Cut the model" : "Move the scan slices";
  $("model-only").hidden = !model;
  $("scan-only").hidden = model;
  document.querySelector("#controls .divider").hidden = !model;
  sliderInputs.forEach(({ input, flip }, axis) => {
    input.value = String(model ? state.cuts[axis].mm : state.slices[axis]);
    flip.hidden = !model;
  });
}

$("peel").addEventListener("input", (e) => {
  state.peel = Number(e.target.value);
  applyAll();
});

// ---- orientation letters ----------------------------------------------------------------
function letterSprite(letter) {
  const size = 128;
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const g = c.getContext("2d");
  g.fillStyle = "rgba(14,16,20,0.75)";
  g.beginPath();
  g.arc(size / 2, size / 2, size / 2 - 4, 0, Math.PI * 2);
  g.fill();
  g.fillStyle = "#e8eaee";
  g.font = "bold 72px system-ui, sans-serif";
  g.textAlign = "center";
  g.textBaseline = "middle";
  g.fillText(letter, size / 2, size / 2 + 4);
  const texture = new THREE.CanvasTexture(c);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, depthTest: false }));
  sprite.renderOrder = 20;
  return sprite;
}

// The box the brain occupies, in RAS mm, so framing and letters follow the brain rather than
// the whole scanned field of view.
function modelBoxRas() {
  const box = new THREE.Box3().setFromObject(meshGroup);
  const a = viewToRas(box.min.toArray());
  const b = viewToRas(box.max.toArray());
  return [0, 1, 2].map((i) => [Math.min(a[i], b[i]), Math.max(a[i], b[i])]);
}

function addOrientationLetters() {
  const box = modelBoxRas();
  const centre = box.map(([lo, hi]) => (lo + hi) / 2);
  AXES.forEach((axisInfo, axis) => {
    const [lo, hi] = box[axis];
    for (const [letter, mm, sign] of [[axisInfo.low, lo - 18, -1], [axisInfo.high, hi + 18, 1]]) {
      const ras = [...centre];
      ras[axis] = mm;
      const sprite = letterSprite(letter);
      sprite.position.set(...rasToView(ras));
      sprite.scale.setScalar(14);
      const dir = [0, 0, 0];
      dir[axis] = sign;
      sprite.userData.dir = new THREE.Vector3(...rasToView(dir));
      markers.add(sprite);
    }
  });
}

// A letter whose axis points at the camera would sit on top of the brain; fade it out.
const viewDir = new THREE.Vector3();
function fadeLetters() {
  camera.getWorldDirection(viewDir);
  for (const sprite of markers.children) {
    const facing = Math.abs(viewDir.dot(sprite.userData.dir));
    sprite.material.opacity = Math.min(1, Math.max(0, (0.92 - facing) * 3));
  }
}
controls.addEventListener("change", fadeLetters);

function frameCamera() {
  const box = modelBoxRas();
  const centre = new THREE.Vector3(...rasToView(box.map(([lo, hi]) => (lo + hi) / 2)));
  const extent = Math.max(...box.map(([lo, hi]) => hi - lo));
  controls.target.copy(centre);
  camera.position.copy(centre).add(new THREE.Vector3(0, 0, extent * 2.05)); // from the front
  camera.up.set(0, 1, 0);
  fitView();
  controls.update();
  fadeLetters();
  requestRender();
}

// ---- picking ----------------------------------------------------------------------------
const raycaster = new THREE.Raycaster();
canvas.addEventListener("click", (event) => {
  if (!current) return;
  const rect = canvas.getBoundingClientRect();
  const pointer = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1,
  );
  raycaster.setFromCamera(pointer, camera);
  const targets = [...meshesByIndex.values(), ...caps, ...slicePlanes].filter(
    (o) => o.visible && !(o.material.transparent && o.material.opacity < 0.5 && !o.userData.isCap),
  );
  const planes = state.mode === "model" ? activePlanes() : [];
  let found = null;
  for (const hit of raycaster.intersectObjects(targets, false)) {
    const own = hit.object.userData.isCap ? hit.object.userData.axis : -1;
    if (planes.some((p) => p.userData.axis !== own && p.distanceToPoint(hit.point) < -1e-3)) continue;
    let index = hit.object.userData.index;
    if (index === undefined) {
      index = labelAtRas(current.volume, current.labels, viewToRas(hit.point.toArray()));
      if (index === 0 || !state.visible[index]) {
        if (hit.object.userData.isCap) continue;
        found = { text: "Scan only: no coloured structure here" };
        break;
      }
    }
    const entry = current.manifest.legend.find((e) => e.index === index);
    if (entry) {
      const group = current.manifest.groups?.find((g) => g.key === entry.anatomy_group);
      found = { text: entry.name, detail: [group?.name, describeNumbers(entry)].filter(Boolean).join(" · ") };
      break;
    }
  }
  const tip = $("tooltip");
  if (!found) {
    tip.hidden = true;
    return;
  }
  tip.replaceChildren(el("strong", null, found.text));
  if (found.detail) tip.append(el("div", "muted small", found.detail));
  tip.style.left = `${event.clientX - rect.left + 14}px`;
  tip.style.top = `${event.clientY - rect.top + 14}px`;
  tip.hidden = false;
});
controls.addEventListener("start", () => ($("tooltip").hidden = true));

// ---- header, about, modes ---------------------------------------------------------------
function fillHeader(manifest) {
  $("case-id").textContent = `Case ${manifest.case_id}`;
  const chip = $("modality");
  chip.textContent = manifest.modality;
  chip.hidden = false;
  $("caveats").replaceChildren(...manifest.caveats.map((text) => el("li", null, text)));
  $("caveats-section").hidden = manifest.caveats.length === 0;
}

function aboutSection(body, title, lines) {
  const list = el("ul");
  list.append(...lines.map((line) => el("li", null, line)));
  body.append(el("h3", null, title), list);
}

$("about-btn").addEventListener("click", () => {
  const m = current.manifest;
  const p = m.provenance;
  const body = $("about-body");
  body.replaceChildren();
  aboutSection(body, "Case", [
    `Case ${m.case_id}, ${m.modality}`,
    `Built ${p.timestamp_utc} by ${p.tool} ${p.tool_version}`,
    `Space: ${p.space}`,
  ]);
  if (m.caveats.length) aboutSection(body, "Read before use", m.caveats);
  const findings = m.legend.filter((e) => e.group === "finding");
  if (findings.length) {
    aboutSection(body, "Where each finding comes from", findings.map((e) => `${e.name}: ${e.source}`));
  }
  if (p.regions) {
    const qc = p.regions.qc ? Object.entries(p.regions.qc).map(([k, v]) => `${k} ${v}`).join(", ") : "not recorded";
    aboutSection(body, "Brain regions", [
      p.regions.tool,
      `Names and colours: ${p.regions.lut_source}`,
      `Segmentation quality scores (0 to 1): ${qc}`,
    ]);
  }
  if (m.groups?.length) aboutSection(body, "Legend groups", m.groups.map((g) => g.source));
  const display = [`Scan grey levels: ${m.volume.window.method}`, `Surfaces: ${p.surface}`];
  if (p.peel) display.push(`Peel layers: ${p.peel}`);
  aboutSection(body, "Display", display);
  aboutSection(body, "Disclaimer", [m.disclaimer]);
  $("about").showModal();
});
$("about-close").addEventListener("click", () => $("about").close());

function setMode(mode) {
  if (!current) return;
  state.mode = mode;
  $("mode-model").classList.toggle("active", mode === "model");
  $("mode-scan").classList.toggle("active", mode === "scan");
  $("mode-model").setAttribute("aria-pressed", String(mode === "model"));
  $("mode-scan").setAttribute("aria-pressed", String(mode === "scan"));
  $("tooltip").hidden = true;
  applyAll();
}
$("mode-model").addEventListener("click", () => setMode("model"));
$("mode-scan").addEventListener("click", () => setMode("scan"));

$("overlay-on").addEventListener("change", (e) => {
  state.overlayOn = e.target.checked;
  applyAll();
});
$("overlay").addEventListener("input", (e) => {
  state.overlay = Number(e.target.value) / 100;
  applyAll();
});
$("findings-3d").addEventListener("change", (e) => {
  state.findings3d = e.target.checked;
  applyAll();
});
$("xray").addEventListener("change", (e) => {
  state.xray = e.target.checked;
  applyAll();
});
$("reset").addEventListener("click", () => {
  if (!current) return;
  for (let axis = 0; axis < 3; axis++) {
    const [lo, hi] = axisRange(current.volume, axis);
    state.cuts[axis] = { mm: hi, flipped: false };
    state.slices[axis] = (lo + hi) / 2;
  }
  state.peel = 0;
  frameCamera();
  applyAll();
});

// ---- opening files ----------------------------------------------------------------------
const pickFile = () => $("file").click();
$("open-btn").addEventListener("click", pickFile);
$("choose-btn").addEventListener("click", (event) => {
  event.stopPropagation();
  pickFile();
});
$("drop-area").addEventListener("click", pickFile);
$("drop-area").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    pickFile();
  }
});
$("file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  await loadFile(file);
});
const stage = $("stage");
stage.addEventListener("dragover", (e) => {
  e.preventDefault();
  $("dropzone").classList.add("hover");
});
stage.addEventListener("dragleave", (e) => {
  if (!stage.contains(e.relatedTarget)) $("dropzone").classList.remove("hover");
});
stage.addEventListener("drop", async (e) => {
  e.preventDefault();
  $("dropzone").classList.remove("hover");
  await loadFile(e.dataTransfer.files[0]);
});

// The disclaimer is acknowledged before any data loads (docs/13, SRS F8.1).
const params = new URLSearchParams(location.search);
$("ack").addEventListener("click", async () => {
  $("disclaimer").close();
  const url = params.get("case");
  if (url) await loadUrl(url);
  if (params.get("mode") === "scan") setMode("scan");
  window.__viewerReady = true;
});
$("disclaimer").addEventListener("cancel", (e) => e.preventDefault());
$("disclaimer").showModal();

// Hooks for headless screenshots; the disclaimer still has to be acknowledged by a click.
window.__viewer = {
  state,
  applyAll,
  setMode,
  requestRender,
  setPeel(p) {
    state.peel = p;
    applyAll();
  },
  openGroups() {
    for (const d of document.querySelectorAll("details.group")) d.open = true;
  },
  orbit(azimuth, elevation) {
    const offset = camera.position.clone().sub(controls.target);
    const r = offset.length();
    const az = (azimuth * Math.PI) / 180;
    const el2 = (elevation * Math.PI) / 180;
    camera.position.copy(controls.target).add(
      new THREE.Vector3(r * Math.cos(el2) * Math.sin(az), r * Math.sin(el2), r * Math.cos(el2) * Math.cos(az)),
    );
    controls.update();
  },
};
