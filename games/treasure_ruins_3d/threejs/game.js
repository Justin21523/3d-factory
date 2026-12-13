import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const hud = document.getElementById("hud");

async function main() {
  const layoutResp = await fetch("/layout/level_layout.json");
  const layout = await layoutResp.json();

  const sim = new window.TreasureSimModule.TreasureSim(layout);

  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setSize(window.innerWidth || 960, window.innerHeight || 540);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  document.body.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x1b2433);
  scene.add(new THREE.HemisphereLight(0xdde8ff, 0x3a3228, 1.35));
  const dir = new THREE.DirectionalLight(0xffffff, 1.6);
  dir.position.set(10, 18, 10);
  scene.add(dir);

  const camera = new THREE.PerspectiveCamera(50, (window.innerWidth || 960) / (window.innerHeight || 540), 0.1, 120);

  // Ground + grid
  const floor = new THREE.Mesh(
    new THREE.PlaneGeometry(16, 16),
    new THREE.MeshStandardMaterial({ color: 0x4d463c, roughness: 0.9 })
  );
  floor.rotation.x = -Math.PI / 2;
  scene.add(floor);
  scene.add(new THREE.GridHelper(16, 16, 0x7a7060, 0x3b352e));

  const loader = new GLTFLoader();
  const loadGltf = (url) => new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject));

  const [heroGltf, archGltf, chestGltf] = await Promise.all([
    loadGltf("/assets/hero.glb"),
    loadGltf("/assets/stone_wall_arch.glb"),
    loadGltf("/assets/iron_chest_smoke.glb"),
  ]);

  const playerGroup = new THREE.Group();
  playerGroup.name = "Player";
  const heroMesh = heroGltf.scene;
  heroMesh.scale.setScalar(layout.asset_scale.hero || 1.0);
  playerGroup.add(heroMesh);
  scene.add(playerGroup);

  for (const a of layout.arches) {
    const g = archGltf.scene.clone(true);
    g.name = a.id;
    g.position.set(a.position_m[0], a.position_m[1], a.position_m[2]);
    g.rotation.y = a.yaw_rad;
    g.scale.setScalar(layout.asset_scale.arch || 2.0);
    scene.add(g);
  }

  for (const c of layout.chests) {
    const g = chestGltf.scene.clone(true);
    g.name = c.id;
    g.position.set(c.position_m[0], c.position_m[1], c.position_m[2]);
    g.rotation.y = c.yaw_rad;
    g.scale.setScalar(layout.asset_scale.chest || 0.8);
    scene.add(g);
  }

  const portalMesh = new THREE.Mesh(
    new THREE.TorusGeometry(0.95, 0.14, 12, 32),
    new THREE.MeshStandardMaterial({ color: 0x4da3ff, emissive: 0x1a5fcc, emissiveIntensity: 0.9 })
  );
  portalMesh.name = "Portal";
  portalMesh.position.set(layout.portal.position_m[0], 1.1, layout.portal.position_m[2]);
  scene.add(portalMesh);

  function updateCamera() {
    const p = sim.player.pos;
    camera.position.set(p[0], p[1] + 7.5, p[2] + 7.0);
    camera.lookAt(p[0], p[1] + 0.6, p[2]);
  }

  const bridge = window.Three3DAgentBridgeModule.installThree3DBridge(sim, renderer, scene, camera);
  const origStep = bridge.step.bind(bridge);
  bridge.step = (actionChunk = {}, ticks = null) => {
    const r = origStep(actionChunk, ticks);
    updateCamera();
    renderer.render(scene, camera);
    hud.textContent = `Chests left: ${r.obs.structured.chests_remaining} | Pos: (${r.obs.structured.player_pos.map((v) => v.toFixed(2)).join(", ")}) | Won: ${r.obs.structured.won}`;
    return r;
  };
  const origReset = bridge.reset.bind(bridge);
  bridge.reset = (seed = 0, cfg = {}) => {
    const r = origReset(seed, cfg);
    updateCamera();
    renderer.render(scene, camera);
    hud.textContent = `Ready | Chests left: ${r.obs.structured.chests_remaining}`;
    return r;
  };

  sim.syncToThreeScene(scene);
  updateCamera();
  renderer.render(scene, camera);
  hud.textContent = `Ready | Real GLBs loaded | Hero anims: ${heroGltf.animations.length}`;
  window.__GAME_READY__ = true;
}

main().catch((err) => {
  hud.textContent = `ERROR: ${err.message}`;
  console.error(err);
});
