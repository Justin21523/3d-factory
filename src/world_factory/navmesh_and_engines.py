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


def tool_display_label(asset_id: str) -> str:
    """forge_obsidian_war_axe_v26b → Obsidian War Axe（去掉主題前綴與版本後綴）。"""
    import re as _re
    base = _re.sub(r"(_v\d+[a-z]*|_t\d+[a-z]*_r\d+)$", "", str(asset_id or ""))
    parts = [p for p in base.split("_") if p]
    if len(parts) >= 3:
        parts = parts[1:]
    return " ".join(p.capitalize() for p in parts) or "Tool"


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
                "target_height_m": b.get("target_height_m"),
                "tint_hex": b.get("tint_hex", "#ffffff"),
                "enterable": bool(b.get("enterable", False)),
                "interior_radius_m": float(b.get("interior_radius_m", 6.5)),
                "interior_props": [
                    {
                        "asset_key": ip["asset_key"],
                        "x": ip["x"],
                        "y": ip["z"],
                        "z": -ip["y"],
                        "yaw": ip["yaw_rad"],
                        "scale": ip["scale"],
                        "target_height_m": ip.get("target_height_m"),
                        "glb": os.path.relpath(ip["web_glb"], app_dir),
                    }
                    for ip in b.get("interior_props", [])
                ],
            }
            for b in scene.get("buildings", [])
        ],
        "chests": [
            {
                "chest_id": c["chest_id"],
                "x": c["x"],
                "y": c["z"],
                "z": -c["y"],
                "yaw": c.get("yaw_rad", 0.0),
                "target_height_m": c.get("target_height_m", 0.80),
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
                "target_height_m": l.get("target_height_m", 4.2),
            }
            for l in scene.get("street_lamps", [])
        ],
        "lamp_glb": os.path.relpath(scene["street_lamps"][0]["web_glb"], app_dir) if scene.get("street_lamps") else None,
        "tree_glb": os.path.relpath(scene["tree_asset"]["web_glb"], app_dir),
        "trees": [
            {
                "x": t["x"],
                "y": t["z"],
                "z": -t["y"],
                "yaw": t["yaw_rad"],
                "scale": t["scale"],
                "target_height_m": t.get("target_height_m", 10.5),
                "species": t.get("species", "pine"),
            }
            for t in (scene.get("rpg_trees") if (scene.get("rpg_mode") and scene.get("rpg_trees")) else scatter.get("trees", []))
        ],
        "npcs": [
            {
                "npc_id": n["npc_id"],
                "name": n.get("name", n["npc_id"]),
                "asset_id": n["asset_id"],
                "role": n["role"],
                "scale": n["scale"],
                "target_height_m": n.get("target_height_m", 1.65),
                "idle_clip": n["idle_clip"],
                "walk_clip": n["walk_clip"],
                "dialogue": n.get("dialogue", ""),
                "glb": os.path.relpath(n["web_glb"], app_dir),
                "waypoints": [{"x": w["x"], "y": w["z"], "z": -w["y"]} for w in n["waypoints"]],
            }
            for n in scene.get("npcs", [])
        ],
    }
    if scene.get("rpg_mode"):
        avatar_heights = {"chibifox_v23": 1.45, "catknight_cartoon": 1.60, "hero_m12d_upgraded": 1.75}
        tool_heights = {"sword": 0.85, "lantern": 0.45, "wand": 0.75}
        world_manifest.update({
            "rpg_mode": True,
            "theme_name": scene.get("theme_name") or bp["world_id"],
            "layout_archetype": scene.get("layout_archetype") or "winding_hollow_village",
            "terrain_profile": scene.get("terrain_profile") or {},
            "water_plane": scene.get("water_plane") or {},
            "quest_waypoints": scene.get("quest_waypoints") or [],
            "water_basins": scene.get("water_basins") or [],
            "theme_dialogues": scene.get("theme_dialogues") or {},
            "theme_visuals": scene.get("theme_visuals") or {},
            "plaza_props": [
                {"prop_id": p["prop_id"], "asset_key": p["asset_key"], "x": p["x"], "y": p["z"], "z": -p["y"], "yaw": p["yaw_rad"], "scale": p["scale"], "target_height_m": p.get("target_height_m"), "glb": os.path.relpath(p["web_glb"], app_dir)}
                for p in scene.get("plaza_props", [])
            ],
            "ruins_arches": [
                {"arch_id": a["arch_id"], "x": a["x"], "y": a["z"], "z": -a["y"], "yaw": a["yaw_rad"], "scale": a["scale"], "target_height_m": a.get("target_height_m", 5.2), "glb": os.path.relpath(a["web_glb"], app_dir)}
                for a in scene.get("ruins_arches", [])
            ],
            "ruins_portal": {"x": scene["ruins_portal"]["x"], "y": scene["ruins_portal"]["z"], "z": -scene["ruins_portal"]["y"]},
            "barrels": [
                {
                    "barrel_id": b["barrel_id"],
                    "x": b["x"],
                    "y": b["z"],
                    "z": -b["y"],
                    "yaw": b["yaw_rad"],
                    "scale": b["scale"],
                    "target_height_m": b.get("target_height_m", 0.95),
                    "has_key": bool(b.get("has_key")),
                    "glb": os.path.relpath(b["web_glb"], app_dir),
                    "fractured_glb": os.path.relpath(b["fractured_web_glb"], app_dir),
                }
                for b in scene.get("barrels", [])
            ],
            "fences": [
                {"fence_id": f["fence_id"], "x": f["x"], "y": f["z"], "z": -f["y"], "yaw": f["yaw_rad"], "scale": f["scale"], "target_height_m": f.get("target_height_m", 1.35), "glb": os.path.relpath(f["web_glb"], app_dir)}
                for f in scene.get("fences", [])
            ],
            "boulders": [
                {"boulder_id": b["boulder_id"], "x": b["x"], "y": b["z"], "z": -b["y"], "yaw": b["yaw_rad"], "scale": b["scale"], "target_height_m": b.get("target_height_m", 2.2), "glb": os.path.relpath(b["web_glb"], app_dir)}
                for b in scene.get("boulders", [])
            ],
            "oak_tree_glb": os.path.relpath(scene["oak_tree_asset"]["web_glb"], app_dir) if scene.get("oak_tree_asset") else None,
            "player_avatars": {
                k: {"asset_id": v["asset_id"], "glb": os.path.relpath(v["web_glb"], app_dir), "target_height_m": avatar_heights.get(k, 1.60), "animations": v.get("animations", ["idle", "walk"])}
                for k, v in (scene.get("player_avatars") or {}).items()
            },
            "tools": {
                k: {"asset_id": v["asset_id"], "label": tool_display_label(v["asset_id"]), "glb": os.path.relpath(v["web_glb"], app_dir), "target_height_m": tool_heights.get(k, 0.70)}
                for k, v in (scene.get("tools") or {}).items()
            },
        })
    with open(os.path.join(app_dir, "world_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(world_manifest, f, indent=2)

    is_rpg = bool(scene.get("rpg_mode"))
    app_script = "./cozy_rpg_app.js" if is_rpg else "./world_app.js"
    rpg_ui = """
  <div id="quest-box"><b>Main Quest:</b> <span id="quest-text">Loading quest...</span></div>
  <div id="tool-bar">[1] <span id="tool-label-sword">Tool 1</span> &nbsp;|&nbsp; [2] <span id="tool-label-lantern">Tool 2</span> &nbsp;|&nbsp; [3] <span id="tool-label-wand">Tool 3</span> &nbsp;|&nbsp; [F] Swing &nbsp;|&nbsp; [E] Interact &nbsp;|&nbsp; [C] Switch Avatar</div>
  <div id="dialogue-box" style="display:none;"><b id="dlg-speaker"></b><p id="dlg-text"></p></div>
""" if is_rpg else ""
    index_html = f"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <link rel="icon" href="data:," />
  <title>{bp['world_id']} — Three.js 3D Open World</title>
  <style>
    html, body {{ margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #141923; color: #e2e8f0; font-family: system-ui, sans-serif; }}
    #hud {{ position: fixed; top: 12px; left: 12px; z-index: 10; background: rgba(15,23,42,0.78); padding: 10px 14px; border-radius: 8px; border: 1px solid rgba(148,163,184,0.25); font-size: 13px; }}
    #quest-box {{ position: fixed; top: 12px; right: 12px; z-index: 10; background: rgba(15,23,42,0.84); padding: 10px 14px; border-radius: 8px; border: 1px solid rgba(251,191,36,0.45); font-size: 13px; max-width: 360px; }}
    #tool-bar {{ position: fixed; bottom: 14px; left: 50%; transform: translateX(-50%); z-index: 10; background: rgba(15,23,42,0.84); padding: 8px 16px; border-radius: 999px; border: 1px solid rgba(148,163,184,0.3); font-size: 12px; }}
    #dialogue-box {{ position: fixed; bottom: 64px; left: 50%; transform: translateX(-50%); z-index: 12; width: min(560px, 88vw); background: rgba(15,23,42,0.92); padding: 14px 18px; border-radius: 12px; border: 2px solid #f59e0b; font-size: 14px; box-shadow: 0 12px 32px rgba(0,0,0,0.45); }}
    #dialogue-box p {{ margin: 6px 0 0 0; line-height: 1.45; color: #f8fafc; }}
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
  {rpg_ui}
  <script type="module" src="{app_script}"></script>
</body>
</html>
"""
    with open(os.path.join(app_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)

    world_app_js = """import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';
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

    if is_rpg:
        _write_cozy_rpg_threejs_app(app_dir)

    return {"threejs_app_dir": app_dir, "index_html": os.path.join(app_dir, "index.html")}


def _write_cozy_rpg_threejs_app(app_dir: str) -> None:
    """Write the interactive 4-zone Embervale Town Three.js 0.187.0 offline application."""
    js = r"""import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';

const hud = document.getElementById('hud');
const questTextEl = document.getElementById('quest-text');
const dlgBox = document.getElementById('dialogue-box');
const dlgSpeaker = document.getElementById('dlg-speaker');
const dlgText = document.getElementById('dlg-text');

const manifest = await (await fetch('./world_manifest.json')).json();
const l = manifest.lighting || {};
const tv = manifest.theme_visuals || {};
const pz = Number((manifest.central_plaza || {}).z_m || 2.0);

// Deterministic 3D Terrain Height Function: flat/gentle town (r<=34m), rolling hills & mountains (r>36m)
function smoothstep(e0, e1, x) {
  const t = Math.max(0, Math.min(1, (x - e0) / (e1 - e0)));
  return t * t * (3 - 2 * t);
}
// 水域盆地：地形在盆地內下凹，水面固定在 pz + water_plane.y（v25 水面整片埋在地面下看不見）
const waterBasins = (manifest.water_plane && manifest.water_plane.enabled) ? (manifest.water_basins || []) : [];
const waterLevelY = pz + Number((manifest.water_plane || {}).y ?? -0.45);
function basinSignedDist(b, x, z) {
  if (b.kind === 'circle') return Math.hypot(x - b.x, z - b.z) - b.r;
  const dx = Math.max(b.x0 - x, 0, x - b.x1);
  const dz = Math.max(b.z0 - z, 0, z - b.z1);
  if (dx === 0 && dz === 0) return -Math.min(x - b.x0, b.x1 - x, z - b.z0, b.z1 - z);
  return Math.hypot(dx, dz);
}
function basinMask(x, z) {
  let m = 0;
  for (const b of waterBasins) m = Math.max(m, 1.0 - smoothstep(-4.0, 3.0, basinSignedDist(b, x, z)));
  return m;
}
function getTerrainY(x, z) {
  const y = getTerrainYDry(x, z);
  if (!waterBasins.length) return y;
  const m = basinMask(x, z);
  if (m <= 0) return y;
  const bed = waterLevelY - Number((waterBasins[0] || {}).depth_m || 1.6);
  return y * (1 - m) + bed * m;
}
let waterInViewFrames = 0;
let _waterProbe = null;
function waterProbePoints() {
  if (_waterProbe) return _waterProbe;
  _waterProbe = [];
  for (const b of waterBasins) {
    const pts = b.kind === 'circle' ? [[b.x, b.z]] : [[(b.x0 + b.x1) / 2, (b.z0 + b.z1) / 2], [b.x0 + 6, (b.z0 + b.z1) / 2], [b.x1 - 6, (b.z0 + b.z1) / 2]];
    for (const [x, z] of pts) _waterProbe.push(new THREE.Vector3(x, waterLevelY, z));
  }
  return _waterProbe;
}
function waterStats() {
  const enabled = Boolean(manifest.water_plane && manifest.water_plane.enabled);
  const probes = waterProbePoints().map((p) => ({ x: p.x, z: p.z, terrainY: Number(getTerrainY(p.x, p.z).toFixed(3)) }));
  const submerged = probes.filter((p) => p.terrainY < waterLevelY - 0.3).length;
  return { enabled, basins: waterBasins.length, level: Number(waterLevelY.toFixed(3)), probes, submergedProbes: submerged,
           visible: enabled && waterBasins.length > 0 && submerged === probes.length && waterInViewFrames > 0, inViewFrames: waterInViewFrames };
}
function getTerrainYDry(x, z) {
  const r = Math.hypot(x, z);
  const micro = 0.06 * Math.sin(x * 0.05) * Math.cos(z * 0.05);
  if (r <= 34.0) return pz + micro;
  // Keep west and east gameplay corridors gentle up to r=44
  let corridorMask = 1.0;
  if (Math.abs(z) < 12.0 && Math.abs(x) < 44.0) {
    corridorMask = smoothstep(36.0, 46.0, Math.abs(x));
  }
  const hillT = smoothstep(34.0, 108.0, r) * corridorMask;
  const ang = Math.atan2(z, x);
  const ridge = 14.0 + 7.5 * Math.sin(ang * 5.0 + 0.6) + 4.5 * Math.cos(r * 0.09) + 2.5 * Math.sin(x * 0.11) * Math.cos(z * 0.11);
  return pz + micro + hillT * Math.max(4.0, ridge);
}

const scene = new THREE.Scene();
scene.fog = new THREE.FogExp2(tv.fog_hex || 0xd8e8f5, Number(tv.fog_density || 0.0034));

const camera = new THREE.PerspectiveCamera(54, window.innerWidth / window.innerHeight, 0.2, 850);
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.08;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
document.body.appendChild(renderer.domElement);

// Warm Sun Sky Dome (ShaderMaterial) + Soft Clouds
const skyGeo = new THREE.SphereGeometry(380, 32, 20);
const skyMat = new THREE.ShaderMaterial({
  side: THREE.BackSide,
  depthWrite: false,
  uniforms: {
    topColor: { value: new THREE.Color(tv.sky_top_hex || 0x5fa8e8) },
    midColor: { value: new THREE.Color(tv.sky_mid_hex || 0xbce0f7) },
    horizonColor: { value: new THREE.Color(tv.sky_horizon_hex || 0xf9e2be) },
  },
  vertexShader: `varying vec3 vPos; void main(){ vPos = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: `
    uniform vec3 topColor; uniform vec3 midColor; uniform vec3 horizonColor;
    varying vec3 vPos;
    void main() {
      float h = normalize(vPos).y;
      vec3 col = mix(horizonColor, midColor, smoothstep(-0.02, 0.22, h));
      col = mix(col, topColor, smoothstep(0.20, 0.78, h));
      gl_FragColor = vec4(col, 1.0);
    }
  `,
});
scene.add(new THREE.Mesh(skyGeo, skyMat));

const cloudMat = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.95, metalness: 0.0, transparent: true, opacity: 0.88 });
for (let i = 0; i < 12; i++) {
  const cg = new THREE.Group();
  const ang = (i / 12) * Math.PI * 2;
  const dist = 110 + (i % 3) * 35;
  cg.position.set(Math.cos(ang) * dist, 58 + (i % 4) * 6, Math.sin(ang) * dist);
  for (let j = 0; j < 3; j++) {
    const puff = new THREE.Mesh(new THREE.SphereGeometry(7 + (j % 2) * 3, 10, 8), cloudMat);
    puff.position.set((j - 1) * 7.5, (j === 1 ? 2.2 : 0), (j % 2) * 2.0);
    puff.scale.set(1.4, 0.75, 1.0);
    cg.add(puff);
  }
  scene.add(cg);
}

// 3-Point Soft Daylight / Theme Lighting (eliminates pitch-black backs)
scene.add(new THREE.HemisphereLight(tv.hemi_sky_hex || 0xb8dcff, tv.hemi_ground_hex || 0x5c7a4e, Number(tv.hemi_energy || 1.35)));
const sun = new THREE.DirectionalLight(tv.sun_hex || 0xfff1d6, Number(tv.sun_energy || 1.85));
sun.position.set(55, 85, 50);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
sun.shadow.camera.near = 5;
sun.shadow.camera.far = 240;
const sc = 78;
sun.shadow.camera.left = -sc;
sun.shadow.camera.right = sc;
sun.shadow.camera.top = sc;
sun.shadow.camera.bottom = -sc;
sun.shadow.bias = -0.0005;
scene.add(sun);

const fillLight = new THREE.DirectionalLight(tv.fill_hex || 0xdbeafe, Number(tv.fill_energy || 0.65));
fillLight.position.set(-48, 36, -55);
scene.add(fillLight);

// Camera-side fill (follows the 3rd-person camera): dark-albedo themes (obsidian / basalt) were
// rendering sun-shadowed facades as crushed-black silhouettes in the v25 walkthrough VLM audit.
const camFill = new THREE.DirectionalLight(tv.cam_fill_hex || 0xffffff, Number(tv.cam_fill_energy || 0.9));
// 均勻底光：深色玄武岩／樹幹在陰影側仍被 VLM 判 crushed black（v25 火山主題重編後）
scene.add(new THREE.AmbientLight(0xffffff, Number(tv.ambient_floor || 0.3)));
camFill.castShadow = false;
scene.add(camFill);
scene.add(camFill.target);

// Seamless 2048x2048 World Splatmap (Cobblestone Plaza, Cross Avenues, Dirt Trails, Grass & Shadows)
function buildWorldSplatmap() {
  const S = 2048;
  const W = 240.0;
  const c = document.createElement('canvas');
  c.width = S; c.height = S;
  const ctx = c.getContext('2d');
  const toPx = (v) => ((v + W * 0.5) / W) * S;
  const lenPx = (m) => (m / W) * S;

  // Base terrain surface
  ctx.fillStyle = tv.ground_base_hex || '#5a8f49';
  ctx.fillRect(0, 0, S, S);
  for (let i = 0; i < 6500; i++) {
    const px = (i * 733 + 17) % S;
    const py = (i * 1399 + 53) % S;
    const r = 2 + (i % 5);
    ctx.fillStyle = (i % 5 === 0) ? (tv.ground_speckle_a || '#73aa5a') : (i % 3 === 0 ? (tv.ground_speckle_b || '#4c7c3d') : (tv.ground_base_hex || '#659a51'));
    ctx.beginPath(); ctx.arc(px, py, r, 0, Math.PI * 2); ctx.fill();
  }
  // 細微地表顆粒：舊版 3×3 px 實心方塊在 240 m 地圖上是 35 cm 彩色紙屑（架構師審片）。
  // 改為半透明、次像素大小的柔和微粒，只提供質感不搶畫面。
  ctx.save();
  ctx.globalAlpha = 0.22;
  for (let i = 0; i < 2400; i++) {
    const px = (i * 1987 + 91) % S + ((i * 37) % 7) / 7;
    const py = (i * 2711 + 43) % S + ((i * 53) % 5) / 5;
    ctx.fillStyle = (i % 3 === 0) ? (tv.accent_dot_a || '#fde68a') : (i % 2 === 0 ? (tv.accent_dot_b || '#fbcfe8') : (tv.ground_speckle_a || '#73aa5a'));
    ctx.beginPath(); ctx.arc(px, py, 0.7, 0, Math.PI * 2); ctx.fill();
  }
  ctx.restore();

  // Soft curved trails to West & East outer zones
  ctx.lineCap = 'round';
  ctx.strokeStyle = tv.trail_hex || '#9c7e58';
  ctx.lineWidth = lenPx(5.2);
  ctx.beginPath();
  ctx.moveTo(toPx(-26), toPx(0));
  ctx.quadraticCurveTo(toPx(-31), toPx(2), toPx(-35), toPx(2.5));
  ctx.stroke();

  ctx.beginPath();
  ctx.moveTo(toPx(26), toPx(0));
  ctx.quadraticCurveTo(toPx(30), toPx(-1), toPx(34), toPx(0));
  ctx.stroke();

  // Cross Avenues (North, West, East, South)
  const roadCurb = tv.road_curb_hex || '#8b8378';
  const roadBase = tv.road_base_hex || '#a7a095';
  const roadStyle = tv.road_style || 'cobblestone';
  const drawCobbleRect = (x0, z0, x1, z1) => {
    const rx = toPx(Math.min(x0, x1)), rz = toPx(Math.min(z0, z1));
    const rw = lenPx(Math.abs(x1 - x0)), rh = lenPx(Math.abs(z1 - z0));
    ctx.fillStyle = roadCurb;
    ctx.fillRect(rx - 4, rz - 4, rw + 8, rh + 8);
    ctx.fillStyle = roadBase;
    ctx.fillRect(rx, rz, rw, rh);
    if (roadStyle === 'cyber_asphalt') {
      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 3;
      ctx.strokeRect(rx + 2, rz + 2, Math.max(4, rw - 4), Math.max(4, rh - 4));
    } else {
      for (let k = 0; k < 220; k++) {
        const sx = rx + ((k * 97) % Math.max(10, rw - 6));
        const sy = rz + ((k * 151) % Math.max(10, rh - 6));
        ctx.fillStyle = (k % 2 === 0) ? roadCurb : roadBase;
        ctx.fillRect(sx, sy, 5, 4);
      }
    }
  };
  drawCobbleRect(-3.2, -29.0, 3.2, 22.0);
  drawCobbleRect(-27.5, -3.0, 27.5, 3.0);

  // Central Circular Plaza (r = 12.2m) with curb ring
  const cx = toPx(0), cz = toPx(0), cr = lenPx(12.2);
  ctx.fillStyle = roadCurb;
  ctx.beginPath(); ctx.arc(cx, cz, cr + 5, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = roadBase;
  ctx.beginPath(); ctx.arc(cx, cz, cr, 0, Math.PI * 2); ctx.fill();
  ctx.strokeStyle = (roadStyle === 'cyber_asphalt') ? '#22d3ee' : roadCurb;
  ctx.lineWidth = 3;
  for (let rRing = 3.0; rRing <= 11.5; rRing += 2.2) {
    ctx.beginPath(); ctx.arc(cx, cz, lenPx(rRing), 0, Math.PI * 2); ctx.stroke();
  }

  // Soft Ambient Occlusion under buildings
  for (const b of manifest.buildings || []) {
    const bx = toPx(b.x), bz = toPx(b.z), br = lenPx(4.8);
    const grad = ctx.createRadialGradient(bx, bz, br * 0.2, bx, bz, br);
    grad.addColorStop(0, 'rgba(30, 38, 28, 0.42)');
    grad.addColorStop(1, 'rgba(30, 38, 28, 0.0)');
    ctx.fillStyle = grad;
    ctx.beginPath(); ctx.arc(bx, bz, br, 0, Math.PI * 2); ctx.fill();
  }

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 4;
  return tex;
}

const terrainGeo = new THREE.PlaneGeometry(240, 240, 160, 160);
terrainGeo.rotateX(-Math.PI / 2);
const tPos = terrainGeo.attributes.position;
for (let i = 0; i < tPos.count; i++) {
  const vx = tPos.getX(i);
  const vz = tPos.getZ(i);
  tPos.setY(i, getTerrainY(vx, vz));
}
terrainGeo.computeVertexNormals();
const terrainMesh = new THREE.Mesh(
  terrainGeo,
  new THREE.MeshStandardMaterial({ map: buildWorldSplatmap(), roughness: 0.92, metalness: 0.0 })
);
terrainMesh.receiveShadow = true;
scene.add(terrainMesh);

if (manifest.water_plane && manifest.water_plane.enabled) {
  const wp = manifest.water_plane;
  const waterGeo = new THREE.PlaneGeometry(Number(wp.size_m || 240), Number(wp.size_m || 240));
  waterGeo.rotateX(-Math.PI / 2);
  const waterMat = new THREE.MeshStandardMaterial({
    color: wp.color_hex || '#1e90ff',
    emissive: wp.emissive_hex || '#000000',
    emissiveIntensity: Number(wp.emissive_intensity || 0.0),
    roughness: Number(wp.roughness || 0.18),
    metalness: Number(wp.metalness || 0.1),
    transparent: Number(wp.opacity ?? 0.82) < 1.0,
    opacity: Number(wp.opacity ?? 0.82),
  });
  const waterMesh = new THREE.Mesh(waterGeo, waterMat);
  // water_plane.y 是相對地形基準 pz 的偏移（舊版當成絕對高度，水面埋在 pz=2.0 地面以下）
  waterMesh.position.set(Number(wp.x || 0), pz + Number(wp.y ?? -0.38), Number(wp.z || 0));
  waterMesh.userData.isWater = true;
  window.__waterInfo = { level: pz + Number(wp.y ?? -0.38), basins: waterBasins.length };
  scene.add(waterMesh);
}

const loader = new GLTFLoader();
const gltfCache = new Map();
async function loadAsset(url) {
  if (!gltfCache.has(url)) {
    const gltf = await loader.loadAsync(url);
    gltf.scene.traverse((o) => {
      if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; }
    });
    gltfCache.set(url, gltf);
  }
  const cached = gltfCache.get(url);
  return { scene: SkeletonUtils.clone(cached.scene), animations: cached.animations || [] };
}

// True Metric Height Normalizer: scales any GLB to exact targetHeightM & grounds minY to footprint min terrainY
let maxBuildingFloatM = 0.0;
function placeNormalizedToHeight(root, x, z, yaw = 0, targetHeightM = null, tintHex = null, footprintM = null, addSkirt = false) {
  root.scale.setScalar(1.0);
  root.rotation.set(0, yaw, 0);
  root.position.set(0, 0, 0);
  root.updateMatrixWorld(true);
  const rawBox = new THREE.Box3().setFromObject(root);
  const rawH = Math.max(0.01, rawBox.max.y - rawBox.min.y);
  const scale = (targetHeightM && targetHeightM > 0) ? (targetHeightM / rawH) : 1.0;
  root.scale.setScalar(scale);
  root.position.set(x, 0, z);
  root.updateMatrixWorld(true);
  const finalBox = new THREE.Box3().setFromObject(root);
  let groundY = getTerrainY(x, z);
  if (footprintM && footprintM.length >= 2) {
    const hw = Number(footprintM[0]) * 0.42;
    const hd = Number(footprintM[1]) * 0.42;
    groundY = Math.min(
      groundY,
      getTerrainY(x - hw, z - hd),
      getTerrainY(x + hw, z - hd),
      getTerrainY(x - hw, z + hd),
      getTerrainY(x + hw, z + hd)
    );
  }
  root.position.y = groundY - finalBox.min.y;
  if (addSkirt) {
    const bw = Math.max(2.5, (finalBox.max.x - finalBox.min.x) * 0.88);
    const bd = Math.max(2.5, (finalBox.max.z - finalBox.min.z) * 0.88);
    const skirtGeo = new THREE.BoxGeometry(bw, 0.90, bd);
    const skirtMat = new THREE.MeshStandardMaterial({
      color: tv.road_curb_hex || '#5a544d',
      roughness: 0.92,
      metalness: 0.05,
    });
    const skirt = new THREE.Mesh(skirtGeo, skirtMat);
    skirt.position.set(x, groundY - 0.35, z);
    skirt.rotation.y = yaw;
    skirt.receiveShadow = true;
    skirt.castShadow = true;
    scene.add(skirt);
    root.updateMatrixWorld(true);
    const groundedBox = new THREE.Box3().setFromObject(root);
    const floatGap = Math.max(0.0, groundedBox.min.y - groundY - 0.01);
    maxBuildingFloatM = Math.max(maxBuildingFloatM, floatGap);
  }
  if (tintHex && tintHex.toLowerCase() !== '#ffffff') {
    const tc = new THREE.Color(tintHex);
    root.traverse((o) => {
      if (o.isMesh && o.material) {
        o.material = o.material.clone();
        if (o.material.color) o.material.color.multiply(tc);
      }
    });
  }
  scene.add(root);
  return { root, heightM: finalBox.max.y - finalBox.min.y };
}

// 1. Buildings (with static collider registration for Spring-Arm camera)
const staticColliders = [];
const staticColliderBoxes = [];
function registerStaticCollider(obj, checkBox = true) {
  staticColliders.push(obj);
  if (checkBox) {
    obj.updateMatrixWorld(true);
    const bx = new THREE.Box3().setFromObject(obj);
    const cx = (bx.min.x + bx.max.x) * 0.5;
    const cz = (bx.min.z + bx.max.z) * 0.5;
    const hx = Math.max(0.8, (bx.max.x - bx.min.x) * 0.475);
    const hz = Math.max(0.8, (bx.max.z - bx.min.z) * 0.475);
    staticColliderBoxes.push(new THREE.Box3(
      new THREE.Vector3(cx - hx, bx.min.y, cz - hz),
      new THREE.Vector3(cx + hx, bx.max.y, cz + hz)
    ));
  }
}
const buildingObjs = [];
let maxBuildingHeightM = 0.0;
for (const b of manifest.buildings || []) {
  const gltf = await loadAsset(b.glb);
  const { root, heightM } = placeNormalizedToHeight(
    gltf.scene, b.x, b.z, b.yaw || 0, b.target_height_m || 7.5, b.tint_hex || null, b.footprint_m || [6.5, 6.5], true
  );
  maxBuildingHeightM = Math.max(maxBuildingHeightM, heightM);
  registerStaticCollider(root);
  const fadeMeshes = [];
  if (b.enterable) {
    root.traverse((o) => {
      if (o.isMesh && o.material) {
        o.material = o.material.clone();
        fadeMeshes.push(o);
      }
    });
  }
  buildingObjs.push({ meta: b, root, fadeMeshes, heightM, faded: false });

  for (const ip of b.interior_props || []) {
    const ig = await loadAsset(ip.glb);
    placeNormalizedToHeight(ig.scene, ip.x, ip.z, ip.yaw || 0, ip.target_height_m || 1.0);
  }
}

// 2. Plaza props, Fences, Boulders, Ruins Arches, Relic Chest, Multi-Layer Portal
for (const p of manifest.plaza_props || []) {
  const g = await loadAsset(p.glb);
  const { root } = placeNormalizedToHeight(g.scene, p.x, p.z, p.yaw || 0, p.target_height_m || 1.5);
  if ((p.asset_key || '').includes('fountain') || (p.prop_id || '').includes('fountain')) {
    registerStaticCollider(root);
  }
}
for (const f of manifest.fences || []) {
  const g = await loadAsset(f.glb);
  placeNormalizedToHeight(g.scene, f.x, f.z, f.yaw || 0, f.target_height_m || 1.35);
}
for (const b of manifest.boulders || []) {
  const g = await loadAsset(b.glb);
  placeNormalizedToHeight(g.scene, b.x, b.z, b.yaw || 0, b.target_height_m || 2.2);
}
for (const a of manifest.ruins_arches || []) {
  const g = await loadAsset(a.glb);
  const { root } = placeNormalizedToHeight(g.scene, a.x, a.z, a.yaw || 0, a.target_height_m || 5.2);
  registerStaticCollider(root, false);
}

let ruinsChestObj = null;
for (const c of manifest.chests || []) {
  const g = await loadAsset(c.glb);
  const { root } = placeNormalizedToHeight(g.scene, c.x, c.z, c.yaw || 0, c.target_height_m || 0.80);
  ruinsChestObj = { meta: c, root, opened: false };
}

// Multi-Layer Magic Portal in East Ancient Ruins Altar
const portalBaseY = getTerrainY(manifest.ruins_portal.x, manifest.ruins_portal.z);
const portalGroup = new THREE.Group();
portalGroup.position.set(manifest.ruins_portal.x, portalBaseY, manifest.ruins_portal.z);
const runeDisc = new THREE.Mesh(
  new THREE.CylinderGeometry(2.1, 2.3, 0.16, 32),
  new THREE.MeshStandardMaterial({ color: 0x334155, emissive: 0x0369a1, emissiveIntensity: 0.45, roughness: 0.5 })
);
runeDisc.position.y = 0.08;
portalGroup.add(runeDisc);
const ringOuter = new THREE.Mesh(
  new THREE.TorusGeometry(1.65, 0.08, 12, 48),
  new THREE.MeshStandardMaterial({ color: 0x7dd3fc, emissive: 0x0284c7, emissiveIntensity: 0.9, roughness: 0.2 })
);
ringOuter.rotation.x = Math.PI / 2;
ringOuter.position.y = 0.28;
portalGroup.add(ringOuter);
const ringInner = new THREE.Mesh(
  new THREE.TorusGeometry(1.15, 0.06, 12, 36),
  new THREE.MeshStandardMaterial({ color: 0xfde047, emissive: 0xd97706, emissiveIntensity: 0.7, roughness: 0.25 })
);
ringInner.position.y = 1.7;
portalGroup.add(ringInner);
const portalCrystal = new THREE.Mesh(
  new THREE.OctahedronGeometry(0.65, 0),
  new THREE.MeshStandardMaterial({ color: 0x38bdf8, emissive: 0x0ea5e9, emissiveIntensity: 0.85, roughness: 0.15 })
);
portalCrystal.position.y = 1.7;
portalGroup.add(portalCrystal);
const portalLight = new THREE.PointLight(0x38bdf8, 1.8, 14);
portalLight.position.y = 1.8;
portalGroup.add(portalLight);
scene.add(portalGroup);

// 3. Street Lamps (4.2m normalized) with warm PointLights
if (manifest.lamp_glb && manifest.street_lamps.length > 0) {
  const lampProto = (await loadAsset(manifest.lamp_glb)).scene;
  for (const sl of manifest.street_lamps) {
    placeNormalizedToHeight(lampProto.clone(true), sl.x, sl.z, sl.yaw || 0, sl.target_height_m || 4.2);
    const ptL = new THREE.PointLight(0xffb347, 1.4, 15);
    ptL.position.set(sl.x, getTerrainY(sl.x, sl.z) + 3.5, sl.z);
    scene.add(ptL);
  }
}

// 4. Breakable Barrels (0.95m normalized, intact + 8-piece M-C fractured)
const barrelItems = [];
for (const b of manifest.barrels || []) {
  const intact = (await loadAsset(b.glb)).scene;
  placeNormalizedToHeight(intact, b.x, b.z, b.yaw || 0, b.target_height_m || 0.95);
  const frac = (await loadAsset(b.fractured_glb)).scene;
  placeNormalizedToHeight(frac, b.x, b.z, b.yaw || 0, b.target_height_m || 0.95);
  frac.visible = false;
  const pieceInit = [];
  frac.traverse((o) => {
    if (o.isMesh) pieceInit.push({ obj: o, pos: o.position.clone(), dir: new THREE.Vector3((Math.random()-0.5)*2.4, 0.8 + Math.random()*1.4, (Math.random()-0.5)*2.4) });
  });
  barrelItems.push({ meta: b, intact, frac, pieceInit, shattered: false, shatterT: 0 });
}

// 5. Instanced Pine + Oak Forest (normalized to 8.5m - 13.0m & grounded to getTerrainY)
let treeInstances = 0;
async function addInstancedTrees(glbUrl, treeList) {
  if (!glbUrl || !treeList.length) return;
  const proto = (await loadAsset(glbUrl)).scene;
  proto.updateMatrixWorld(true);
  const rawBox = new THREE.Box3().setFromObject(proto);
  const rawH = Math.max(0.01, rawBox.max.y - rawBox.min.y);
  const minYRatio = rawBox.min.y / rawH;
  const dummy = new THREE.Object3D();
  proto.traverse((o) => {
    if (!o.isMesh) return;
    const im = new THREE.InstancedMesh(o.geometry, o.material, treeList.length);
    im.castShadow = true; im.receiveShadow = true;
    for (let i = 0; i < treeList.length; i++) {
      const t = treeList[i];
      const targetH = t.target_height_m || 10.5;
      const sc = targetH / rawH;
      const ty = getTerrainY(t.x, t.z) - minYRatio * targetH;
      dummy.position.set(t.x, ty, t.z);
      dummy.rotation.set(0, t.yaw || 0, 0);
      dummy.scale.setScalar(sc);
      dummy.updateMatrix();
      im.setMatrixAt(i, dummy.matrix);
    }
    im.instanceMatrix.needsUpdate = true;
    scene.add(im);
  });
  treeInstances += treeList.length;
}
const pineTrees = (manifest.trees || []).filter((t) => (t.species || 'pine') !== 'oak');
const oakTrees = (manifest.trees || []).filter((t) => t.species === 'oak');
await addInstancedTrees(manifest.tree_glb, pineTrees);
await addInstancedTrees(manifest.oak_tree_glb || manifest.tree_glb, oakTrees);

// 6. 4 Living Patrol NPCs (metric height normalized)
const npcActors = [];
for (const n of manifest.npcs || []) {
  const gltf = await loadAsset(n.glb);
  const w0 = n.waypoints[0];
  const { root } = placeNormalizedToHeight(gltf.scene, w0.x, w0.z, 0, n.target_height_m || 1.65);
  const mixer = new THREE.AnimationMixer(root);
  if (gltf.animations && gltf.animations.length > 0) {
    // 片段名依動作來源而異（rescue：walk-loop；motion3d：walk_forward-loop）：精確名找不到就模糊比對 walk
    const clip = gltf.animations.find((a) => a.name === n.walk_clip) || gltf.animations.find((a) => /walk/i.test(a.name)) || gltf.animations[0];
    mixer.clipAction(clip).play();
  }
  npcActors.push({ meta: n, root, mixer, baseYOffset: root.position.y - getTerrainY(w0.x, w0.z) });
}

// 7. Player Avatar (metric height normalized) + 3 Switchable Handheld Tools
const avatarKeys = Object.keys(manifest.player_avatars || {});
let activeAvatarIdx = Math.max(0, avatarKeys.indexOf('chibifox_v23'));
const loadedAvatars = {};
for (const k of avatarKeys) {
  const av = manifest.player_avatars[k];
  const gltf = await loadAsset(av.glb);
  const { root } = placeNormalizedToHeight(gltf.scene, 0, 10, Math.PI, av.target_height_m || 1.45);
  const baseYOffset = root.position.y - getTerrainY(0, 10);
  root.visible = (k === avatarKeys[activeAvatarIdx]);
  const mixer = new THREE.AnimationMixer(root);
  const idleAct = gltf.animations.length ? mixer.clipAction(gltf.animations.find((a)=>a.name.toLowerCase().includes('idle')) || gltf.animations[0]) : null;
  const walkAct = gltf.animations.length ? mixer.clipAction(gltf.animations.find((a)=>a.name.toLowerCase().includes('walk')) || gltf.animations[0]) : null;
  if (walkAct) walkAct.play();
  else if (idleAct) idleAct.play();
  let handBone = null;
  root.traverse((o) => { if (o.isBone && /RightHand|Hand\.R/i.test(o.name)) handBone = o; });
  loadedAvatars[k] = { root, mixer, idleAct, walkAct, handBone, baseYOffset };
}

const toolMeshes = {};
for (const tk of ['sword', 'lantern', 'wand']) {
  const tMeta = (manifest.tools || {})[tk];
  if (tMeta) {
    const tg = (await loadAsset(tMeta.glb)).scene;
    const rawB = new THREE.Box3().setFromObject(tg);
    // 手持工具以最長邊縮放：平放的板手／長杖若按高度縮放會變得比角色還大
    const rawSize = new THREE.Vector3();
    rawB.getSize(rawSize);
    const rawL = Math.max(0.01, rawSize.x, rawSize.y, rawSize.z);
    tg.scale.setScalar((tMeta.target_height_m || 0.70) / rawL);
    tg.visible = false;
    scene.add(tg);
    toolMeshes[tk] = tg;
  }
}
const lanternLight = new THREE.PointLight(0xffb84d, 0.0, 12);
scene.add(lanternLight);

// Game State & Quest
const player = { x: 0, y: getTerrainY(0, 9.5), z: 9.5, yaw: Math.PI, tool: 'sword' };
const gameState = {
  questStep: 1,
  hasKey: false,
  chestOpened: false,
  portalActive: false,
  barrelShattered: false,
  roofFaded: false,
  dialogueVisible: false,
  activeTool: 'sword',
};

function attachToolToPlayer() {
  const av = loadedAvatars[avatarKeys[activeAvatarIdx]];
  for (const tk of ['sword', 'lantern', 'wand']) {
    const tm = toolMeshes[tk];
    if (!tm) continue;
    tm.visible = (tk === player.tool);
    if (tm.visible && av) {
      if (av.handBone) {
        const wp = new THREE.Vector3();
        av.handBone.getWorldPosition(wp);
        tm.position.copy(wp);
      } else {
        tm.position.set(player.x + Math.cos(player.yaw) * 0.45, player.y + 0.85, player.z - Math.sin(player.yaw) * 0.45);
      }
      tm.rotation.y = player.yaw;
    }
  }
  lanternLight.intensity = (player.tool === 'lantern') ? 3.2 : 0.0;
  lanternLight.position.set(player.x, player.y + 1.3, player.z);
  gameState.activeTool = player.tool;
}

// Gentle translucent fade when approaching enterable buildings (never makes whole building vanish)
function updateBuildingsRoofFade() {
  let anyFaded = false;
  for (const b of buildingObjs) {
    if (!b.meta.enterable) continue;
    const d = Math.hypot(player.x - b.meta.x, player.z - b.meta.z);
    const inside = d < (b.meta.interior_radius_m || 6.0);
    b.faded = inside;
    if (inside) anyFaded = true;
    for (const m of b.fadeMeshes) {
      m.material.transparent = inside;
      m.material.opacity = inside ? 0.45 : 1.0;
    }
  }
  if (anyFaded) gameState.everRoofFaded = true;
  gameState.roofFaded = anyFaded || Boolean(gameState.everRoofFaded);
}

function showDialogue(speaker, text) {
  dlgSpeaker.textContent = speaker;
  dlgText.textContent = text;
  dlgBox.style.display = 'block';
  gameState.dialogueVisible = true;
}
function hideDialogue() {
  dlgBox.style.display = 'none';
  gameState.dialogueVisible = false;
}

function triggerSwing() {
  if (player.tool !== 'sword') return;
  for (const bi of barrelItems) {
    const d = Math.hypot(player.x - bi.meta.x, player.z - bi.meta.z);
    if (d < 4.5 && !bi.shattered) {
      bi.shattered = true;
      bi.intact.visible = false;
      bi.frac.visible = true;
      gameState.barrelShattered = true;
      if (bi.meta.has_key) {
        gameState.hasKey = true;
        gameState.questStep = Math.max(gameState.questStep, 4);
        questTextEl.textContent = `4. Open ${relicSpeaker} & activate Portal [E]`;
      }
    }
  }
}

const td = manifest.theme_dialogues || {};
const themeTitle = manifest.theme_name || manifest.world_id;
const guardianSpeaker = td.guardian_name || `${themeTitle} Guardian`;
const keeperSpeaker = td.keeper_name || `${themeTitle} Keeper`;
const relicSpeaker = td.relic_name || `${themeTitle} Relic Vault`;
// 第 0 幀 HUD 只有中性初值（Loading quest...／Tool 1–3），這裡依本主題 manifest 填入，避免舊主題字眼殘留
questTextEl.textContent = `1. Talk to ${guardianSpeaker} in ${themeTitle} [E]`;
for (const [tk, tMeta] of Object.entries(manifest.tools || {})) {
  const el = document.getElementById(`tool-label-${tk}`);
  if (el && tMeta.label) el.textContent = tMeta.label;
}

function triggerInteract() {
  for (const a of npcActors) {
    const d = Math.hypot(player.x - a.root.position.x, player.z - a.root.position.z);
    if (d < 5.0) {
      showDialogue(a.meta.name, a.meta.dialogue);
      if (a.meta.npc_id === 'npc_guardian' && gameState.questStep < 2) {
        gameState.questStep = 2;
        questTextEl.textContent = `2. Explore the Landmark & talk to ${keeperSpeaker} [E]`;
      } else if (a.meta.npc_id === 'npc_keeper' && gameState.questStep < 3) {
        gameState.questStep = 3;
        questTextEl.textContent = '3. Equip Tool [1] & break the Outpost Crates for the Key [F]';
      }
      return;
    }
  }
  if (ruinsChestObj && Math.hypot(player.x - ruinsChestObj.meta.x, player.z - ruinsChestObj.meta.z) < 6.0) {
    if (gameState.hasKey) {
      ruinsChestObj.opened = true;
      gameState.chestOpened = true;
      gameState.portalActive = true;
      portalCrystal.material.emissiveIntensity = 2.4;
      portalLight.intensity = 4.5;
      questTextEl.textContent = `QUEST COMPLETE! ${themeTitle} Portal Awakened!`;
      showDialogue(relicSpeaker, `You unlocked the Relic Vault and awakened the ${themeTitle} Portal!`);
    }
  }
}

window.addEventListener('keydown', (e) => {
  if (e.key === '1') player.tool = 'sword';
  if (e.key === '2') player.tool = 'lantern';
  if (e.key === '3') player.tool = 'wand';
  if (e.code === 'KeyF') triggerSwing();
  if (e.code === 'KeyE') triggerInteract();
  if (e.code === 'KeyC') {
    loadedAvatars[avatarKeys[activeAvatarIdx]].root.visible = false;
    activeAvatarIdx = (activeAvatarIdx + 1) % avatarKeys.length;
    loadedAvatars[avatarKeys[activeAvatarIdx]].root.visible = true;
  }
});

// Smooth Catmull-Rom Quest Curve driven by manifest.quest_waypoints
const rawWp = (manifest.quest_waypoints && manifest.quest_waypoints.length >= 4)
  ? manifest.quest_waypoints
  : [[0.0, 18.0], [4.5, 5.2], [-4.5, -4.5], [0.0, -17.2], [-34.5, 2.5], [0.0, 4.8], [31.0, 0.2], [34.5, 0.4]];
const questCurve = new THREE.CatmullRomCurve3(
  rawWp.map((p) => new THREE.Vector3(Number(p[0]), 0, Number(p[1]))),
  false,
  'catmullrom',
  0.28
);

const camRaycaster = new THREE.Raycaster();
let cameraInsideMeshFrames = 0;
let minExploredX = Infinity, maxExploredX = -Infinity, minExploredZ = Infinity, maxExploredZ = -Infinity;

function updateNPCsAt(tNorm) {
  const sec = tNorm * 15.0;
  for (const act of npcActors) {
    const wps = act.meta.waypoints || [];
    if (wps.length >= 2) {
      const segs = wps.length;
      const p = ((tNorm * 1.2) % 1.0) * segs;
      const i0 = Math.floor(p) % segs;
      const i1 = (i0 + 1) % segs;
      const a = p - Math.floor(p);
      const nx = wps[i0].x + (wps[i1].x - wps[i0].x) * a;
      const nz = wps[i0].z + (wps[i1].z - wps[i0].z) * a;
      act.root.position.set(nx, getTerrainY(nx, nz) + act.baseYOffset, nz);
      act.root.rotation.y = Math.atan2(wps[i1].x - wps[i0].x, wps[i1].z - wps[i0].z);
    }
    act.mixer.setTime(sec);
  }
}

function syncPlayerMeshAndCamera(tSec, lookAheadPt) {
  const av = loadedAvatars[avatarKeys[activeAvatarIdx]];
  if (av) {
    av.root.position.set(player.x, player.y + av.baseYOffset, player.z);
    av.root.rotation.y = player.yaw;
    av.mixer.setTime(tSec);
  }
  attachToolToPlayer();
  updateBuildingsRoofFade();

  for (const bi of barrelItems) {
    if (bi.shattered) {
      const k = Math.min(1.0, bi.shatterT);
      for (const p of bi.pieceInit) {
        p.obj.position.set(
          p.pos.x + p.dir.x * k,
          Math.max(0.05, p.pos.y + p.dir.y * k - 1.6 * k * k),
          p.pos.z + p.dir.z * k
        );
        p.obj.rotation.x = k * 2.4;
      }
    }
  }
  portalCrystal.rotation.y = tSec * 1.4;
  ringInner.rotation.y = -tSec * 1.1;
  ringOuter.rotation.z = tSec * 0.6;

  // Spring-Arm Collision-Safe 3rd-Person Follow Camera (raycasts from chest to ideal camera)
  const camDist = 6.8;
  const camH = 3.1;
  const chestOrigin = new THREE.Vector3(player.x, player.y + 1.35, player.z);
  const idealCam = new THREE.Vector3(
    player.x - Math.sin(player.yaw) * camDist,
    player.y + camH,
    player.z - Math.cos(player.yaw) * camDist
  );
  const rayDir = new THREE.Vector3().subVectors(idealCam, chestOrigin);
  const rayLen = rayDir.length();
  if (rayLen > 0.1 && staticColliders.length > 0) {
    rayDir.normalize();
    camRaycaster.set(chestOrigin, rayDir);
    camRaycaster.far = rayLen;
    const hits = camRaycaster.intersectObjects(staticColliders, true);
    if (hits.length > 0 && hits[0].distance < rayLen) {
      const safeD = Math.max(1.8, hits[0].distance - 0.35);
      camera.position.copy(chestOrigin).addScaledVector(rayDir, safeD);
    } else {
      camera.position.copy(idealCam);
    }
  } else {
    camera.position.copy(idealCam);
  }
  camera.position.y = Math.max(camera.position.y, getTerrainY(camera.position.x, camera.position.z) + 0.8);
  // 多輪推出：推出一個碰撞盒後可能落進相鄰建物（v25 女巫主題 cam_inside=1）
  for (let pass = 0; pass < 4; pass++) {
    let moved = false;
    for (const bx of staticColliderBoxes) {
      if (bx.containsPoint(camera.position)) {
        const center = new THREE.Vector3();
        bx.getCenter(center);
        const pushDir = new THREE.Vector3(camera.position.x - center.x, 0, camera.position.z - center.z);
        if (pushDir.lengthSq() < 1e-4) pushDir.set(0, 0, 1);
        pushDir.normalize();
        const outDist = Math.hypot(bx.max.x - center.x, bx.max.z - center.z) + 0.5;
        camera.position.x = center.x + pushDir.x * outDist;
        camera.position.z = center.z + pushDir.z * outDist;
        moved = true;
      }
    }
    if (!moved) break;
  }
  if (staticColliderBoxes.some((bx) => bx.containsPoint(camera.position))) {
    // 仍卡在盒內：退回角色正後上方的短臂相機（角色本身站在可走區，必定在盒外）
    camera.position.set(
      player.x - Math.sin(player.yaw) * 1.6,
      player.y + 3.4,
      player.z - Math.cos(player.yaw) * 1.6
    );
  }
  for (const bx of staticColliderBoxes) {
    if (bx.containsPoint(camera.position)) {
      cameraInsideMeshFrames++;
      break;
    }
  }
  camera.lookAt(lookAheadPt.x, player.y + 1.55, lookAheadPt.z);
  camFill.position.set(camera.position.x, camera.position.y + 2.0, camera.position.z);
  camFill.target.position.set(lookAheadPt.x, player.y + 1.0, lookAheadPt.z);
}

function applyPlaythroughAt(tNorm) {
  const t = Math.max(0, Math.min(1, tNorm));
  const pt = questCurve.getPointAt(t);
  const ahead = questCurve.getPointAt(Math.min(1, t + 0.025));
  player.x = pt.x;
  player.z = pt.z;
  player.y = getTerrainY(pt.x, pt.z);
  minExploredX = Math.min(minExploredX, player.x);
  maxExploredX = Math.max(maxExploredX, player.x);
  minExploredZ = Math.min(minExploredZ, player.z);
  maxExploredZ = Math.max(maxExploredZ, player.z);
  const dx = ahead.x - pt.x, dz = ahead.z - pt.z;
  if (Math.hypot(dx, dz) > 0.001) {
    player.yaw = Math.atan2(dx, dz);
  }
  player.tool = (t < 0.35) ? 'lantern' : (t < 0.78 ? 'sword' : 'wand');

  if (t >= 0.08 && t < 0.25) {
    gameState.questStep = Math.max(gameState.questStep, 2);
    showDialogue(guardianSpeaker, td.guardian_dialogue || `Welcome to ${themeTitle}! Head to the Landmark Tower!`);
    questTextEl.textContent = `2. Explore Landmark & talk to ${keeperSpeaker} [E]`;
  } else if (t >= 0.32 && t < 0.50) {
    gameState.questStep = Math.max(gameState.questStep, 3);
    showDialogue(keeperSpeaker, td.keeper_dialogue || 'Equip Tool [1] and smash the Outpost Crates for the Relic Key!');
    questTextEl.textContent = '3. Equip Tool [1] & smash Outpost Crates [F]';
  } else if (t >= 0.60) {
    hideDialogue();
    for (const bi of barrelItems) {
      if (bi.meta.barrel_id && bi.meta.barrel_id.startsWith('woods_barrel')) {
        bi.shattered = true; bi.intact.visible = false; bi.frac.visible = true;
        bi.shatterT = Math.min(1.0, (t - 0.60) * 5.0);
      }
    }
    gameState.barrelShattered = true;
    gameState.hasKey = true;
    gameState.questStep = Math.max(gameState.questStep, 4);
    questTextEl.textContent = `4. Open ${relicSpeaker} & activate Portal [E]`;
  }
  if (t >= 0.85) {
    gameState.chestOpened = true;
    gameState.portalActive = true;
    portalCrystal.material.emissiveIntensity = 2.4;
    portalLight.intensity = 4.5;
    showDialogue(relicSpeaker, `Portal Awakened! ${themeTitle} Quest Complete!`);
    questTextEl.textContent = `QUEST COMPLETE! ${themeTitle} Portal Awakened!`;
  }

  updateNPCsAt(t);
  syncPlayerMeshAndCamera(t * 15.0, ahead);
  renderer.render(scene, camera);
}

applyPlaythroughAt(0.0);
hud.textContent = `${manifest.world_id} | ${themeTitle} | Buildings: ${buildingObjs.length} | Trees: ${treeInstances} | NPCs: ${npcActors.length}`;

window.__WORLD_QA__ = {
  ready: true,
  renderFrame(tNorm) {
    if (tNorm === 0) { cameraInsideMeshFrames = 0; waterInViewFrames = 0; }
    applyPlaythroughAt(tNorm);
    if (waterBasins.length) {
      camera.updateMatrixWorld();
      const fr = new THREE.Frustum().setFromProjectionMatrix(new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
      if (waterProbePoints().some((p) => fr.containsPoint(p) && p.distanceTo(camera.position) < 140)) waterInViewFrames++;
    }
    return { t: tNorm, drawCalls: renderer.info.render.calls, triangles: renderer.info.render.triangles };
  },
  renderWaterView() {
    const pts = waterProbePoints();
    if (!pts.length) return false;
    const target = pts.reduce((a, b) => (Math.hypot(a.x, a.z) <= Math.hypot(b.x, b.z) ? a : b));
    const dir = new THREE.Vector3(target.x, 0, target.z).normalize();
    const eye = new THREE.Vector3(target.x - dir.x * 42, getTerrainY(target.x - dir.x * 42, target.z - dir.z * 42) + 16, target.z - dir.z * 42);
    camera.position.copy(eye);
    camera.lookAt(target.x, waterLevelY, target.z);
    renderer.render(scene, camera);
    return true;
  },
  getStats() {
    return {
      ready: true,
      worldId: manifest.world_id,
      loadedChunks: (manifest.chunks || []).length,
      buildings: buildingObjs.length,
      maxBuildingHeightM: Number(maxBuildingHeightM.toFixed(2)),
      maxBuildingFloatM: Number(maxBuildingFloatM.toFixed(4)),
      staticColliderCount: staticColliderBoxes.length,
      treeInstances,
      npcCount: npcActors.length,
      cameraInsideMeshFrames,
      water: waterStats(),
      exploredBboxSpanM: Number(Math.max(maxExploredX - minExploredX, maxExploredZ - minExploredZ, 0).toFixed(2)),
      drawCalls: renderer.info.render.calls,
      triangles: renderer.info.render.triangles,
    };
  },
  getGameState() {
    return { ...gameState, playerPos: { x: player.x, y: player.y, z: player.z } };
  },
};
"""
    with open(os.path.join(app_dir, "cozy_rpg_app.js"), "w", encoding="utf-8") as f:
        f.write(js)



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
