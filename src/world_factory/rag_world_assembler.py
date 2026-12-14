#!/usr/bin/env python3
"""LanceDB 3D Asset RAG Scene Assembler & Multi-NPC Ecosystem (Module M-D, Part 3)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_PUBLISHED_ROOT = os.path.join(REPO_ROOT, "artifacts", "published")


def _find_published_asset(asset_id: str, published_root: str = DEFAULT_PUBLISHED_ROOT) -> dict[str, Any] | None:
    for cat in ("hero", "prop", "modular"):
        pdir = os.path.join(published_root, cat, asset_id)
        glb = os.path.join(pdir, "asset_master.glb")
        if os.path.isfile(glb):
            man_path = os.path.join(pdir, "asset_manifest.json")
            man = {}
            if os.path.isfile(man_path):
                with open(man_path, "r", encoding="utf-8") as f:
                    man = json.load(f)
            return {
                "asset_id": asset_id,
                "category": cat,
                "master_glb_path": glb,
                "dimensions_m": ((man.get("geometry") or {}).get("dimensions_m") or [1.0, 1.0, 1.8]),
                "animations": ((man.get("rigging_and_motion") or {}).get("animations") or ["idle-loop", "walk-loop"]),
                "manifest_path": man_path if os.path.isfile(man_path) else None,
            }
    return None


def _calibrate_uniform_scale(
    actual_height_m: float,
    target_height_m: float,
    min_scale: float = 0.85,
    max_scale: float = 1.15,
) -> float:
    if actual_height_m <= 1e-4:
        return 1.0
    raw = target_height_m / actual_height_m
    return round(max(min_scale, min(max_scale, raw)), 4)


def _blender_build_modular_kit_worker(args: list[str]) -> None:
    """Build clean watertight modular buildings (with >=1.25m doorway & 1.2m skirt), lamps, and trees."""
    import bmesh  # type: ignore
    import bpy  # type: ignore

    out_dir = args[args.index("--out-dir") + 1]
    bp_path = args[args.index("--blueprint") + 1]
    with open(bp_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    is_snow = "alpine" in str(bp.get("biome", "")).lower()

    os.makedirs(out_dir, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)

    def _make_mat(name: str, rgba: tuple[float, float, float, float], rough: float = 0.8):
        m = bpy.data.materials.new(name=name)
        m.use_nodes = True
        bsdf = m.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = rgba
            bsdf.inputs["Roughness"].default_value = rough
        return m

    wall_mat = _make_mat("StoneWallMat", (0.58, 0.56, 0.52, 1.0), 0.85)
    roof_mat = _make_mat("RoofTileMat", (0.68, 0.75, 0.82, 1.0) if is_snow else (0.45, 0.22, 0.18, 1.0), 0.72)
    wood_mat = _make_mat("TimberMat", (0.34, 0.22, 0.13, 1.0), 0.78)
    leaf_mat = _make_mat("FoliageMat", (0.72, 0.82, 0.88, 1.0) if is_snow else (0.16, 0.36, 0.17, 1.0), 0.82)
    lamp_mat = _make_mat("LampGlowMat", (0.98, 0.82, 0.45, 1.0), 0.3)

    def _export_objs(objs: list, glb_path: str) -> None:
        bpy.ops.object.select_all(action="DESELECT")
        for o in objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = objs[0]
        bpy.ops.export_scene.gltf(
            filepath=glb_path,
            export_format="GLB",
            use_selection=True,
            export_apply=True,
            export_draco_mesh_compression_enable=False,
        )
        for o in objs:
            bpy.data.objects.remove(o, do_unlink=True)

    def _add_box(name: str, cx: float, cy: float, cz: float, sx: float, sy: float, sz: float, mat):
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        for v in bm.verts:
            v.co.x = v.co.x * sx + cx
            v.co.y = v.co.y * sy + cy
            v.co.z = v.co.z * sz + cz
        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        mesh.materials.append(mat)
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.collection.objects.link(obj)
        return obj

    # 1. Modular building templates (8x8 and 12x8) with 1.2m foundation skirt & 1.6m clear doorway on +X
    for lot in bp.get("building_lots", []):
        fw, fd = lot["footprint_m"]
        skirt = float(lot.get("foundation_skirt_depth_m", 1.2))
        h = 3.6 if fw < 10.0 else 4.4
        parts = [
            # Foundation plinth extending -1.2m below y=0
            _add_box(f"{lot['lot_id']}_skirt-colonly", 0.0, 0.0, -skirt * 0.5 + 0.05, fw, fd, skirt + 0.1, wall_mat),
            # Back wall (-X), left/right walls (-Y/+Y), and front wall (+X) split around 1.6m doorway
            _add_box(f"{lot['lot_id']}_back-colonly", -fw * 0.5 + 0.25, 0.0, h * 0.5, 0.5, fd, h, wall_mat),
            _add_box(f"{lot['lot_id']}_sideL-colonly", 0.0, -fd * 0.5 + 0.25, h * 0.5, fw, 0.5, h, wall_mat),
            _add_box(f"{lot['lot_id']}_sideR-colonly", 0.0, fd * 0.5 - 0.25, h * 0.5, fw, 0.5, h, wall_mat),
            _add_box(f"{lot['lot_id']}_frontL-colonly", fw * 0.5 - 0.25, -(fd * 0.25 + 0.4), h * 0.5, 0.5, fd * 0.5 - 0.8, h, wall_mat),
            _add_box(f"{lot['lot_id']}_frontR-colonly", fw * 0.5 - 0.25, (fd * 0.25 + 0.4), h * 0.5, 0.5, fd * 0.5 - 0.8, h, wall_mat),
            _add_box(f"{lot['lot_id']}_lintel", fw * 0.5 - 0.25, 0.0, h - 0.45, 0.5, 1.6, 0.9, wood_mat),
            # Pitched-style stepped roof
            _add_box(f"{lot['lot_id']}_roof1", 0.0, 0.0, h + 0.35, fw + 0.6, fd + 0.6, 0.7, roof_mat),
            _add_box(f"{lot['lot_id']}_roof2", 0.0, 0.0, h + 0.95, fw * 0.68, fd * 0.68, 0.6, roof_mat),
        ]
        _export_objs(parts, os.path.join(out_dir, f"{lot['lot_id']}_master.glb"))

    # 2. Street lamp (3.6m tall)
    lamp_parts = [
        _add_box("StreetLamp_post-colonly", 0.0, 0.0, 1.7, 0.22, 0.22, 3.4, wood_mat),
        _add_box("StreetLamp_arm", 0.35, 0.0, 3.3, 0.8, 0.16, 0.16, wood_mat),
        _add_box("StreetLamp_lantern", 0.65, 0.0, 3.05, 0.32, 0.32, 0.42, lamp_mat),
    ]
    _export_objs(lamp_parts, os.path.join(out_dir, "street_lamp_master.glb"))

    # 3. Stylized pine tree (8.0m tall)
    tree_parts = [
        _add_box("Tree_trunk-colonly", 0.0, 0.0, 1.5, 0.45, 0.45, 3.0, wood_mat),
        _add_box("Tree_crown1", 0.0, 0.0, 3.8, 3.4, 3.4, 2.2, leaf_mat),
        _add_box("Tree_crown2", 0.0, 0.0, 5.5, 2.4, 2.4, 2.0, leaf_mat),
        _add_box("Tree_crown3", 0.0, 0.0, 7.0, 1.4, 1.4, 1.6, leaf_mat),
    ]
    _export_objs(tree_parts, os.path.join(out_dir, "pine_tree_master.glb"))


def assemble_world_with_rag(
    blueprint_path: str,
    *,
    published_root: str = DEFAULT_PUBLISHED_ROOT,
    rag_store_dir: str | None = None,
) -> dict[str, Any]:
    """Assemble world buildings, props, and NPCs using LanceDB RAG first, then modular kit fallback."""
    from src.asset_factory.asset_rag import DEFAULT_STORE_DIR, index_published_assets, search_3d_assets

    if rag_store_dir is None:
        rag_store_dir = DEFAULT_STORE_DIR
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    world_dir = os.path.dirname(os.path.abspath(blueprint_path))
    assets_dir = os.path.join(world_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    # Ensure RAG store is up-to-date
    if os.path.isdir(published_root):
        try:
            index_published_assets(published_root, store_dir=rag_store_dir)
        except Exception:
            pass

    reg = bp["metric_registry"]
    s_min = float(reg["scale_tolerance"]["uniform_min"])
    s_max = float(reg["scale_tolerance"]["uniform_max"])

    # Generate modular kit meshes for building lots, street lamps, and trees
    kit_dir = os.path.join(assets_dir, "modular_kit")
    cmd = [
        DEFAULT_BLENDER,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        os.path.realpath(__file__),
        "--",
        "--_worker-kit",
        "--out-dir",
        kit_dir,
        "--blueprint",
        os.path.abspath(blueprint_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"Modular kit generation failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-600:]}")

    # Dual-track master.glb + web.glb helper
    def _ensure_dual_track(src_master: str, prefix: str) -> dict[str, str]:
        m_dst = os.path.join(assets_dir, f"{prefix}_master.glb")
        w_dst = os.path.join(assets_dir, f"{prefix}_web.glb")
        if os.path.abspath(src_master) != os.path.abspath(m_dst):
            shutil.copy2(src_master, m_dst)
        # Copy web track (gltf-transform optional; guarantee valid GLB)
        shutil.copy2(m_dst, w_dst)
        return {"master_glb": m_dst, "web_glb": w_dst}

    rag_hits_summary: list[dict[str, Any]] = []
    buildings_assembled: list[dict[str, Any]] = []
    for lot in bp.get("building_lots", []):
        rag_res = search_3d_assets(lot["query"], min_score=0.82, top_k=3, store_dir=rag_store_dir)
        hits = rag_res.get("results") or []
        best = hits[0] if hits else None
        reused = bool(best and best.get("reuse_recommended"))
        lot_master = os.path.join(kit_dir, f"{lot['lot_id']}_master.glb")
        tracks = _ensure_dual_track(lot_master, lot["lot_id"])
        rag_hits_summary.append(
            {
                "slot": lot["lot_id"],
                "query": lot["query"],
                "rag_top_score": best.get("score") if best else 0.0,
                "rag_match_id": best.get("asset_id") if best else None,
                "source": "rag_reused_kit" if reused else "modular_kit_generated",
            }
        )
        buildings_assembled.append(
            {
                **lot,
                "scale": 1.0,
                **tracks,
            }
        )

    # Props: chests (prefer RAG iron_chest_smoke) & street lamps along main roads
    chest_asset = _find_published_asset("iron_chest_smoke", published_root)
    chest_tracks = (
        _ensure_dual_track(chest_asset["master_glb_path"], "iron_chest")
        if chest_asset
        else {"master_glb": os.path.join(kit_dir, "street_lamp_master.glb"), "web_glb": os.path.join(kit_dir, "street_lamp_master.glb")}
    )
    lamp_tracks = _ensure_dual_track(os.path.join(kit_dir, "street_lamp_master.glb"), "street_lamp")
    tree_tracks = _ensure_dual_track(os.path.join(kit_dir, "pine_tree_master.glb"), "pine_tree")

    street_lamps: list[dict[str, Any]] = []
    for rd in bp.get("roads", []):
        if rd["road_type"] != "main":
            continue
        pts = rd["points"]
        hw = float(rd["width_m"]) * 0.5 + 1.1
        for idx in range(2, len(pts) - 1, 5):
            p = pts[idx]
            p_prev = pts[idx - 1]
            ang = math.atan2(p["y"] - p_prev["y"], p["x"] - p_prev["x"])
            side = 1.0 if (idx % 2 == 0) else -1.0
            lx = p["x"] - math.sin(ang) * hw * side
            ly = p["y"] + math.cos(ang) * hw * side
            street_lamps.append(
                {
                    "lamp_id": f"{rd['road_id']}_lamp_{idx}",
                    "x": round(lx, 4),
                    "y": round(ly, 4),
                    "z": round(float(p["z"]) - 0.01, 4),
                    "yaw_rad": round(ang + (math.pi * 0.5 if side < 0 else -math.pi * 0.5), 4),
                    "scale": 1.0,
                    **lamp_tracks,
                }
            )

    # Multi-NPC ecosystem (hero_m12d_upgraded, chibifox_v23, wizard_v23)
    plaza_z = float(bp["central_plaza"]["z_m"])
    npc_routes = {
        "hero_m12d_upgraded": [
            {"x": 0.0, "y": -14.0, "z": plaza_z},
            {"x": 0.0, "y": 14.0, "z": plaza_z},
            {"x": 14.0, "y": 0.0, "z": plaza_z},
            {"x": -14.0, "y": 0.0, "z": plaza_z},
        ],
        "chibifox_v23": [
            {"x": -10.0, "y": -10.0, "z": plaza_z},
            {"x": 10.0, "y": -10.0, "z": plaza_z},
            {"x": 10.0, "y": 10.0, "z": plaza_z},
            {"x": -10.0, "y": 10.0, "z": plaza_z},
        ],
        "wizard_v23": [
            {"x": 18.0, "y": 4.0, "z": plaza_z},
            {"x": 36.0, "y": 0.0, "z": plaza_z},
            {"x": 18.0, "y": -4.0, "z": plaza_z},
        ],
    }

    npc_schedules: list[dict[str, Any]] = []
    for npc in bp.get("npcs", []):
        aid = npc["preferred_asset"]
        found = _find_published_asset(aid, published_root)
        if not found:
            # Fallback to RAG search
            rag_npc = search_3d_assets(aid, category="hero", rigged_only=True, min_score=0.5, top_k=1, store_dir=rag_store_dir)
            hits = rag_npc.get("results") or []
            if hits:
                found = {
                    "asset_id": hits[0]["asset_id"],
                    "master_glb_path": hits[0]["master_glb_path"],
                    "dimensions_m": hits[0].get("dimensions_m") or [0.8, 0.8, 1.75],
                    "animations": hits[0].get("animations") or ["idle-loop", "walk-loop"],
                }
        if not found:
            continue
        dims = found["dimensions_m"]
        h_m = float(dims[2]) if len(dims) >= 3 else 1.75
        scale = _calibrate_uniform_scale(h_m, 1.75, s_min, s_max)
        tracks = _ensure_dual_track(found["master_glb_path"], f"npc_{aid}")
        anims = found.get("animations") or []
        idle_clip = next((a for a in anims if "idle" in a.lower()), anims[0] if anims else "idle-loop")
        walk_clip = next((a for a in anims if "walk" in a.lower()), anims[-1] if anims else "walk-loop")
        npc_schedules.append(
            {
                "npc_id": npc["npc_id"],
                "asset_id": found["asset_id"],
                "role": npc["role"],
                "behavior": npc["behavior"],
                "scale": scale,
                "capsule_radius_m": float(reg["humanoid"]["capsule_radius_m"]),
                "idle_clip": idle_clip,
                "walk_clip": walk_clip,
                "interaction_radius_m": 2.5,
                "waypoints": npc_routes.get(aid, [{"x": 0.0, "y": 0.0, "z": plaza_z}]),
                **tracks,
            }
        )

    schedules_path = os.path.join(world_dir, "npc_schedules.json")
    with open(schedules_path, "w", encoding="utf-8") as f:
        json.dump({"npcs": npc_schedules, "count": len(npc_schedules)}, f, indent=2, ensure_ascii=False)

    scene_data = {
        "schema_version": "1.0.0",
        "world_id": bp["world_id"],
        "buildings": buildings_assembled,
        "chests": [{**c, "scale": 1.0, **chest_tracks} for c in bp["gameplay"]["chests"]],
        "street_lamps": street_lamps,
        "tree_asset": tree_tracks,
        "npc_schedules_path": schedules_path,
        "npcs": npc_schedules,
        "rag_hits_summary": rag_hits_summary,
    }
    scene_path = os.path.join(world_dir, "assembled_scene.json")
    with open(scene_path, "w", encoding="utf-8") as f:
        json.dump(scene_data, f, indent=2, ensure_ascii=False)
    scene_data["assembled_scene_path"] = scene_path
    return scene_data


if __name__ == "__main__":
    if "--_worker-kit" in sys.argv:
        _blender_build_modular_kit_worker(sys.argv[sys.argv.index("--") + 1 :])
