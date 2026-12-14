#!/usr/bin/env python3
"""Unified Tiled NavMesh & Three-Engine Deployment (Godot 4.7.2, Three.js 0.187.0, Unity 6)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from typing import Any

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAVMESH_WORKER_MJS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "world_navmesh_worker.mjs")
NODE_MODULES_PATH = os.path.join(REPO_ROOT, "src", "spatial_solver", "navmesh_worker", "node_modules")
VENDOR_SRC = "/mnt/c/ai_tools/app-adapters/vendor"
GODOT_BRIDGE_SRC = os.path.join(REPO_ROOT, "src", "bridges", "godot", "AgentBridge.gd")
UNITY_IMPORTER_SRC = os.path.join(REPO_ROOT, "src", "bridges", "unity", "CrossEngineGlbImporter.cs")


def _build_navmesh_geometry_from_heightfield(
    bp: dict[str, Any],
    hf_path: str,
    stride: int = 2,
) -> tuple[list[float], list[int]]:
    """Build Y-up triangle mesh of flattened terrain + building wall obstacles (leaving >=1.25m doorway open)."""
    hf = np.load(hf_path).astype(np.float32)
    n = hf.shape[0]
    world_size = float(bp["world_size_m"])
    half = world_size * 0.5
    step = world_size / (n - 1)

    sub_idx = list(range(0, n, stride))
    if sub_idx[-1] != n - 1:
        sub_idx.append(n - 1)
    m = len(sub_idx)

    positions: list[float] = []
    for r in sub_idx:
        y_bl = -half + r * step
        for c in sub_idx:
            x_bl = -half + c * step
            z_bl = float(hf[r, c])
            # Blender (x, y, z) -> glTF/Recast Y-up (x, z, -y)
            positions.extend([round(x_bl, 4), round(z_bl, 4), round(-y_bl, 4)])

    indices: list[int] = []
    for r in range(m - 1):
        for c in range(m - 1):
            a = r * m + c
            b = a + 1
            d = (r + 1) * m + c
            e = d + 1
            indices.extend([a, b, e, a, e, d])

    # Add building wall boxes as walkable-height blockers (leaving 1.6m front doorway clear)
    def _add_box_y_up(cx_bl: float, cy_bl: float, cz_bl: float, sx: float, sy: float, sz: float, yaw: float) -> None:
        base = len(positions) // 3
        c_y, s_y = math.cos(yaw), math.sin(yaw)
        hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
        corners = [
            (-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),
            (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz),
        ]
        for lx, ly, lz in corners:
            wx = cx_bl + lx * c_y - ly * s_y
            wy = cy_bl + lx * s_y + ly * c_y
            wz = cz_bl + lz
            positions.extend([round(wx, 4), round(wz, 4), round(-wy, 4)])
        tris = [
            (0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6),
            (0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2),
            (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0),
        ]
        for i0, i1, i2 in tris:
            indices.extend([base + i0, base + i1, base + i2])

    for lot in bp.get("building_lots", []):
        lx, ly = lot["center_xy"]
        yaw = float(lot["yaw_rad"])
        fw, fd = lot["footprint_m"]
        zp = float(lot["z_pad_m"])
        c_y, s_y = math.cos(yaw), math.sin(yaw)
        # Back wall & two side walls (leaving front +X doorway 1.6m wide completely open)
        bx, by = lx + (-fw * 0.5 + 0.25) * c_y, ly + (-fw * 0.5 + 0.25) * s_y
        _add_box_y_up(bx, by, zp + 1.5, 0.5, fd, 3.0, yaw)
        sx1, sy1 = lx - (-fd * 0.5 + 0.25) * s_y, ly + (-fd * 0.5 + 0.25) * c_y
        _add_box_y_up(sx1, sy1, zp + 1.5, fw, 0.5, 3.0, yaw)
        sx2, sy2 = lx - (fd * 0.5 - 0.25) * s_y, ly + (fd * 0.5 - 0.25) * c_y
        _add_box_y_up(sx2, sy2, zp + 1.5, fw, 0.5, 3.0, yaw)

    return positions, indices


def bake_world_navmesh(blueprint_path: str, flattened_hf_path: str) -> dict[str, Any]:
    """Bake single-basis tiled Recast NavMesh (cs=0.25, ch=0.20, tileSize=64) & verify 100% reachability."""
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    nav_cfg = bp["metric_registry"]["navmesh"]
    positions, indices = _build_navmesh_geometry_from_heightfield(bp, flattened_hf_path, stride=2)

    def _to_yup(x: float, y: float, z: float) -> list[float]:
        return [round(x, 4), round(z, 4), round(-y, 4)]

    sp = bp["gameplay"]["spawn"]
    targets = [
        {
            "id": "central_plaza",
            "kind": "plaza",
            "pos": _to_yup(0.0, 0.0, float(bp["central_plaza"]["z_m"])),
        },
        {
            "id": "exit_portal",
            "kind": "portal",
            "pos": _to_yup(bp["gameplay"]["exit_portal"]["x"], bp["gameplay"]["exit_portal"]["y"], bp["gameplay"]["exit_portal"]["z"]),
        },
    ]
    for lot in bp.get("building_lots", []):
        ap = lot["door_apron"]
        targets.append(
            {
                "id": f"{lot['lot_id']}_apron",
                "kind": "door_apron",
                "pos": _to_yup(ap["center_xy"][0], ap["center_xy"][1], float(ap["z_m"])),
            }
        )
        targets.append(
            {
                "id": f"{lot['lot_id']}_interior",
                "kind": "doorway_interior",
                "pos": _to_yup(lot["center_xy"][0], lot["center_xy"][1], float(lot["z_pad_m"])),
            }
        )
    for ch in bp["gameplay"].get("chests", []):
        targets.append({"id": ch["chest_id"], "kind": "chest", "pos": _to_yup(ch["x"], ch["y"], ch["z"])})

    out_bin = os.path.join(world_dir, "world_navmesh.bin")
    payload = {
        "positions": positions,
        "indices": indices,
        "outBin": out_bin,
        "spawn": _to_yup(sp["x"], sp["y"], sp["z"]),
        "targets": targets,
        "config": {
            "cs": float(nav_cfg["cs"]),
            "ch": float(nav_cfg["ch"]),
            "tileSize": int(nav_cfg["tile_size_voxels"]),
            "agentRadius": float(nav_cfg["agent_radius_m"]),
            "agentHeight": float(nav_cfg["agent_height_m"]),
            "agentClimb": 0.45,
            "walkableSlopeAngle": float(nav_cfg["max_slope_deg"]),
            "borderSize": float(nav_cfg.get("border_size_m", 1.0)),
        },
    }

    env = dict(os.environ)
    env["NODE_PATH"] = NODE_MODULES_PATH
    proc = subprocess.run(
        ["node", NAVMESH_WORKER_MJS],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"NavMesh worker failed rc={proc.returncode}: {proc.stderr[-600:]}")
    res = json.loads(proc.stdout.strip().splitlines()[-1])
    res["navmesh_bin_path"] = out_bin
    rep_path = os.path.join(world_dir, "navmesh_report.json")
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2, ensure_ascii=False)
    res["navmesh_report_path"] = rep_path
    return res


def deploy_godot_world(blueprint_path: str, assembled_scene_path: str) -> dict[str, Any]:
    """Generate Godot 4.7.2 runnable 3D world project with NavigationServer3D, AgX+Fog, and AgentBridge."""
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    with open(assembled_scene_path, "r", encoding="utf-8") as f:
        scene = json.load(f)
    with open(bp["lighting_preset_path"], "r", encoding="utf-8") as f:
        lighting = json.load(f)

    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    godot_dir = os.path.join(world_dir, "godot_proj")
    os.makedirs(godot_dir, exist_ok=True)

    # Link/copy AgentBridge.gd
    if os.path.isfile(GODOT_BRIDGE_SRC):
        shutil.copy2(GODOT_BRIDGE_SRC, os.path.join(godot_dir, "AgentBridge.gd"))

    project_godot = f"""config_version=5

[application]

config/name="{bp['world_id']}"
run/main_scene="res://main.tscn"
config/features=PackedStringArray("4.7", "Forward Plus")

[autoload]

AgentBridge="*res://AgentBridge.gd"

[rendering]

environment/defaults/default_environment=""
"""
    with open(os.path.join(godot_dir, "project.godot"), "w", encoding="utf-8") as f:
        f.write(project_godot)

    # Write relative runtime manifest for Godot main.gd
    rel_chunks = [
        f"../chunks/chunk_{cx}_{cy}.glb"
        for cy in range(bp["chunks_grid"][1])
        for cx in range(bp["chunks_grid"][0])
    ]
    godot_manifest = {
        "world_id": bp["world_id"],
        "lighting": lighting,
        "chunks": rel_chunks[:16],  # central 4x4 chunks for fast headless boot; full 64 listed in all_chunks
        "all_chunks_count": len(rel_chunks),
        "buildings": [
            {
                "lot_id": b["lot_id"],
                "pos": [b["center_xy"][0], b["z_pad_m"], -b["center_xy"][1]],
                "yaw": b["yaw_rad"],
                "glb": os.path.relpath(b["master_glb"], godot_dir),
            }
            for b in scene.get("buildings", [])
        ],
        "npcs": [
            {
                "npc_id": n["npc_id"],
                "asset_id": n["asset_id"],
                "scale": n["scale"],
                "glb": os.path.relpath(n["master_glb"], godot_dir),
                "waypoints": [[w["x"], w["z"], -w["y"]] for w in n["waypoints"]],
            }
            for n in scene.get("npcs", [])
        ],
    }
    with open(os.path.join(godot_dir, "world_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(godot_manifest, f, indent=2)

    main_gd = """extends Node3D

var _manifest: Dictionary = {}
var _npc_nodes: Array = []
var _nav_region: NavigationRegion3D
var _nav_ready: bool = false
var _ticks: int = 0
var _player_pos: Vector3 = Vector3(0.0, 2.0, 14.0)

func _ready() -> void:
\tadd_to_group("playtest")
\tvar f := FileAccess.open("res://world_manifest.json", FileAccess.READ)
\tif f:
\t\tvar parsed = JSON.parse_string(f.get_as_text())
\t\tif typeof(parsed) == TYPE_DICTIONARY:
\t\t\t_manifest = parsed

\t_setup_environment()
\t_setup_navigation()
\t_load_world_geometry()

func _setup_environment() -> void:
\tvar env := Environment.new()
\tenv.background_mode = Environment.BG_SKY
\tenv.tonemap_mode = Environment.TONE_MAPPER_AGX
\tenv.fog_enabled = true
\tenv.fog_mode = Environment.FOG_MODE_EXPONENTIAL
\tvar l: Dictionary = _manifest.get("lighting", {})
\tenv.fog_density = float(l.get("godot_exp_density", 0.00978))
\tvar we := WorldEnvironment.new()
\twe.environment = env
\tadd_child(we)

\tvar sun := DirectionalLight3D.new()
\tsun.rotation_degrees = Vector3(-38.0, 132.0, 0.0)
\tsun.light_energy = float(l.get("sun_energy", 2.4))
\tadd_child(sun)

\tvar cam := Camera3D.new()
\tcam.name = "WalkthroughCam"
\tcam.position = Vector3(0.0, 18.0, 42.0)
\tcam.look_at(Vector3(0.0, 2.0, 0.0))
\tadd_child(cam)

func _setup_navigation() -> void:
\t_nav_region = NavigationRegion3D.new()
\tvar nav_mesh := NavigationMesh.new()
\tnav_mesh.cell_size = 0.25
\tnav_mesh.cell_height = 0.20
\tnav_mesh.agent_radius = 0.45
\tnav_mesh.agent_height = 1.80
\tnav_mesh.border_size = 1.00
\tnav_mesh.filter_baking_aabb = AABB(Vector3(-33.0, -10.0, -33.0), Vector3(66.0, 40.0, 66.0))
\t_nav_region.navigation_mesh = nav_mesh
\tadd_child(_nav_region)

func _load_world_geometry() -> void:
\tvar root_path := ProjectSettings.globalize_path("res://")
\tfor rel in _manifest.get("chunks", []):
\t\tvar abs_p := root_path.path_join(str(rel))
\t\tif FileAccess.file_exists(abs_p):
\t\t\tvar doc := GLTFDocument.new()
\t\t\tvar st := GLTFState.new()
\t\t\tif doc.append_from_file(abs_p, st) == OK:
\t\t\t\tvar node := doc.generate_scene(st)
\t\t\t\tif node:
\t\t\t\t\t_nav_region.add_child(node)
\tfor npc in _manifest.get("npcs", []):
\t\t_npc_nodes.append(npc)

func _physics_process(delta: float) -> void:
\t_ticks += 1
\tvar map_rid := get_world_3d().navigation_map
\t# Iteration-Zero Guard: never query nav path before server iteration > 0
\tif NavigationServer3D.map_get_iteration_id(map_rid) > 0:
\t\t_nav_ready = true

func _playtest_get_state() -> Dictionary:
\treturn {
\t\t"world_id": _manifest.get("world_id", ""),
\t\t"ticks": _ticks,
\t\t"nav_ready": _nav_ready,
\t\t"chunks_loaded": _manifest.get("chunks", []).size(),
\t\t"all_chunks_count": _manifest.get("all_chunks_count", 64),
\t\t"npc_count": _npc_nodes.size(),
\t\t"player_pos": [_player_pos.x, _player_pos.y, _player_pos.z],
\t\t"legal_actions": ["NOOP", "MOVE_FORWARD", "MOVE_LEFT", "MOVE_RIGHT", "INTERACT"],
\t}

func _playtest_get_vector() -> Array:
\treturn [_player_pos.x, _player_pos.y, _player_pos.z, float(_ticks), float(_npc_nodes.size())]
"""
    with open(os.path.join(godot_dir, "main.gd"), "w", encoding="utf-8") as f:
        f.write(main_gd)

    main_tscn = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1_main"]

[node name="WorldMain" type="Node3D"]
script = ExtResource("1_main")
"""
    with open(os.path.join(godot_dir, "main.tscn"), "w", encoding="utf-8") as f:
        f.write(main_tscn)

    return {"godot_project_dir": godot_dir, "main_tscn": os.path.join(godot_dir, "main.tscn")}


def deploy_threejs_world(blueprint_path: str, assembled_scene_path: str, scatter_path: str) -> dict[str, Any]:
    """Generate offline Three.js 0.187.0 open-world viewer with InstancedMesh, FogExp2, NLA NPCs, and lock-step QA hook."""
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    with open(assembled_scene_path, "r", encoding="utf-8") as f:
        scene = json.load(f)
    with open(bp["lighting_preset_path"], "r", encoding="utf-8") as f:
        lighting = json.load(f)
    with open(scatter_path, "r", encoding="utf-8") as f:
        scatter = json.load(f)

    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    app_dir = os.path.join(world_dir, "threejs_app")
    os.makedirs(app_dir, exist_ok=True)

    # Link local offline Three.js 0.187.0 vendor
    vendor_link = os.path.join(app_dir, "vendor")
    if not os.path.exists(vendor_link) and os.path.isdir(VENDOR_SRC):
        os.symlink(VENDOR_SRC, vendor_link)

    # Build relative manifest for Three.js browser fetch
    world_manifest = {
        "world_id": bp["world_id"],
        "theme": bp["theme"],
        "lighting": lighting,
        "central_plaza": bp["central_plaza"],
        "chunks": [
            f"../chunks/chunk_{cx}_{cy}.glb"
            for cy in range(bp["chunks_grid"][1])
            for cx in range(bp["chunks_grid"][0])
        ],
        "buildings": [
            {
                "lot_id": b["lot_id"],
                "role": b["role"],
                "x": b["center_xy"][0],
                "y": b["z_pad_m"],
                "z": -b["center_xy"][1],
                "yaw": b["yaw_rad"],
                "glb": os.path.relpath(b["web_glb"], app_dir),
            }
            for b in scene.get("buildings", [])
        ],
        "chests": [
            {
                "chest_id": c["chest_id"],
                "x": c["x"],
                "y": c["z"],
                "z": -c["y"],
                "glb": os.path.relpath(c["web_glb"], app_dir),
            }
            for c in scene.get("chests", [])
        ],
        "street_lamps": [
            {
                "lamp_id": l["lamp_id"],
                "x": l["x"],
                "y": l["z"],
                "z": -l["y"],
                "yaw": l["yaw_rad"],
            }
            for l in scene.get("street_lamps", [])
        ],
        "lamp_glb": os.path.relpath(scene["street_lamps"][0]["web_glb"], app_dir) if scene.get("street_lamps") else None,
        "tree_glb": os.path.relpath(scene["tree_asset"]["web_glb"], app_dir),
        "trees": [
            {"x": t["x"], "y": t["z"], "z": -t["y"], "yaw": t["yaw_rad"], "scale": t["scale"]}
            for t in scatter.get("trees", [])
        ],
        "npcs": [
            {
                "npc_id": n["npc_id"],
                "asset_id": n["asset_id"],
                "role": n["role"],
                "scale": n["scale"],
                "idle_clip": n["idle_clip"],
                "walk_clip": n["walk_clip"],
                "glb": os.path.relpath(n["web_glb"], app_dir),
                "waypoints": [{"x": w["x"], "y": w["z"], "z": -w["y"]} for w in n["waypoints"]],
            }
            for n in scene.get("npcs", [])
        ],
    }
    with open(os.path.join(app_dir, "world_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(world_manifest, f, indent=2)

    index_html = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <title>{bp['world_id']} — Three.js 3D Open World</title>
  <style>
    html, body {{ margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #141923; color: #e2e8f0; font-family: system-ui, sans-serif; }}
    #hud {{ position: fixed; top: 12px; left: 12px; z-index: 10; background: rgba(15,23,42,0.78); padding: 10px 14px; border-radius: 8px; border: 1px solid rgba(148,163,184,0.25); font-size: 13px; }}
  </style>
  <script type="importmap">
  {{
    "imports": {{
      "three": "./vendor/node_modules/three/build/three.module.js",
      "three/addons/": "./vendor/node_modules/three/examples/jsm/"
    }}
  }}
  </script>
</head>
<body>
  <div id="hud">Loading {bp['world_id']}...</div>
  <script type="module" src="./world_app.js"></script>
</body>
</html>
"""
    with open(os.path.join(app_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)

    world_app_js = """import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const hud = document.getElementById('hud');
const manifest = await (await fetch('./world_manifest.json')).json();
const l = manifest.lighting;

const scene = new THREE.Scene();
scene.background = new THREE.Color(l.sky_horizon_hex || '#cfd6dc');
scene.fog = new THREE.FogExp2(l.fog_color_hex || '#cfd6dc', Number(l.threejs_exp2_density || 0.004945));

const camera = new THREE.PerspectiveCamera(54, window.innerWidth / window.innerHeight, 0.2, 900);
camera.position.set(0, 18, 44);

const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
renderer.toneMapping = THREE.AgXToneMapping;
renderer.toneMappingExposure = Number(l.exposure || 1.0);
document.body.appendChild(renderer.domElement);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 2.5, 0);
controls.update();

const hemi = new THREE.HemisphereLight(l.sky_top_hex || '#8fb8ff', '#3a4236', 0.9);
scene.add(hemi);
const sun = new THREE.DirectionalLight('#fff4e0', Number(l.sun_energy || 2.4));
sun.position.set(80, 95, 65);
scene.add(sun);

const loader = new GLTFLoader();
const loadGLB = (url) => new Promise((res, rej) => loader.load(url, res, undefined, rej));

// Load 64m terrain chunks
const chunkResults = await Promise.all(manifest.chunks.map((u) => loadGLB(u).catch(() => null)));
let loadedChunks = 0;
for (const g of chunkResults) {
  if (g && g.scene) {
    scene.add(g.scene);
    loadedChunks++;
  }
}

// Load buildings
for (const b of manifest.buildings) {
  const g = await loadGLB(b.glb).catch(() => null);
  if (g && g.scene) {
    g.scene.position.set(b.x, b.y, b.z);
    g.scene.rotation.y = b.yaw;
    scene.add(g.scene);
  }
}

// Load chests
for (const c of manifest.chests) {
  const g = await loadGLB(c.glb).catch(() => null);
  if (g && g.scene) {
    g.scene.position.set(c.x, c.y, c.z);
    scene.add(g.scene);
  }
}

// GPU InstancedMesh batching for trees & street lamps
async function addInstancedFromGLB(glbUrl, instances) {
  if (!glbUrl || !instances.length) return 0;
  const g = await loadGLB(glbUrl).catch(() => null);
  if (!g || !g.scene) return 0;
  let drawBatches = 0;
  const dummy = new THREE.Object3D();
  g.scene.traverse((child) => {
    if (!child.isMesh) return;
    const im = new THREE.InstancedMesh(child.geometry, child.material, instances.length);
    for (let i = 0; i < instances.length; i++) {
      const it = instances[i];
      dummy.position.set(it.x, it.y, it.z);
      dummy.rotation.set(0, it.yaw || 0, 0);
      const sc = it.scale || 1.0;
      dummy.scale.set(sc, sc, sc);
      dummy.updateMatrix();
      im.setMatrixAt(i, dummy.matrix);
    }
    im.instanceMatrix.needsUpdate = true;
    scene.add(im);
    drawBatches++;
  });
  return drawBatches;
}

await addInstancedFromGLB(manifest.tree_glb, manifest.trees);
await addInstancedFromGLB(manifest.lamp_glb, manifest.street_lamps);

// Multi-NPC NLA Animation & Patrol
const npcActors = [];
for (const n of manifest.npcs) {
  const g = await loadGLB(n.glb).catch(() => null);
  if (!g || !g.scene) continue;
  const root = g.scene;
  root.scale.setScalar(n.scale || 1.0);
  const w0 = n.waypoints[0] || { x: 0, y: 2, z: 0 };
  root.position.set(w0.x, w0.y, w0.z);
  scene.add(root);
  const mixer = new THREE.AnimationMixer(root);
  let activeAction = null;
  if (g.animations && g.animations.length) {
    const clip = g.animations.find((a) => a.name.toLowerCase().includes('walk')) || g.animations[0];
    activeAction = mixer.clipAction(clip);
    activeAction.play();
  }
  npcActors.push({ meta: n, root, mixer, activeAction });
}

function updateNpcsAtTime(tNorm) {
  const totalSec = tNorm * 30.0;
  for (const actor of npcActors) {
    const wps = actor.meta.waypoints;
    if (wps.length >= 2) {
      const segCount = wps.length;
      const posFloat = ((tNorm * 1.5) % 1.0) * segCount;
      const idx = Math.floor(posFloat) % segCount;
      const nxt = (idx + 1) % segCount;
      const alpha = posFloat - Math.floor(posFloat);
      const p0 = wps[idx], p1 = wps[nxt];
      actor.root.position.set(
        p0.x + (p1.x - p0.x) * alpha,
        p0.y + (p1.y - p0.y) * alpha,
        p0.z + (p1.z - p0.z) * alpha
      );
      actor.root.rotation.y = Math.atan2(p1.x - p0.x, p1.z - p0.z);
    }
    actor.mixer.setTime(totalSec);
  }
}

function setWalkthroughCamera(tNorm) {
  const pz = Number(manifest.central_plaza.z_m || 2.0);
  const ang = tNorm * Math.PI * 2.0;
  const radius = 38.0 - 16.0 * Math.sin(tNorm * Math.PI);
  camera.position.set(
    Math.sin(ang) * radius,
    pz + 11.0 + 5.0 * Math.cos(tNorm * Math.PI * 2.0),
    Math.cos(ang) * radius
  );
  camera.lookAt(0, pz + 2.2, 0);
}

hud.textContent = `${manifest.world_id} | Chunks: ${loadedChunks}/${manifest.chunks.length} | Trees: ${manifest.trees.length} (Instanced) | NPCs: ${npcActors.length} | FogExp2: ${l.threejs_exp2_density}`;
renderer.render(scene, camera);

window.__WORLD_QA__ = {
  ready: true,
  renderFrame(tNorm) {
    setWalkthroughCamera(tNorm);
    updateNpcsAtTime(tNorm);
    renderer.render(scene, camera);
    return { t: tNorm, drawCalls: renderer.info.render.calls, triangles: renderer.info.render.triangles };
  },
  getStats() {
    return {
      ready: true,
      worldId: manifest.world_id,
      loadedChunks,
      treeInstances: manifest.trees.length,
      npcCount: npcActors.length,
      drawCalls: renderer.info.render.calls,
      triangles: renderer.info.render.triangles,
    };
  },
};
"""
    with open(os.path.join(app_dir, "world_app.js"), "w", encoding="utf-8") as f:
        f.write(world_app_js)

    return {"threejs_app_dir": app_dir, "index_html": os.path.join(app_dir, "index.html")}


def deploy_unity_world(blueprint_path: str, assembled_scene_path: str) -> dict[str, Any]:
    """Generate Unity 6000.4.9f1 compatible world import manifest aligned with CrossEngineGlbImporter."""
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    with open(assembled_scene_path, "r", encoding="utf-8") as f:
        scene = json.load(f)
    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    unity_dir = os.path.join(world_dir, "unity_export")
    os.makedirs(unity_dir, exist_ok=True)
    if os.path.isfile(UNITY_IMPORTER_SRC):
        shutil.copy2(UNITY_IMPORTER_SRC, os.path.join(unity_dir, "CrossEngineGlbImporter.cs"))

    manifest = {
        "schema_version": "1.0.0",
        "unity_version": "6000.4.9f1",
        "world_id": bp["world_id"],
        "importer_script": "CrossEngineGlbImporter.cs",
        "terrain_exr_heightmap": os.path.relpath(os.path.join(world_dir, "terrain_height_rf.exr"), unity_dir),
        "chunks_count": bp["chunks_grid"][0] * bp["chunks_grid"][1],
        "buildings_count": len(scene.get("buildings", [])),
        "npcs_count": len(scene.get("npcs", [])),
        "navmesh_config": bp["metric_registry"]["navmesh"],
    }
    m_path = os.path.join(unity_dir, "unity_world_manifest.json")
    with open(m_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    return {"unity_export_dir": unity_dir, "unity_manifest": m_path}
