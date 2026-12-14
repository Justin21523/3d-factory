import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const viewportEl = document.getElementById("viewport3d");
const healthBar = document.getElementById("healthBar");
const jobListEl = document.getElementById("jobList");
const activeAssetLabel = document.getElementById("activeAssetLabel");
const viewerHint = document.getElementById("viewerHint");
const variantBar = document.getElementById("variantBar");
const qcSheetWrap = document.getElementById("qcSheetWrap");
const tier1Details = document.getElementById("tier1Details");
const tier2Details = document.getElementById("tier2Details");
const formStatus = document.getElementById("formStatus");
const jobForm = document.getElementById("jobForm");
const refModeHint = document.getElementById("refModeHint");
const categorySelect = document.getElementById("categorySelect");
const customTypeWrap = document.getElementById("customTypeWrap");
const targetTrisInput = document.getElementById("targetTrisInput");
const scLiveBadge = document.getElementById("scLiveBadge");
const orientCanvas = document.getElementById("orientationCube");
const orientCtx = orientCanvas.getContext("2d");
const bboxLabel = document.getElementById("bboxLabel");

const tfInputs = {
  posX: document.getElementById("posX"),
  posY: document.getElementById("posY"),
  posZ: document.getElementById("posZ"),
  rotX: document.getElementById("rotX"),
  rotY: document.getElementById("rotY"),
  rotZ: document.getElementById("rotZ"),
  scaleX: document.getElementById("scaleX"),
  scaleY: document.getElementById("scaleY"),
  scaleZ: document.getElementById("scaleZ"),
};

// Global error guard: never fail silently
window.addEventListener("error", (e) => {
  if (viewerHint) viewerHint.textContent = `前端錯誤：${e.message || e.error || "unknown"}`;
});
window.addEventListener("unhandledrejection", (e) => {
  if (viewerHint) viewerHint.textContent = `非同步錯誤：${e.reason?.message || e.reason || "unknown"}`;
});

let selectedJobId = null;
let loadedUrl = null;
let jobsCache = [];
let jobFilter = "published";
let currentTool = "orbit";
let isOrtho = false;
let isWireframe = false;
let isSnap = false;
let isLocal = false;
let showBounds = false;
let boxHelper = null;
let undoStack = [];
let axisHitTargets = [];
let userGizmoScale = 1.45;
let autoGizmoBase = 1.0;
let renderPending = false;
let renderCount = 0;
let flyRafId = null;
let webglReady = false;
let webglErrorMsg = "";

// Right-click Fly Mode state
let rightMouseDown = false;
let lastMouseX = 0;
let lastMouseY = 0;
const flyKeys = new Set();

// AnimationMixer state (On-Demand: idle = 0 fps when paused)
let animMixer = null;
let animClips = [];
let activeAction = null;
let animPlaying = false;
let animRafId = null;
let animLastTime = 0;
const animBar = document.getElementById("animBar");
const animPlayBtn = document.getElementById("animPlayBtn");
const animClipSelect = document.getElementById("animClipSelect");
const animSpeedSelect = document.getElementById("animSpeedSelect");
const animLoopToggle = document.getElementById("animLoopToggle");
const animScrub = document.getElementById("animScrub");
const animTimeLabel = document.getElementById("animTimeLabel");
const addMotionInput = document.getElementById("addMotionInput");
const addMotionBtn = document.getElementById("addMotionBtn");
const mocapVideoInput = document.getElementById("mocapVideoInput");
const mocapBtn = document.getElementById("mocapBtn");
const faceVrmBtn = document.getElementById("faceVrmBtn");

// Nullable WebGL handles (initialized safely inside try/catch below)
let scene = null;
let perspCam = null;
let orthoCam = null;
let activeCamera = null;
let renderer = null;
let orbit = null;
let transformControls = null;
let gizmoHelper = null;
let gridHelper = null;
let axesHelper = null;
let modelRoot = null;
let loader = null;

function isInputFocused() {
  const el = document.activeElement;
  if (!el) return false;
  const tag = el.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select";
}

function showWebglFallback(err) {
  webglReady = false;
  webglErrorMsg = err?.message || String(err);
  viewportEl.innerHTML = `
    <div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;padding:24px;text-align:center;color:#e6eaf2;">
      <div style="font-size:15px;font-weight:700;color:#ffab00;margin-bottom:8px;">3D WebGL 視口暫時無法初始化</div>
      <div style="font-size:12px;color:#9aa4b8;max-width:520px;line-height:1.5;margin-bottom:10px;">
        偵測到瀏覽器或 GPU 繪圖環境異常（${webglErrorMsg}）。<br/>
        頁面其他功能（健康狀態、資產清單、下載／匯出與 6-View QC Sheet）仍可正常使用。<br/>
        請嘗試重啟瀏覽器或切換至上方「6-View QC Sheet」分頁檢視。
      </div>
    </div>
  `;
  if (viewerHint) viewerHint.textContent = `WebGL 不可用：${webglErrorMsg}（可改看 6-View QC Sheet）`;
}

function enforceGizmoAlwaysOnTop() {
  if (!gizmoHelper) return;
  gizmoHelper.renderOrder = 999;
  gizmoHelper.traverse((obj) => {
    obj.renderOrder = 999;
    if (obj.material) {
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const m of mats) {
        m.depthTest = false;
        m.depthWrite = false;
        m.transparent = true;
        m.needsUpdate = true;
      }
    }
  });
}

function applyGizmoSize() {
  if (!transformControls) return;
  const effective = Math.max(0.4, Math.min(4.0, autoGizmoBase * userGizmoScale));
  transformControls.setSize(effective);
  const lbl = document.getElementById("gizmoSizeLabel");
  if (lbl) lbl.textContent = `${userGizmoScale.toFixed(2)}×`;
  requestRender();
}

function adjustGizmoScale(delta) {
  userGizmoScale = Math.max(0.5, Math.min(3.5, +(userGizmoScale + delta).toFixed(2)));
  applyGizmoSize();
  viewerHint.textContent = `Gizmo 大小已調整為 ${userGizmoScale.toFixed(2)}×。`;
}

let dragSnapshot = null;

function renderOnce() {
  renderPending = false;
  if (!webglReady || !renderer || !scene || !activeCamera) return;
  orbit.update();
  renderer.render(scene, activeCamera);
  drawOrientationGizmo();
  renderCount += 1;
}

function requestRender() {
  if (!webglReady || renderPending) return;
  renderPending = true;
  requestAnimationFrame(renderOnce);
}

function initWebGL() {
  try {
    scene = new THREE.Scene();
    scene.background = new THREE.Color(0x10131a);

    perspCam = new THREE.PerspectiveCamera(45, 16 / 10, 0.05, 150);
    perspCam.position.set(2.0, 1.5, 2.2);
    orthoCam = new THREE.OrthographicCamera(-2, 2, 1.5, -1.5, 0.05, 150);
    orthoCam.position.copy(perspCam.position);
    activeCamera = perspCam;

    renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    viewportEl.appendChild(renderer.domElement);

    renderer.domElement.addEventListener("webglcontextlost", (e) => {
      e.preventDefault();
      viewerHint.textContent = "WebGL 繪圖內容已中斷 (context lost)，等待 GPU 恢復或請切換 6-View QC Sheet。";
      console.warn("WebGL context lost");
    });
    renderer.domElement.addEventListener("webglcontextrestored", () => {
      viewerHint.textContent = "WebGL 繪圖內容已恢復，重新繪製中。";
      requestRender();
    });

    renderer.domElement.addEventListener("contextmenu", (e) => e.preventDefault());
    renderer.domElement.addEventListener("mousedown", (e) => {
      if (e.button === 2) {
        rightMouseDown = true;
        lastMouseX = e.clientX;
        lastMouseY = e.clientY;
      }
    });

    orbit = new OrbitControls(activeCamera, renderer.domElement);
    orbit.enableDamping = true;
    orbit.dampingFactor = 0.08;
    orbit.target.set(0, 0.45, 0);
    orbit.mouseButtons = {
      LEFT: THREE.MOUSE.ROTATE,
      MIDDLE: THREE.MOUSE.PAN,
      RIGHT: null,
    };
    orbit.addEventListener("change", requestRender);

    transformControls = new TransformControls(activeCamera, renderer.domElement);
    gizmoHelper = transformControls.getHelper();
    transformControls.visible = false;
    transformControls.enabled = false;
    enforceGizmoAlwaysOnTop();
    applyGizmoSize();
    scene.add(gizmoHelper);

    transformControls.addEventListener("dragging-changed", (event) => {
      orbit.enabled = !event.value;
      if (event.value) {
        dragSnapshot = captureTransform();
      } else if (dragSnapshot) {
        pushUndo(dragSnapshot);
        dragSnapshot = null;
        syncInspectorFromModel();
        updateBoundsHelper();
      }
      requestRender();
    });
    transformControls.addEventListener("objectChange", () => {
      syncInspectorFromModel();
      updateBoundsHelper();
      requestRender();
    });
    transformControls.addEventListener("change", requestRender);

    scene.add(new THREE.HemisphereLight(0xffffff, 0x3b4252, 1.45));
    const keyLight = new THREE.DirectionalLight(0xffffff, 1.65);
    keyLight.position.set(3, 5, 4);
    scene.add(keyLight);
    const fillLight = new THREE.DirectionalLight(0x88b4ff, 0.85);
    fillLight.position.set(-4, 2, -3);
    scene.add(fillLight);

    gridHelper = new THREE.GridHelper(8, 16, 0x3f4a63, 0x222836);
    scene.add(gridHelper);
    axesHelper = new THREE.AxesHelper(1.5);
    scene.add(axesHelper);

    modelRoot = new THREE.Group();
    modelRoot.name = "ModelRoot";
    scene.add(modelRoot);

    loader = new GLTFLoader();
    webglReady = true;
    resizeViewer();
    requestRender();
  } catch (err) {
    showWebglFallback(err);
  }
}

window.__STUDIO_DEBUG__ = {
  isWebGLReady: () => webglReady,
  getWebGLError: () => webglErrorMsg,
  getRenderCount: () => renderCount,
  getGizmoScale: () => userGizmoScale,
  getActiveTool: () => currentTool,
  isGizmoDepthTestDisabled: () => {
    if (!gizmoHelper) return false;
    let checked = 0;
    let allDisabled = true;
    gizmoHelper.traverse((obj) => {
      if (obj.material) {
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        for (const m of mats) {
          checked += 1;
          if (m.depthTest !== false) allDisabled = false;
        }
      }
    });
    return checked > 0 && allDisabled;
  },
};

function captureTransform() {
  return {
    pos: modelRoot.position.clone(),
    rot: modelRoot.rotation.clone(),
    scale: modelRoot.scale.clone(),
  };
}

function pushUndo(snap) {
  undoStack.push(snap);
  if (undoStack.length > 30) undoStack.shift();
}

function applyTransformSnap(snap) {
  modelRoot.position.copy(snap.pos);
  modelRoot.rotation.copy(snap.rot);
  modelRoot.scale.copy(snap.scale);
  syncInspectorFromModel();
  updateBoundsHelper();
}

function undoTransform() {
  if (!undoStack.length) return;
  applyTransformSnap(undoStack.pop());
  viewerHint.textContent = "已還原上一步變換 (Undo)。";
}

function syncInspectorFromModel() {
  const r2d = 180 / Math.PI;
  tfInputs.posX.value = modelRoot.position.x.toFixed(3);
  tfInputs.posY.value = modelRoot.position.y.toFixed(3);
  tfInputs.posZ.value = modelRoot.position.z.toFixed(3);
  tfInputs.rotX.value = (modelRoot.rotation.x * r2d).toFixed(1);
  tfInputs.rotY.value = (modelRoot.rotation.y * r2d).toFixed(1);
  tfInputs.rotZ.value = (modelRoot.rotation.z * r2d).toFixed(1);
  tfInputs.scaleX.value = modelRoot.scale.x.toFixed(3);
  tfInputs.scaleY.value = modelRoot.scale.y.toFixed(3);
  tfInputs.scaleZ.value = modelRoot.scale.z.toFixed(3);
}

for (const input of Object.values(tfInputs)) {
  input.addEventListener("change", () => {
    pushUndo(captureTransform());
    const d2r = Math.PI / 180;
    modelRoot.position.set(
      parseFloat(tfInputs.posX.value) || 0,
      parseFloat(tfInputs.posY.value) || 0,
      parseFloat(tfInputs.posZ.value) || 0
    );
    modelRoot.rotation.set(
      (parseFloat(tfInputs.rotX.value) || 0) * d2r,
      (parseFloat(tfInputs.rotY.value) || 0) * d2r,
      (parseFloat(tfInputs.rotZ.value) || 0) * d2r
    );
    modelRoot.scale.set(
      Math.max(0.01, parseFloat(tfInputs.scaleX.value) || 1),
      Math.max(0.01, parseFloat(tfInputs.scaleY.value) || 1),
      Math.max(0.01, parseFloat(tfInputs.scaleZ.value) || 1)
    );
    updateBoundsHelper();
  });
}

function updateBoundsHelper() {
  if (boxHelper) {
    scene.remove(boxHelper);
    boxHelper.geometry?.dispose?.();
    boxHelper = null;
  }
  if (!modelRoot.children.length) {
    bboxLabel.textContent = "";
    return;
  }
  const box = new THREE.Box3().setFromObject(modelRoot);
  if (box.isEmpty()) return;
  const size = new THREE.Vector3();
  box.getSize(size);
  bboxLabel.textContent = `${size.x.toFixed(2)}×${size.y.toFixed(2)}×${size.z.toFixed(2)}m`;
  if (showBounds) {
    boxHelper = new THREE.Box3Helper(box, 0x4c9aff);
    scene.add(boxHelper);
  }
  requestRender();
}

function applyWireframe() {
  if (!webglReady || !modelRoot) return;
  modelRoot.traverse((obj) => {
    if (obj.isMesh && obj.material) {
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const m of mats) {
        if ("wireframe" in m) m.wireframe = isWireframe;
      }
    }
  });
  document.getElementById("wireframeBtn").classList.toggle("active", isWireframe);
  requestRender();
}

function setTool(tool) {
  currentTool = tool;
  for (const b of document.querySelectorAll("[data-tool]")) {
    b.classList.toggle("active", b.dataset.tool === tool);
  }
  if (!webglReady || !transformControls || !modelRoot) return;
  if (tool === "orbit" || !modelRoot.children.length) {
    transformControls.detach();
    transformControls.enabled = false;
    transformControls.visible = false;
  } else {
    transformControls.setMode(tool);
    transformControls.attach(modelRoot);
    transformControls.enabled = true;
    transformControls.visible = true;
    enforceGizmoAlwaysOnTop();
    applyGizmoSize();
  }
  viewportEl.dataset.activeTool = tool;
  requestRender();
}

function toggleSpace() {
  if (!webglReady || !transformControls) return;
  isLocal = !isLocal;
  transformControls.setSpace(isLocal ? "local" : "world");
  const btn = document.getElementById("spaceBtn");
  btn.textContent = isLocal ? "Local" : "World";
  btn.classList.toggle("active", isLocal);
}

function toggleSnap() {
  if (!webglReady || !transformControls) return;
  isSnap = !isSnap;
  transformControls.setTranslationSnap(isSnap ? 0.25 : null);
  transformControls.setRotationSnap(isSnap ? THREE.MathUtils.degToRad(15) : null);
  transformControls.setScaleSnap(isSnap ? 0.1 : null);
  document.getElementById("snapBtn").classList.toggle("active", isSnap);
}

function resetTransform() {
  pushUndo(captureTransform());
  modelRoot.position.set(0, 0, 0);
  modelRoot.rotation.set(0, 0, 0);
  modelRoot.scale.set(1, 1, 1);
  syncInspectorFromModel();
  updateBoundsHelper();
  viewerHint.textContent = "已重設物件變換 (Reset Transform)。";
}

function groundToZero() {
  if (!modelRoot.children.length) return;
  pushUndo(captureTransform());
  const box = new THREE.Box3().setFromObject(modelRoot);
  if (!box.isEmpty()) {
    modelRoot.position.y -= box.min.y;
    syncInspectorFromModel();
    updateBoundsHelper();
    viewerHint.textContent = "已將物件著地對齊 Y = 0。";
  }
}

function focusModel() {
  if (!webglReady || !modelRoot || !modelRoot.children.length) return;
  const box = new THREE.Box3().setFromObject(modelRoot);
  if (box.isEmpty()) return;
  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  box.getSize(size);
  box.getCenter(center);
  const maxDim = Math.max(size.x, size.y, size.z, 0.35);
  orbit.target.copy(center);
  const dir = new THREE.Vector3().subVectors(activeCamera.position, orbit.target);
  if (dir.lengthSq() < 1e-4) dir.set(1.4, 1.0, 1.6);
  dir.normalize();
  activeCamera.position.copy(center).addScaledVector(dir, maxDim * 2.1);
  if (isOrtho) updateOrthoFrustum(maxDim * 1.4);
  orbit.update();
  requestRender();
}

function updateOrthoFrustum(halfHeight) {
  const w = Math.max(viewportEl.clientWidth, 200);
  const h = Math.max(viewportEl.clientHeight, 200);
  const aspect = w / h;
  orthoCam.left = -halfHeight * aspect;
  orthoCam.right = halfHeight * aspect;
  orthoCam.top = halfHeight;
  orthoCam.bottom = -halfHeight;
  orthoCam.updateProjectionMatrix();
}

function setCameraView(viewName) {
  if (!webglReady || !modelRoot || !orbit || !activeCamera) return;
  const box = modelRoot.children.length ? new THREE.Box3().setFromObject(modelRoot) : new THREE.Box3(new THREE.Vector3(-0.5, 0, -0.5), new THREE.Vector3(0.5, 1, 0.5));
  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  box.getSize(size);
  box.getCenter(center);
  const dist = Math.max(size.x, size.y, size.z, 0.5) * 2.3;
  const dirs = {
    front: new THREE.Vector3(0, 0, 1),
    back: new THREE.Vector3(0, 0, -1),
    right: new THREE.Vector3(1, 0, 0),
    left: new THREE.Vector3(-1, 0, 0),
    top: new THREE.Vector3(0, 1, 0.001),
    bottom: new THREE.Vector3(0, -1, 0.001),
  };
  const d = (dirs[viewName] || dirs.front).clone().normalize();
  orbit.target.copy(center);
  activeCamera.position.copy(center).addScaledVector(d, dist);
  if (isOrtho) updateOrthoFrustum(dist * 0.55);
  orbit.update();
  viewerHint.textContent = `視角已切換至 ${viewName.toUpperCase()}。`;
  requestRender();
}

function toggleCameraProjection() {
  if (!webglReady || !activeCamera || !orbit || !transformControls) return;
  const pos = activeCamera.position.clone();
  const tgt = orbit.target.clone();
  isOrtho = !isOrtho;
  activeCamera = isOrtho ? orthoCam : perspCam;
  activeCamera.position.copy(pos);
  if (isOrtho) {
    const dist = pos.distanceTo(tgt);
    updateOrthoFrustum(Math.max(dist * 0.45, 0.5));
  }
  orbit.object = activeCamera;
  orbit.target.copy(tgt);
  orbit.update();
  transformControls.camera = activeCamera;
  const btn = document.getElementById("camModeBtn");
  btn.textContent = isOrtho ? "Ortho" : "Persp";
  btn.classList.toggle("active", isOrtho);
  viewportEl.dataset.camMode = isOrtho ? "ortho" : "persp";
  requestRender();
}

// --- Interactive XYZ Orientation Gizmo (2D Canvas synced to camera) ---
function drawOrientationGizmo() {
  const ctx = orientCtx;
  const w = orientCanvas.width;
  const h = orientCanvas.height;
  const cx = w / 2;
  const cy = h / 2;
  const r = 36;
  ctx.clearRect(0, 0, w, h);

  const invQ = activeCamera.quaternion.clone().invert();
  const axes = [
    { name: "right", label: "+X", color: "#ff5c5c", vec: new THREE.Vector3(1, 0, 0) },
    { name: "left", label: "-X", color: "#6b2a2a", vec: new THREE.Vector3(-1, 0, 0) },
    { name: "top", label: "+Y", color: "#52d17a", vec: new THREE.Vector3(0, 1, 0) },
    { name: "bottom", label: "-Y", color: "#275e38", vec: new THREE.Vector3(0, -1, 0) },
    { name: "front", label: "+Z", color: "#4c9aff", vec: new THREE.Vector3(0, 0, 1) },
    { name: "back", label: "-Z", color: "#244775", vec: new THREE.Vector3(0, 0, -1) },
  ].map((a) => {
    const p = a.vec.clone().applyQuaternion(invQ);
    return { ...a, x: cx + p.x * r, y: cy - p.y * r, z: p.z };
  });

  axes.sort((a, b) => a.z - b.z);
  axisHitTargets = axes;

  for (const a of axes) {
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(a.x, a.y);
    ctx.strokeStyle = a.color;
    ctx.lineWidth = a.label.startsWith("+") ? 2.5 : 1.5;
    ctx.stroke();

    ctx.beginPath();
    const radius = a.label.startsWith("+") ? 10 : 7;
    ctx.arc(a.x, a.y, radius, 0, Math.PI * 2);
    ctx.fillStyle = a.color;
    ctx.fill();

    if (a.label.startsWith("+")) {
      ctx.fillStyle = "#0b0f17";
      ctx.font = "bold 9px sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(a.label[1], a.x, a.y + 0.5);
    }
  }
}

orientCanvas.addEventListener("click", (e) => {
  const rect = orientCanvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;
  let best = null;
  let bestD = 15;
  for (const a of axisHitTargets) {
    const d = Math.hypot(mx - a.x, my - a.y);
    if (d < bestD) {
      bestD = d;
      best = a;
    }
  }
  if (best) setCameraView(best.name);
});

// --- Right-Click Fly Mode (Unity Style) ---
window.addEventListener("mouseup", (e) => {
  if (e.button === 2) rightMouseDown = false;
});
window.addEventListener("mousemove", (e) => {
  if (!rightMouseDown || !webglReady || !orbit || !activeCamera) return;
  const dx = e.clientX - lastMouseX;
  const dy = e.clientY - lastMouseY;
  lastMouseX = e.clientX;
  lastMouseY = e.clientY;
  const yaw = -dx * 0.004;
  const pitch = -dy * 0.004;
  const offset = new THREE.Vector3().subVectors(orbit.target, activeCamera.position);
  offset.applyAxisAngle(new THREE.Vector3(0, 1, 0), yaw);
  const right = new THREE.Vector3().crossVectors(offset, new THREE.Vector3(0, 1, 0)).normalize();
  offset.applyAxisAngle(right, pitch);
  orbit.target.copy(activeCamera.position).add(offset);
  requestRender();
});

function ensureFlyLoop() {
  if (flyRafId !== null) return;
  let lastFly = performance.now();
  const tick = (now) => {
    if (!rightMouseDown || flyKeys.size === 0) {
      flyRafId = null;
      return;
    }
    const dt = Math.min((now - lastFly) / 1000, 0.1);
    lastFly = now;
    const speed = 2.6 * dt;
    const fwd = new THREE.Vector3().subVectors(orbit.target, activeCamera.position).normalize();
    const right = new THREE.Vector3().crossVectors(fwd, new THREE.Vector3(0, 1, 0)).normalize();
    const up = new THREE.Vector3(0, 1, 0);
    const move = new THREE.Vector3();
    if (flyKeys.has("w")) move.addScaledVector(fwd, speed);
    if (flyKeys.has("s")) move.addScaledVector(fwd, -speed);
    if (flyKeys.has("d")) move.addScaledVector(right, speed);
    if (flyKeys.has("a")) move.addScaledVector(right, -speed);
    if (flyKeys.has("e")) move.addScaledVector(up, speed);
    if (flyKeys.has("q")) move.addScaledVector(up, -speed);
    activeCamera.position.add(move);
    orbit.target.add(move);
    renderOnce();
    flyRafId = requestAnimationFrame(tick);
  };
  flyRafId = requestAnimationFrame(tick);
}

// --- Toolbar Events ---
for (const b of document.querySelectorAll("[data-tool]")) {
  b.addEventListener("click", () => setTool(b.dataset.tool));
}
document.getElementById("spaceBtn").addEventListener("click", toggleSpace);
document.getElementById("snapBtn").addEventListener("click", toggleSnap);
document.getElementById("wireframeBtn").addEventListener("click", () => { isWireframe = !isWireframe; applyWireframe(); });
document.getElementById("gridBtn").addEventListener("click", (e) => {
  if (!webglReady || !gridHelper) return;
  gridHelper.visible = !gridHelper.visible;
  e.currentTarget.classList.toggle("active", gridHelper.visible);
  requestRender();
});
document.getElementById("axesBtn").addEventListener("click", (e) => {
  if (!webglReady || !axesHelper) return;
  axesHelper.visible = !axesHelper.visible;
  e.currentTarget.classList.toggle("active", axesHelper.visible);
  requestRender();
});
document.getElementById("boundsBtn").addEventListener("click", (e) => {
  showBounds = !showBounds;
  e.currentTarget.classList.toggle("active", showBounds);
  updateBoundsHelper();
});
document.getElementById("camModeBtn").addEventListener("click", toggleCameraProjection);
document.getElementById("focusBtn").addEventListener("click", focusModel);
document.getElementById("resetTfBtn").addEventListener("click", resetTransform);
document.getElementById("groundBtn").addEventListener("click", groundToZero);
document.getElementById("gizmoMinusBtn").addEventListener("click", () => adjustGizmoScale(-0.2));
document.getElementById("gizmoPlusBtn").addEventListener("click", () => adjustGizmoScale(0.2));

// --- Keyboard Shortcuts (disabled when typing in form fields) ---
window.addEventListener("keydown", (e) => {
  if (isInputFocused()) return;
  const k = e.key.toLowerCase();
  if (rightMouseDown && ["w", "a", "s", "d", "q", "e"].includes(k)) {
    flyKeys.add(k);
    ensureFlyLoop();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && k === "z") {
    e.preventDefault();
    undoTransform();
    return;
  }
  if (e.ctrlKey && e.key === "1") {
    e.preventDefault();
    setCameraView("back");
    return;
  }
  if (k === "q") setTool("orbit");
  else if (k === "w" || k === "g") setTool("translate");
  else if (k === "e") setTool("rotate");
  else if (k === "r" || k === "s") setTool("scale");
  else if (k === "x") toggleSpace();
  else if (k === "z") { isWireframe = !isWireframe; applyWireframe(); }
  else if (k === "f") focusModel();
  else if (e.key === "-") adjustGizmoScale(-0.2);
  else if (e.key === "=" || e.key === "+") adjustGizmoScale(0.2);
  else if (e.key === "1") setCameraView("front");
  else if (e.key === "3") setCameraView("right");
  else if (e.key === "7") setCameraView("top");
  else if (e.key === "5") toggleCameraProjection();
});
window.addEventListener("keyup", (e) => flyKeys.delete(e.key.toLowerCase()));

// --- Resize (On-Demand Rendering: no idle 60fps loop!) ---
function resizeViewer() {
  if (!webglReady || !renderer || !perspCam) return;
  const w = Math.max(viewportEl.clientWidth, 200);
  const h = Math.max(viewportEl.clientHeight, 200);
  perspCam.aspect = w / h;
  perspCam.updateProjectionMatrix();
  if (isOrtho) updateOrthoFrustum(orbit.target.distanceTo(activeCamera.position) * 0.45);
  renderer.setSize(w, h, false);
  requestRender();
}
window.addEventListener("resize", resizeViewer);

function setupAnimations(root, clips) {
  if (animRafId !== null) {
    cancelAnimationFrame(animRafId);
    animRafId = null;
  }
  animPlaying = false;
  if (animPlayBtn) animPlayBtn.textContent = "Play";
  if (animMixer) {
    animMixer.stopAllAction();
    animMixer = null;
  }
  animClips = clips || [];
  activeAction = null;
  if (!animBar || !animClipSelect || !animClips.length) {
    if (animBar) animBar.style.display = "none";
    return;
  }
  animBar.style.display = "flex";
  animClipSelect.innerHTML = "";
  animClips.forEach((clip, idx) => {
    const opt = document.createElement("option");
    opt.value = String(idx);
    opt.textContent = clip.name || `Clip ${idx + 1}`;
    animClipSelect.appendChild(opt);
  });
  animMixer = new THREE.AnimationMixer(root);
  selectAnimClip(0);
}

function selectAnimClip(idx) {
  if (!animMixer || !animClips[idx]) return;
  if (activeAction) activeAction.stop();
  activeAction = animMixer.clipAction(animClips[idx]);
  activeAction.timeScale = animSpeedSelect ? (parseFloat(animSpeedSelect.value) || 1.0) : 1.0;
  const wantLoop = animLoopToggle ? animLoopToggle.checked : true;
  activeAction.setLoop(wantLoop ? THREE.LoopRepeat : THREE.LoopOnce, wantLoop ? Infinity : 1);
  activeAction.clampWhenFinished = !wantLoop;
  activeAction.reset().play();
  animMixer.update(0);
  updateAnimUI();
  requestRender();
}

function updateAnimUI() {
  if (!activeAction) return;
  const dur = Math.max(0.001, activeAction.getClip().duration || 0.001);
  const t = Math.max(0, Math.min(dur, activeAction.time % dur));
  if (animScrub) animScrub.value = String(t / dur);
  if (animTimeLabel) animTimeLabel.textContent = `${t.toFixed(2)} / ${dur.toFixed(2)}s`;
}

function animTick(now) {
  if (!animPlaying || !animMixer) {
    animRafId = null;
    return;
  }
  const dt = Math.min((now - animLastTime) / 1000, 0.1);
  animLastTime = now;
  animMixer.update(dt);
  updateAnimUI();
  renderOnce();
  animRafId = requestAnimationFrame(animTick);
}

if (animPlayBtn) {
  animPlayBtn.addEventListener("click", () => {
    if (!animMixer) return;
    animPlaying = !animPlaying;
    animPlayBtn.textContent = animPlaying ? "Pause" : "Play";
    if (animPlaying) {
      animLastTime = performance.now();
      animRafId = requestAnimationFrame(animTick);
    }
  });
}
if (animClipSelect) {
  animClipSelect.addEventListener("change", () => selectAnimClip(parseInt(animClipSelect.value, 10) || 0));
}
if (animSpeedSelect) {
  animSpeedSelect.addEventListener("change", () => {
    if (activeAction) activeAction.timeScale = parseFloat(animSpeedSelect.value) || 1.0;
  });
}
if (animLoopToggle) {
  animLoopToggle.addEventListener("change", () => {
    if (!activeAction) return;
    const wantLoop = animLoopToggle.checked;
    activeAction.setLoop(wantLoop ? THREE.LoopRepeat : THREE.LoopOnce, wantLoop ? Infinity : 1);
    activeAction.clampWhenFinished = !wantLoop;
  });
}
if (addMotionBtn && addMotionInput) {
  addMotionBtn.addEventListener("click", async () => {
    const prompt = (addMotionInput.value || "").trim();
    if (!prompt || !selectedJobId) return;
    addMotionBtn.disabled = true;
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/animate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ motion_prompt: prompt }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      addMotionInput.value = "";
      viewerHint.textContent = `已送出追加動作：${prompt}，正在刷新資產…`;
      if (typeof refreshJobs === "function") await refreshJobs();
      if (loadedUrl) {
        const prev = loadedUrl;
        loadedUrl = "";
        loadGlb(prev, activeAssetLabel?.textContent || "model");
      }
    } catch (err) {
      viewerHint.textContent = `追加動作失敗：${err.message}`;
    } finally {
      addMotionBtn.disabled = false;
    }
  });
}
if (faceVrmBtn) {
  faceVrmBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    faceVrmBtn.disabled = true;
    viewerHint.textContent = "正在注入 ARKit 52 表情並匯出 VRM 1.0…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/face_vrm`, { method: "POST" });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `已完成 ARKit 52（${data.injection?.shape_key_count ?? 52} 鍵）與 VRM 1.0 匯出！`;
      if (data.vrm_url) {
        const a = document.createElement("a");
        a.className = "btn small";
        a.href = data.vrm_url;
        a.download = `${selectedJobId}.vrm`;
        a.textContent = "Download VRM";
        variantBar.appendChild(a);
      }
      if (data.expression_sheet_url) {
        const img = document.createElement("img");
        img.src = data.expression_sheet_url;
        img.alt = "ARKit 52 Expression Sheet";
        img.style.marginTop = "10px";
        qcSheetWrap.appendChild(img);
      }
    } catch (err) {
      viewerHint.textContent = `VRM 匯出失敗：${err.message}`;
    } finally {
      faceVrmBtn.disabled = false;
    }
  });
}
if (mocapBtn && mocapVideoInput) {
  mocapBtn.addEventListener("click", () => {
    if (selectedJobId) mocapVideoInput.click();
  });
  mocapVideoInput.addEventListener("change", async () => {
    const file = mocapVideoInput.files?.[0];
    if (!file || !selectedJobId) return;
    mocapBtn.disabled = true;
    viewerHint.textContent = `正在上傳影片反推 3D 動作：${file.name}…`;
    try {
      const fd = new FormData();
      fd.append("video", file);
      fd.append("clip_name", file.name.replace(/\.[^.]+$/, "") || "mocap_clip");
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/mocap`, { method: "POST", body: fd });
      const data = await r.json();
      if (!r.ok || data.ok === false) throw new Error(data.error || data.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `已完成影片動捕並合併至 NLA：${data.clip_name}`;
      await refreshJobs();
      if (loadedUrl) {
        const prev = loadedUrl;
        loadedUrl = "";
        loadGlb(prev, activeAssetLabel?.textContent || "model");
      }
    } catch (err) {
      viewerHint.textContent = `影片動捕失敗：${err.message}`;
    } finally {
      mocapBtn.disabled = false;
      mocapVideoInput.value = "";
    }
  });
}
if (animScrub) {
  animScrub.addEventListener("input", () => {
    if (!activeAction || !animMixer) return;
    const dur = Math.max(0.001, activeAction.getClip().duration || 0.001);
    activeAction.time = parseFloat(animScrub.value) * dur;
    animMixer.update(0);
    updateAnimUI();
    requestRender();
  });
}

// --- GLB Loading ---
function loadGlb(url, label, previewNote = "") {
  if (!webglReady || !loader || !modelRoot) return;
  if (!url || url === loadedUrl) return;
  loadedUrl = url;
  viewerHint.textContent = previewNote ? `載入中：${label}（${previewNote}）…` : `載入中：${label} …`;
  loader.load(
    url,
    (gltf) => {
      transformControls.detach();
      while (modelRoot.children.length > 0) {
        modelRoot.remove(modelRoot.children[0]);
      }
      modelRoot.position.set(0, 0, 0);
      modelRoot.rotation.set(0, 0, 0);
      modelRoot.scale.set(1, 1, 1);

      const root = gltf.scene;
      const box = new THREE.Box3().setFromObject(root);
      const size = new THREE.Vector3();
      const center = new THREE.Vector3();
      box.getSize(size);
      box.getCenter(center);

      // Center XZ and ground Y=0 inside modelRoot
      root.position.x -= center.x;
      root.position.z -= center.z;
      root.position.y -= box.min.y;
      modelRoot.add(root);

      const diag = size.length() || 1.0;
      autoGizmoBase = Math.max(0.85, Math.min(1.6, diag * 0.55));
      enforceGizmoAlwaysOnTop();
      applyGizmoSize();

      undoStack = [];
      setupAnimations(root, gltf.animations || []);
      applyWireframe();
      syncInspectorFromModel();
      updateBoundsHelper();
      focusModel();
      if (currentTool !== "orbit") {
        transformControls.setMode(currentTool);
        transformControls.attach(modelRoot);
        transformControls.enabled = true;
        transformControls.visible = true;
        enforceGizmoAlwaysOnTop();
      }
      const noteSuffix = previewNote ? ` ｜ ${previewNote}` : "";
      viewerHint.textContent = `已載入 ${label}（${size.x.toFixed(2)} × ${size.y.toFixed(2)} × ${size.z.toFixed(2)} m）${noteSuffix}`;
      requestRender();
    },
    undefined,
    (err) => {
      viewerHint.textContent = `GLB 載入失敗：${err?.message || err}`;
      console.error("GLTFLoader error:", err);
    }
  );
}

// --- Tabs & Filters ---
for (const btn of document.querySelectorAll(".tab")) {
  btn.addEventListener("click", () => {
    for (const b of document.querySelectorAll(".tab")) b.classList.remove("active");
    for (const c of document.querySelectorAll(".tab-content")) c.classList.remove("active");
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "preview") resizeViewer();
    if (btn.dataset.tab === "doctor" && typeof loadDoctorAndRigStudio === "function") loadDoctorAndRigStudio();
  });
}

for (const fb of document.querySelectorAll(".filter-btn")) {
  fb.addEventListener("click", () => {
    jobFilter = fb.dataset.filter;
    for (const b of document.querySelectorAll(".filter-btn")) b.classList.toggle("active", b === fb);
    renderJobList();
  });
}

// --- Health Check ---
function updateSpellcastBadge(online) {
  if (!scLiveBadge) return;
  scLiveBadge.textContent = online ? "ONLINE" : "OFFLINE";
  scLiveBadge.className = `badge ${online ? "PASS" : "SKIP"}`;
}

async function refreshHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    const leaseOk = data.gpu_lease?.available ? "gpu-lease 連線正常" : "gpu-lease 不可用";
    healthBar.textContent = `Engine: ${data.engines.length} ｜ 並發上限: ${data.max_concurrent_heavy_stages} ｜ ${leaseOk}`;
    updateSpellcastBadge(Boolean(data.spellcast_sidecar?.sidecar_online));
  } catch {
    healthBar.textContent = "健康檢查失敗";
  }
}

// --- Details Panel ---
function renderDetails(job) {
  activeAssetLabel.textContent = `${job.asset_id} (${job.status})`;
  variantBar.innerHTML = "";
  for (const v of job.glb_variants || []) {
    const b = document.createElement("button");
    b.className = "btn small";
    b.textContent = v.name;
    b.addEventListener("click", () => loadGlb(v.url, `${job.asset_id}/${v.name}`));
    variantBar.appendChild(b);
  }

  if (job.qc_sheet_url) {
    qcSheetWrap.innerHTML = `<img src="${job.qc_sheet_url}" alt="6-View QC Sheet" />`;
  } else {
    qcSheetWrap.innerHTML = `<p class="hint">此資產尚無 Tier-2 六視角診斷拼圖。</p>`;
  }

  const videoWrap = document.getElementById("previewVideoWrap");
  if (videoWrap) {
    if (job.preview_video_url) {
      videoWrap.innerHTML = `<video controls loop playsinline muted src="${job.preview_video_url}" style="max-width:100%;max-height:70vh;border-radius:8px;border:1px solid var(--border);"></video>`;
    } else {
      videoWrap.innerHTML = `<p class="hint">此資產尚無轉盤／動作預覽影片（preview.mp4）。</p>`;
    }
  }

  const t1 = job.tier1_summary;
  if (t1) {
    const rows = (t1.gates || [])
      .map((g) => `<div class="gate-row"><span>${g.id}</span><span class="badge ${g.status}">${g.status}</span></div>`)
      .join("");
    tier1Details.innerHTML = `
      <div>結果：<strong>${t1.passed ? "PASS" : "FAIL"}</strong> ｜ 三角面：${t1.total_tris ?? "-"} ｜ 殼體：${t1.disconnected_shells ?? "-"} ｜ min_z：${t1.min_z ?? "-"}</div>
      <div style="margin-top:6px">${rows}</div>
    `;
  } else {
    tier1Details.textContent = "尚無 Tier-1 報告";
  }

  const t2 = job.tier2_summary;
  if (t2) {
    const v = t2.verdict || {};
    const rows = Object.entries(v)
      .filter(([, val]) => typeof val === "boolean")
      .map(([k, val]) => `<div class="gate-row"><span>${k}</span><span class="badge ${val ? "PASS" : "FAIL"}">${val ? "TRUE" : "FALSE"}</span></div>`)
      .join("");
    tier2Details.innerHTML = `
      <div>結果：<strong>${t2.overall_pass ? "PASS" : "FAIL"}</strong> ｜ 模型：${t2.model || "-"} ｜ 信心：${v.confidence ?? "-"}</div>
      <div style="margin-top:6px">${rows}</div>
    `;
  } else {
    tier2Details.textContent = "尚無 Tier-2 VLM 報告";
  }
}

function selectJob(job) {
  selectedJobId = job.job_id;
  renderDetails(job);
  if (job.preview_glb_url) loadGlb(job.preview_glb_url, `${job.asset_id}/${job.preview_glb_name}`, job.preview_note || "");
  for (const el of jobListEl.querySelectorAll(".job-card")) {
    el.classList.toggle("selected", el.dataset.jobId === selectedJobId);
  }
}

function renderJobList() {
  jobListEl.innerHTML = "";
  const list = jobFilter === "published" ? jobsCache.filter((j) => j.status === "PUBLISHED") : jobsCache;
  for (const job of list) {
    const card = document.createElement("div");
    card.className = "job-card" + (job.job_id === selectedJobId ? " selected" : "");
    card.dataset.jobId = job.job_id;

    const tris = job.tier1_summary?.total_tris ?? job.engine_stats?.shape_faces ?? "-";
    const parts = job.engine_stats?.parts ? ` ｜ 分件: ${job.engine_stats.parts}` : "";
    card.innerHTML = `
      <div class="job-top">
        <span class="job-title">${job.asset_id}</span>
        <span class="badge ${job.status}">${job.status}</span>
      </div>
      <div class="job-meta">${job.asset_type || job.category} ｜ ${job.profile || "commercial_clean"} ｜ 面數: ${tris}${parts}</div>
      <div class="job-actions"></div>
    `;

    const actions = card.querySelector(".job-actions");
    if (job.download_glb_url) {
      const dl = document.createElement("a");
      dl.className = "btn small";
      dl.href = job.download_glb_url;
      dl.download = `${job.asset_id}.glb`;
      dl.textContent = "Download GLB";
      dl.addEventListener("click", (e) => e.stopPropagation());
      actions.appendChild(dl);
    }

    if (job.status === "FAILED" || job.status === "QUARANTINE") {
      const retryBtn = document.createElement("button");
      retryBtn.className = "btn small";
      retryBtn.textContent = "Retry";
      retryBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        await fetch(`/api/jobs/${encodeURIComponent(job.job_id)}/retry`, { method: "POST" });
        refreshJobs();
      });
      actions.appendChild(retryBtn);
    }

    if (job.preview_glb_name) {
      for (const eng of ["godot", "unity", "threejs"]) {
        const expBtn = document.createElement("button");
        expBtn.className = "btn small";
        expBtn.textContent = `Export ${eng}`;
        expBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const r = await fetch(`/api/jobs/${encodeURIComponent(job.job_id)}/export`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ engine: eng }),
          });
          const j = await r.json();
          viewerHint.textContent = r.ok ? `已匯出至 ${j.destination_path}` : `匯出失敗：${j.detail || r.status}`;
        });
        actions.appendChild(expBtn);
      }
    }

    card.addEventListener("click", () => selectJob(job));
    jobListEl.appendChild(card);
  }
}

async function refreshJobs() {
  try {
    const res = await fetch("/api/jobs");
    const data = await res.json();
    jobsCache = data.jobs || [];
    renderJobList();

    if (!selectedJobId) {
      const firstGlb = jobsCache.find((j) => j.status === "PUBLISHED" && j.preview_glb_url) || jobsCache.find((j) => j.preview_glb_url);
      if (firstGlb) selectJob(firstGlb);
    } else {
      const cur = jobsCache.find((j) => j.job_id === selectedJobId);
      if (cur) renderDetails(cur);
    }
  } catch (e) {
    console.error("Failed to refresh jobs:", e);
  }
}

document.getElementById("refreshBtn").addEventListener("click", refreshJobs);

// --- 4-View Reference Image Upload Slots ---
const VIEW_SLOTS = [
  { key: "front", inputId: "refFront", previewId: "prevFront" },
  { key: "back", inputId: "refBack", previewId: "prevBack" },
  { key: "left", inputId: "refLeft", previewId: "prevLeft" },
  { key: "right", inputId: "refRight", previewId: "prevRight" },
];

function updateRefModeHint() {
  if (!refModeHint) return;
  const filled = VIEW_SLOTS.filter((s) => {
    const el = document.getElementById(s.inputId);
    return el && el.files && el.files.length > 0;
  }).length;
  if (filled === 0) refModeHint.textContent = "1 張正面＝單視角；2–4 張＝多視角";
  else if (filled === 1) refModeHint.textContent = "已選 1 張（單視角 image_to_3d）";
  else refModeHint.textContent = `已選 ${filled} 張（多視角 multiview_to_3d）`;
}

function updateSlotPreview(slot) {
  const input = document.getElementById(slot.inputId);
  const img = document.getElementById(slot.previewId);
  if (!input || !img) return;
  const wrap = input.closest(".ref-slot");
  const placeholder = wrap?.querySelector(".ref-placeholder");
  const clearBtn = wrap?.querySelector(".ref-clear");
  const file = input.files && input.files[0];
  if (file) {
    img.src = URL.createObjectURL(file);
    img.hidden = false;
    if (placeholder) placeholder.hidden = true;
    if (clearBtn) clearBtn.hidden = false;
    wrap?.classList.add("has-file");
  } else {
    img.removeAttribute("src");
    img.hidden = true;
    if (placeholder) placeholder.hidden = false;
    if (clearBtn) clearBtn.hidden = true;
    wrap?.classList.remove("has-file");
  }
  updateRefModeHint();
}

for (const slot of VIEW_SLOTS) {
  const input = document.getElementById(slot.inputId);
  if (!input) continue;
  const wrap = input.closest(".ref-slot");
  input.addEventListener("change", () => updateSlotPreview(slot));
  if (wrap) {
    wrap.addEventListener("dragover", (e) => { e.preventDefault(); wrap.classList.add("dragover"); });
    wrap.addEventListener("dragleave", () => wrap.classList.remove("dragover"));
    wrap.addEventListener("drop", (e) => {
      e.preventDefault();
      wrap.classList.remove("dragover");
      if (e.dataTransfer?.files?.length) {
        const dt = new DataTransfer();
        dt.items.add(e.dataTransfer.files[0]);
        input.files = dt.files;
        updateSlotPreview(slot);
      }
    });
    const clearBtn = wrap.querySelector(".ref-clear");
    if (clearBtn) {
      clearBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        input.value = "";
        updateSlotPreview(slot);
      });
    }
  }
}

// --- Flexible Category Presets ---
if (categorySelect) {
  categorySelect.addEventListener("change", () => {
    const val = categorySelect.value;
    if (customTypeWrap) customTypeWrap.style.display = val === "custom" ? "flex" : "none";
    const rigChk = jobForm?.elements?.enable_rigging;
    if (["hero", "character", "npc", "creature"].includes(val)) {
      if (targetTrisInput) targetTrisInput.value = "20000";
      if (rigChk && ["character", "npc"].includes(val)) rigChk.checked = true;
    } else if (["modular", "environment"].includes(val)) {
      if (targetTrisInput) targetTrisInput.value = "3500";
    } else {
      if (targetTrisInput) targetTrisInput.value = "4000";
    }
  });
}

// --- RAG 3D Asset Search ---
const ragSearchBtn = document.getElementById("ragSearchBtn");
const ragQueryInput = document.getElementById("ragQueryInput");
const ragCategorySelect = document.getElementById("ragCategorySelect");
const ragMaxTrisInput = document.getElementById("ragMaxTrisInput");
const ragRiggedChk = document.getElementById("ragRiggedChk");
const ragStatus = document.getElementById("ragStatus");
const ragResults = document.getElementById("ragResults");

async function runRagSearch() {
  if (!ragQueryInput || !ragStatus || !ragResults) return;
  const q = ragQueryInput.value.trim();
  if (!q) {
    ragStatus.textContent = "請先輸入關鍵字";
    return;
  }
  const params = new URLSearchParams({ q });
  if (ragCategorySelect?.value) params.set("category", ragCategorySelect.value);
  if (ragMaxTrisInput?.value) params.set("max_tris", ragMaxTrisInput.value);
  if (ragRiggedChk?.checked) params.set("rigged_only", "true");
  ragStatus.textContent = "檢索中…";
  ragResults.innerHTML = "";
  try {
    const r = await fetch(`/api/rag/search?${params.toString()}`);
    const data = await r.json();
    if (!r.ok) {
      ragStatus.textContent = `檢索失敗：${data.detail || r.status}`;
      return;
    }
    const hits = data.hits || data.results || [];
    ragStatus.textContent = `命中 ${hits.length} 筆`;
    for (const h of hits) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn small";
      btn.style.cssText = "text-align:left;display:flex;justify-content:space-between;gap:4px;";
      const score = typeof h.score === "number" ? h.score.toFixed(2) : "-";
      btn.innerHTML = `<span>${h.asset_id} <small style="color:var(--muted)">(${h.category}, ${h.tris ?? "-"} tris)</small></span><span class="badge ${h.reuse_recommended ? "PASS" : "WARN"}">${score}</span>`;
      btn.addEventListener("click", () => {
        const match = jobsCache.find((j) => j.asset_id === h.asset_id);
        if (match) selectJob(match);
      });
      ragResults.appendChild(btn);
    }
  } catch (err) {
    ragStatus.textContent = `檢索錯誤：${err}`;
  }
}
if (ragSearchBtn) ragSearchBtn.addEventListener("click", runRagSearch);
if (ragQueryInput) {
  ragQueryInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); runRagSearch(); }
  });
}

// --- Submit Job ---
jobForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  formStatus.className = "status-msg";
  formStatus.textContent = "送出任務中…";
  const fd = new FormData(jobForm);
  for (const name of ["part_split", "enable_rigging", "mock_vlm", "dry_run_gen"]) {
    fd.set(name, jobForm.elements[name].checked ? "true" : "false");
  }
  try {
    const res = await fetch("/api/jobs", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) {
      formStatus.className = "status-msg err";
      formStatus.textContent = `錯誤：${data.detail || res.status}`;
      return;
    }
    formStatus.className = "status-msg ok";
    formStatus.textContent = `已建立任務：${data.job_id}（${data.status}）`;
    selectedJobId = data.job_id;
    refreshJobs();
  } catch (err) {
    formStatus.className = "status-msg err";
    formStatus.textContent = `送出失敗：${err}`;
  }
});

// --- Spellcast3D Sidecar Export Relay ---
const scRefreshBtn = document.getElementById("scRefreshBtn");
const scStatus = document.getElementById("scStatus");
const scExportList = document.getElementById("scExportList");
if (scRefreshBtn && scExportList) {
  scRefreshBtn.addEventListener("click", async () => {
    scStatus.textContent = "掃描中…";
    try {
      const r = await fetch("/api/spellcast/exports");
      const data = await r.json();
      updateSpellcastBadge(Boolean(data.sidecar_online));
      scExportList.innerHTML = "";
      if (!data.sidecar_available) {
        scStatus.textContent = "側車 exports 目錄尚未建立";
        return;
      }
      scStatus.textContent = `找到 ${data.count} 個檔案（${data.sidecar_online ? "側車在線" : "側車離線"}）`;
      for (const f of data.files || []) {
        const row = document.createElement("div");
        row.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:4px;font-size:11px;background:var(--panel-alt);padding:4px 6px;border-radius:5px;";
        const label = document.createElement("span");
        label.textContent = f.rel_path;
        label.style.wordBreak = "break-all";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn small";
        btn.textContent = "Import";
        btn.addEventListener("click", async () => {
          scStatus.textContent = `匯入 ${f.name} 中…`;
          const cat = document.getElementById("scCategorySelect")?.value || "prop";
          const runRetopo = document.getElementById("scRetopoChk")?.checked ?? true;
          const enableRig = document.getElementById("scRigChk")?.checked ?? false;
          const ir = await fetch("/api/spellcast/import", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              rel_path: f.rel_path,
              category: cat,
              profile: "personal_unrestricted",
              run_retopo_bake: runRetopo,
              enable_rigging: enableRig,
            }),
          });
          const ij = await ir.json();
          scStatus.textContent = ir.ok ? `已接力任務 ${ij.job_id}` : `匯入失敗：${ij.detail || ir.status}`;
          if (ir.ok) refreshJobs();
        });
        row.appendChild(label);
        row.appendChild(btn);
        scExportList.appendChild(row);
      }
    } catch (err) {
      scStatus.textContent = `掃描失敗：${err}`;
    }
  });
}

// --- Theme Kit Batch Generator (M-H) ---
const kitSubmitBtn = document.getElementById("kitSubmitBtn");
const kitThemeInput = document.getElementById("kitThemeInput");
const kitDryRunChk = document.getElementById("kitDryRunChk");
const kitStatus = document.getElementById("kitStatus");
if (kitSubmitBtn && kitThemeInput && kitStatus) {
  kitSubmitBtn.addEventListener("click", async () => {
    const theme = kitThemeInput.value.trim();
    if (!theme) {
      kitStatus.textContent = "請先輸入主題描述";
      return;
    }
    kitSubmitBtn.disabled = true;
    kitStatus.textContent = "排程主題包中…";
    try {
      const r = await fetch("/api/kits", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          theme,
          dry_run: kitDryRunChk ? kitDryRunChk.checked : true,
          mock_vlm: true,
        }),
      });
      const data = await r.json();
      if (!r.ok) {
        kitStatus.textContent = `排程失敗：${data.detail || r.status}`;
      } else {
        kitStatus.textContent = `已排程 ${data.kit_name}（${data.item_count} 件，併發上限 ${data.max_concurrent_heavy_stages}）`;
        refreshJobs();
      }
    } catch (err) {
      kitStatus.textContent = `送出錯誤：${err}`;
    } finally {
      kitSubmitBtn.disabled = false;
    }
  });
}

// --- Generate 3D World (M-D) ---
const worldSubmitBtn = document.getElementById("worldSubmitBtn");
const worldPromptInput = document.getElementById("worldPromptInput");
const worldDryRunChk = document.getElementById("worldDryRunChk");
const worldStatus = document.getElementById("worldStatus");
const worldWitnessLink = document.getElementById("worldWitnessLink");
if (worldSubmitBtn && worldPromptInput && worldStatus) {
  worldSubmitBtn.addEventListener("click", async () => {
    const prompt = worldPromptInput.value.trim();
    if (!prompt) {
      worldStatus.textContent = "請先輸入大世界描述";
      return;
    }
    worldSubmitBtn.disabled = true;
    worldStatus.textContent = "建置大世界中…";
    try {
      const r = await fetch("/api/worlds", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt,
          dry_run: worldDryRunChk ? worldDryRunChk.checked : true,
          use_llm: false,
        }),
      });
      const data = await r.json();
      if (!r.ok) {
        worldStatus.textContent = `建置失敗：${data.detail || r.status}`;
      } else {
        worldStatus.textContent = `已完成：${data.world_id} (${data.status})`;
        if (worldWitnessLink && data.witness_url) {
          worldWitnessLink.href = data.witness_url;
        }
      }
    } catch (err) {
      worldStatus.textContent = `請求失敗：${err.message}`;
    } finally {
      worldSubmitBtn.disabled = false;
    }
  });
}

// --- Variant (M-E), Destructible (M-C), 3D Print STL (M-G) ---
const variantStyleSelect = document.getElementById("variantStyleSelect");
const variantGenBtn = document.getElementById("variantGenBtn");
const destructibleBtn = document.getElementById("destructibleBtn");
const exportStlBtn = document.getElementById("exportStlBtn");

if (variantGenBtn) {
  variantGenBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    const style = variantStyleSelect ? variantStyleSelect.value : "snow";
    variantGenBtn.disabled = true;
    viewerHint.textContent = `正在生成 ${style} 材質變體…`;
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/variant`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ variant: style }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `已生成 ${style} 變體！`;
      if (data.out_glb_url) loadGlb(data.out_glb_url, `${selectedJobId}/${style}`);
    } catch (err) {
      viewerHint.textContent = `材質變體失敗：${err.message}`;
    } finally {
      variantGenBtn.disabled = false;
    }
  });
}
if (destructibleBtn) {
  destructibleBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    destructibleBtn.disabled = true;
    viewerHint.textContent = "正在生成可破壞破碎對組（intact / fractured）…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/destructible`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pieces: 8 }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `已生成 ${data.piece_count} 塊水密破碎碎片！`;
      if (data.fractured_url) loadGlb(data.fractured_url, `${selectedJobId}/fractured`);
    } catch (err) {
      viewerHint.textContent = `破碎生成失敗：${err.message}`;
    } finally {
      destructibleBtn.disabled = false;
    }
  });
}
if (exportStlBtn) {
  exportStlBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    exportStlBtn.disabled = true;
    viewerHint.textContent = "正在匯出 120mm 水密 3D 列印 .stl…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/export_3dprint`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ height_mm: 120.0 }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `已匯出 3D 列印 STL（${data.tri_count} 三角面）！`;
      if (data.stl_url) {
        const a = document.createElement("a");
        a.className = "btn small";
        a.href = data.stl_url;
        a.download = `${selectedJobId}_120mm.stl`;
        a.textContent = "Download STL";
        variantBar.appendChild(a);
      }
    } catch (err) {
      viewerHint.textContent = `STL 匯出失敗：${err.message}`;
    } finally {
      exportStlBtn.disabled = false;
    }
  });
}

// --- AI Doctor & Rig Studio (P3-4A-Plus) ---
const doctorReportBox = document.getElementById("doctorReportBox");
const rigStudioBox = document.getElementById("rigStudioBox");
const doctorDiagnoseBtn = document.getElementById("doctorDiagnoseBtn");
const doctorAutoRepairBtn = document.getElementById("doctorAutoRepairBtn");
const rigStudioRefreshBtn = document.getElementById("rigStudioRefreshBtn");
const meApplyBtn = document.getElementById("meApplyBtn");
const meStatusMsg = document.getElementById("meStatusMsg");

async function loadDoctorAndRigStudio() {
  if (!selectedJobId) return;
  if (doctorReportBox) {
    doctorReportBox.textContent = "診斷中…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/diagnose`);
      const d = await r.json();
      if (!r.ok) {
        doctorReportBox.textContent = `診斷失敗：${d.detail || r.status}`;
      } else {
        const acts = (d.recommended_actions || []).join(", ") || "無需修復";
        const rs = d.robe_sticking;
        const rsHtml = rs && rs.ok
          ? `<div>Robe Sticking: <strong>${rs.sticking_detected ? "DETECTED" : "CLEAN"}</strong> (web=${rs.webbing_ratio}, bleed=${rs.cross_bleed_ratio}, wall=${rs.center_wall_ratio})</div>`
          : "";
        doctorReportBox.innerHTML = `
          <div>狀態：<strong>${d.healthy ? "HEALTHY" : "NEEDS_REPAIR"}</strong></div>
          <div>建議修復：<code>${acts}</code></div>
          <div style="margin-top:4px;">Mesh: ${(d.issues?.mesh_topology || []).join("; ") || "OK"}</div>
          <div>UV/Tex: ${(d.issues?.uv_texture || []).join("; ") || "OK"}</div>
          <div>Rig: ${(d.issues?.rigging || []).join("; ") || "OK"}</div>
          ${rsHtml}
        `;
      }
    } catch (err) {
      doctorReportBox.textContent = `診斷錯誤：${err}`;
    }
  }
  if (rigStudioBox) {
    rigStudioBox.textContent = "讀取骨架與 Motion QA 中…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/rig_studio`);
      const s = await r.json();
      if (!r.ok) {
        rigStudioBox.textContent = `讀取失敗：${s.detail || r.status}`;
      } else {
        const rows = (s.clips || [])
          .map((c) => `<div class="gate-row"><span>${c.clip_name} (${c.duration_s}s)</span><span class="badge ${c.grade === "PASS" ? "PASS" : "WARN"}">${c.grade} | score:${c.foot_sliding_score ?? "-"} | slide:${c.slide_m}m | skate:${c.skate_ratio ?? "-"} | pen:${c.max_penetration_mm ?? 0}mm | jerk:${c.mean_jerk_m_s3 ?? 0}</span></div>`)
          .join("");
        rigStudioBox.innerHTML = `
          <div>骨骼：<strong>${s.bone_count}</strong>（Humanoid 覆蓋 ${s.humanoid_coverage_pct}%）｜G7 max_inf: ${s.g7_max_influences}</div>
          <div style="margin-top:6px;">${rows || "無動作軌"}</div>
        `;
      }
    } catch (err) {
      rigStudioBox.textContent = `讀取錯誤：${err}`;
    }
  }
}

if (doctorDiagnoseBtn) doctorDiagnoseBtn.addEventListener("click", loadDoctorAndRigStudio);
if (rigStudioRefreshBtn) rigStudioRefreshBtn.addEventListener("click", loadDoctorAndRigStudio);
if (doctorAutoRepairBtn) {
  doctorAutoRepairBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    doctorAutoRepairBtn.disabled = true;
    if (doctorReportBox) doctorReportBox.textContent = "執行自癒修復與 Tier-1 複驗中…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/auto_repair`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      viewerHint.textContent = `自癒修復完成：Tier-1 ${d.tier1_passed ? "PASS" : "FAIL"}`;
      if (d.repaired_glb_url) loadGlb(d.repaired_glb_url, `${selectedJobId}/repaired`);
      await loadDoctorAndRigStudio();
    } catch (err) {
      if (doctorReportBox) doctorReportBox.textContent = `修復失敗：${err.message}`;
    } finally {
      doctorAutoRepairBtn.disabled = false;
    }
  });
}
if (meApplyBtn) {
  meApplyBtn.addEventListener("click", async () => {
    if (!selectedJobId) return;
    meApplyBtn.disabled = true;
    if (meStatusMsg) meStatusMsg.textContent = "套用動作編修與重算 Motion QA 中…";
    try {
      const r = await fetch(`/api/jobs/${encodeURIComponent(selectedJobId)}/motion_edit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          clip_name: document.getElementById("meClipName")?.value || "",
          speed_scale: parseFloat(document.getElementById("meSpeedScale")?.value || "1.0"),
          arm_spread_deg: parseFloat(document.getElementById("meArmSpread")?.value || "0"),
          loop_blend_frames: parseInt(document.getElementById("meLoopFrames")?.value || "6", 10),
          clean_foot_sliding: document.getElementById("meCleanFootChk")?.checked ?? true,
          mirror_lr: document.getElementById("meMirrorChk")?.checked ?? false,
          render_video: false,
        }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      if (meStatusMsg) meStatusMsg.textContent = `已完成動作編修（動作數 ${d.after?.clip_count ?? "-"}）`;
      await loadDoctorAndRigStudio();
      if (loadedUrl) {
        const prev = loadedUrl;
        loadedUrl = "";
        loadGlb(prev, activeAssetLabel?.textContent || "model");
      }
    } catch (err) {
      if (meStatusMsg) meStatusMsg.textContent = `編修失敗：${err.message}`;
    } finally {
      meApplyBtn.disabled = false;
    }
  });
}

// Init: API & UI FIRST (never blocked by WebGL errors!)
refreshHealth();
refreshJobs();
setInterval(refreshJobs, 5000);
initWebGL();
if (webglReady) setTool("orbit");
