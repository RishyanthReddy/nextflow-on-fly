import { FilesetResolver, HandLandmarker } from "./vendor/vision_bundle.mjs";
import { createGestureTracker } from "./hand-gestures.mjs";

const cameraButton = document.querySelector("#camera");
const scene = document.querySelector("#scene");
const status = document.querySelector("#status");
const preview = document.querySelector("#preview");
const cursor = document.querySelector("#hand-cursor");
const selection = document.querySelector("#selection");
const details = document.querySelector("#selection-details");
const levelButtons = [...document.querySelectorAll(".pick-level button")];
const zoomIn = document.querySelector("#zoom-in");
const zoomOut = document.querySelector("#zoom-out");
const structureButtons = [...document.querySelectorAll(".structure")];
const colors = { A: "#547ba6", B: "#5c8fa3", C: "#7a79a8", D: "#4be3c6" };
const gestureStatus = {
  idle: "Hand control is on.",
  aim: "Point at a ribbon and hold to select.",
  pinch: "Hold still for a close-up, or move to rotate.",
  focus: "Release your pinch to move the pointer again.",
  rotate: "Grabbed · move to rotate",
  "two-hands": "Pinch with both hands to zoom.",
  zoom: "Move your hands apart or together to zoom.",
};
let viewer, stream, handModel, frameRequest, lastFrame, recognize, activeEntry;
let pickLevel = "residue";
let loading = false;

async function loadStructure(entry) {
  loading = true;
  clearSelection();
  recognize = createGestureTracker();
  structureButtons.forEach((button) => { button.disabled = true; });
  status.textContent = `Loading ${entry}…`;
  try {
    await viewer.plugin.clear();
    const mvs = molstar.PluginExtensions.mvs.MVSData.createBuilder();
    const url = new URL(`structures/${entry}.cif`, location.href).href;
    const assembly = mvs.download({ url }).parse({ format: "mmcif" }).modelStructure();
    const chains = entry === "1KT0" ? { A: colors.D } : colors;
    for (const [chain, color] of Object.entries(chains)) {
      assembly.component({ selector: { auth_asym_id: chain } })
        .representation({ type: "cartoon" }).color({ color });
    }
    mvs.canvas({ background_color: "#0b141f" });
    await viewer.loadMvsData(JSON.stringify(mvs.getState()), "mvsj");
    activeEntry = entry;
    structureButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.entry === entry)));
    status.textContent = stream ? "Hand control is on." : "Ready to rotate.";
  } finally {
    loading = false;
    structureButtons.forEach((button) => { button.disabled = false; });
  }
}

function cross(a, b) {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}

function rotate(vector, direction, angle) {
  const size = Math.hypot(...direction);
  if (size < 0.00001) return vector;
  const axis = direction.map((value) => value / size);
  const cosine = Math.cos(angle), sine = Math.sin(angle);
  const perpendicular = cross(axis, vector);
  const projection = axis.reduce((total, value, index) => total + value * vector[index], 0);
  return vector.map((value, index) => value * cosine + perpendicular[index] * sine + axis[index] * projection * (1 - cosine));
}

function orbit(dx, dy) {
  const canvas = viewer.plugin.canvas3d;
  if (!canvas) return;
  const camera = canvas.camera;
  const { target, position, up } = camera.getSnapshot();
  const offset = Array.from(position, (value, index) => value - target[index]);
  const yawed = rotate(offset, up, 4 * dx);
  const right = cross(up, yawed);
  const tilted = rotate(yawed, right, 4 * dy);
  camera.setState({ position: tilted.map((value, index) => value + target[index]), up: rotate(up, right, 4 * dy) }, 0);
  canvas.requestDraw();
}

function zoom(scale) {
  const canvas = viewer.plugin.canvas3d;
  if (!canvas || loading || Math.abs(1 - scale) < 0.005) return;
  const { position, target, radiusMax } = canvas.camera.getSnapshot();
  const offset = Array.from(position, (value, index) => value - target[index]);
  const distance = Math.hypot(...offset);
  if (!distance) return;
  const nextDistance = Math.max(5, Math.min(Math.max(100, radiusMax * 20), distance * scale));
  canvas.camera.setState({ position: offset.map((value, index) => target[index] + value * nextDistance / distance) }, 0);
  canvas.requestDraw();
}

function clearSelection() {
  const { interactivity, structure } = viewer.plugin.managers;
  interactivity.lociSelects.deselectAll();
  structure.focus.clear();
  selection.hidden = true;
  details.textContent = "";
}

function highlightSelection(picked) {
  const { interactivity, lociLabels } = viewer.plugin.managers;
  clearSelection();
  const granularity = interactivity.props.granularity;
  interactivity.setProps({ granularity: pickLevel });
  try {
    interactivity.lociSelects.selectOnly(picked);
  } finally {
    interactivity.setProps({ granularity });
  }
  const label = lociLabels.providers
    .map((provider) => provider.label(picked.loci, picked.repr))
    .find((value) => typeof value === "string" && value.trim());
  const template = document.createElement("template");
  template.innerHTML = (label ?? "").replace(/<\/?br\s*\/?>/gi, "\n");
  const [protein, location] = template.content.textContent.trim().split("\n");
  const residue = location?.split(" | ").slice(-2).join(" · ");
  const description = pickLevel === "chain" ? protein || "Protein chain selected" : residue || "Residue selected";
  details.textContent = `${description} · PDB ${activeEntry}`;
  selection.hidden = false;
  return true;
}

function focusNeighborhood(loci) {
  const { camera, structure } = viewer.plugin.managers;
  structure.focus.setFromLoci(loci);
  const focused = structure.focus.current;
  if (!focused) return false;
  camera.focusLoci(focused.loci, { minRadius: 8, extraRadius: 4, durationMs: 250 });
  return true;
}

function inspectAt(point, action, tolerance = 0) {
  if (loading) return false;
  const canvas = viewer.plugin.canvas3d;
  const surface = document.querySelector("#viewer canvas");
  const bounds = surface?.getBoundingClientRect();
  if (!canvas || !bounds?.width || !bounds.height) return false;
  const x = point.x * bounds.width, y = point.y * bounds.height;
  const offsets = [[0, 0]];
  if (tolerance) {
    for (const delta of [tolerance / 2, tolerance]) {
      offsets.push([delta, 0], [-delta, 0], [0, delta], [0, -delta]);
      const diagonal = delta / Math.SQRT2;
      offsets.push([diagonal, diagonal], [-diagonal, diagonal], [diagonal, -diagonal], [-diagonal, -diagonal]);
    }
  }
  for (const [dx, dy] of offsets) {
    const picked = canvas.identify([x + dx, y + dy]);
    const representation = picked && canvas.getLoci(picked.id);
    if (representation?.loci.kind !== "element-loci" || !representation.loci.elements.length) continue;
    if (action === "select") return highlightSelection(representation);
    viewer.plugin.managers.interactivity.lociSelects.deselectAll();
    return focusNeighborhood(representation.loci);
  }
  return false;
}

function drawCursor(pointer, mode, progress = 0) {
  cursor.hidden = !pointer || mode === "rotate";
  if (cursor.hidden) return;
  const bounds = document.querySelector("#viewer canvas")?.getBoundingClientRect();
  if (!bounds) return;
  const parent = scene.getBoundingClientRect();
  cursor.style.left = `${bounds.left - parent.left + pointer.x * bounds.width}px`;
  cursor.style.top = `${bounds.top - parent.top + pointer.y * bounds.height}px`;
  cursor.style.setProperty("--progress", `${progress * 360}deg`);
  cursor.dataset.mode = mode;
}

function track(timestamp) {
  if (!stream) return;
  if (!loading && preview.readyState >= 2 && timestamp - lastFrame >= 45) {
    lastFrame = timestamp;
    try {
      const { mode, pointer, orbit: motion, zoom: scale, pick, focus, progress } = recognize(
        handModel.detectForVideo(preview, timestamp).landmarks, timestamp,
      );
      if (motion && Math.hypot(motion.dx, motion.dy) > 0.002) orbit(motion.dx, motion.dy);
      if (scale) zoom(scale);
      drawCursor(pointer, mode, progress);
      let message = gestureStatus[mode];
      if (pick) {
        message = inspectAt(pick, "select", 12)
          ? (pickLevel === "chain" ? "Protein chain selected." : "Residue selected. Pinch and hold to see nearby atoms.")
          : "Move the pointer onto a visible ribbon.";
      }
      if (focus) {
        message = inspectAt(focus, "focus", 12)
          ? "Nearby atoms shown. Release your pinch."
          : "Release, aim at a ribbon, then pinch and hold again.";
      }
      if (pick || focus || status.dataset.mode !== mode) status.textContent = message;
      status.dataset.mode = mode;
    } catch (error) {
      console.error("Hand tracking stopped", error);
      stopCamera();
      status.textContent = "Hand tracking stopped. Use mouse controls or restart the camera.";
      return;
    }
  }
  frameRequest = requestAnimationFrame(track);
}

function stopCamera() {
  cancelAnimationFrame(frameRequest);
  stream?.getTracks().forEach((track) => track.stop());
  preview.srcObject = null;
  preview.hidden = true;
  cursor.hidden = true;
  stream = undefined;
  delete status.dataset.mode;
  cameraButton.textContent = "Enable hand control";
  status.textContent = "Camera off. Drag to rotate.";
}

cameraButton.addEventListener("click", async () => {
  if (stream) { stopCamera(); return; }
  cameraButton.disabled = true;
  status.textContent = "Waiting for camera permission…";
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { width: 640, height: 480 } });
    if (!handModel) {
      const vision = await FilesetResolver.forVisionTasks("./vendor/wasm");
      handModel = await HandLandmarker.createFromOptions(vision, {
        baseOptions: { modelAssetPath: "./vendor/hand_landmarker.task", delegate: "CPU" },
        runningMode: "VIDEO",
        numHands: 2,
      });
    }
    preview.srcObject = stream;
    preview.hidden = false;
    await preview.play();
    lastFrame = 0;
    recognize = createGestureTracker();
    cameraButton.textContent = "Turn off camera";
    status.textContent = "Hand control is on.";
    frameRequest = requestAnimationFrame(track);
  } catch (error) {
    stopCamera();
    status.textContent = error.name === "NotAllowedError" ? "Camera permission declined. Drag to rotate." : "Hand control could not start. Drag to rotate.";
  } finally {
    cameraButton.disabled = false;
  }
});

structureButtons.forEach((button) => button.addEventListener("click", () => {
  loadStructure(button.dataset.entry).catch(() => { status.textContent = "The structure could not be loaded."; });
}));
zoomIn.addEventListener("click", () => zoom(0.8));
zoomOut.addEventListener("click", () => zoom(1.25));
let pointerStart;
scene.addEventListener("pointerdown", (event) => {
  pointerStart = event.button === 0 && event.target instanceof HTMLCanvasElement ? event : undefined;
});
scene.addEventListener("pointercancel", () => { pointerStart = undefined; });
scene.addEventListener("click", (event) => {
  const start = pointerStart;
  pointerStart = undefined;
  if (!start || event.target !== start.target
      || Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) >= 4) return;
  const bounds = event.target.getBoundingClientRect();
  inspectAt(
    { x: (event.clientX - bounds.left) / bounds.width, y: (event.clientY - bounds.top) / bounds.height },
    event.altKey ? "select" : "focus",
  );
});
document.querySelector("#clear-selection").addEventListener("click", () => {
  clearSelection();
  viewer.plugin.canvas3d?.requestCameraReset({ durationMs: 250 });
});
levelButtons.forEach((button) => button.addEventListener("click", () => {
  pickLevel = button.dataset.level;
  levelButtons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
  recognize = createGestureTracker();
}));
window.addEventListener("pagehide", stopCamera);

try {
  viewer = await molstar.Viewer.create("viewer", { layoutIsExpanded: false, layoutShowControls: false, viewportShowExpand: false });
  viewer.plugin.managers.structure.focus.behaviors.current.subscribe((entry) => {
    if (loading) return;
    selection.hidden = !entry;
    details.textContent = entry ? `${entry.label} · PDB ${activeEntry}` : "";
  });
  await loadStructure("8FFW");
  cameraButton.disabled = false;
  zoomIn.disabled = zoomOut.disabled = false;
  levelButtons.forEach((button) => { button.disabled = false; });
} catch {
  status.textContent = "The molecular viewer could not start.";
}
