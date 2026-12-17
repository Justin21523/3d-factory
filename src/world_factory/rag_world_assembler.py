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


def _has_base_color_texture(glb_path: str) -> bool:
    import struct

    if not os.path.isfile(glb_path):
        return False
    with open(glb_path, "rb") as f:
        raw = f.read()
    if len(raw) < 20 or raw[:4] != b"glTF":
        return False
    jlen = struct.unpack_from("<I", raw, 12)[0]
    gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    mats = gltf.get("materials") or []
    imgs = gltf.get("images") or []
    has_bc = any(isinstance((m.get("pbrMetallicRoughness") or {}).get("baseColorTexture"), dict) for m in mats)
    return bool(has_bc and len(imgs) > 0)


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


def _assemble_cozy_rpg_world(
    bp: dict[str, Any],
    world_dir: str,
    assets_dir: str,
    published_root: str,
    rag_store_dir: str,
) -> dict[str, Any]:
    """Assemble 100% real textured published GLBs into 4 Cozy RPG exploration zones (0 fake cubes)."""
    reg = bp["metric_registry"]
    s_min = float(reg["scale_tolerance"]["uniform_min"])
    s_max = float(reg["scale_tolerance"]["uniform_max"])
    plaza_z = float(bp["central_plaza"]["z_m"])

    def _copy_track(src_path: str, prefix: str) -> dict[str, str]:
        m_dst = os.path.join(assets_dir, f"{prefix}_master.glb")
        w_dst = os.path.join(assets_dir, f"{prefix}_web.glb")
        if os.path.abspath(src_path) != os.path.abspath(m_dst):
            shutil.copy2(src_path, m_dst)
        shutil.copy2(m_dst, w_dst)
        return {"master_glb": m_dst, "web_glb": w_dst}

    manifest_entries: list[dict[str, Any]] = []
    asset_tracks: dict[str, dict[str, str]] = {}

    def _require_pub(aid: str, prefix: str | None = None, subpath: str = "asset_master.glb") -> dict[str, Any]:
        found = _find_published_asset(aid, published_root)
        if not found:
            raise FileNotFoundError(f"Required published asset '{aid}' not found under {published_root}")
        src_p = os.path.join(os.path.dirname(found["master_glb_path"]), subpath)
        if not os.path.isfile(src_p):
            src_p = found["master_glb_path"]
        key = prefix or aid
        tracks = _copy_track(src_p, key)
        asset_tracks[key] = tracks
        has_tex = _has_base_color_texture(src_p)
        manifest_entries.append(
            {
                "slot": key,
                "asset_id": aid,
                "category": found["category"],
                "source": "published",
                "published_path": src_p,
                "web_glb": tracks["web_glb"],
                "has_base_color_texture": has_tex,
                "is_derivative": (subpath != "asset_master.glb" and "fractured" in subpath),
                "is_cube_placeholder": False,
            }
        )
        return {**found, **tracks}

    # Resolve all real published assets across the 4 RPG zones
    fountain = _require_pub("village_fountain")
    stall = _require_pub("market_stall_cartoon")
    lamp = _require_pub("cartoon_street_lamp")
    cottage = _require_pub("cozy_guild_cottage")
    tower = _require_pub("cartoon_wizard_tower")
    pine = _require_pub("cartoon_pine_tree")
    oak = _require_pub("cartoon_oak_tree")
    fence = _require_pub("wooden_fence_cartoon")
    boulder = _require_pub("mossy_boulder_cartoon")
    barrel = _require_pub("wooden_barrel_cartoon")
    barrel_frac = _require_pub("wooden_barrel_cartoon", prefix="wooden_barrel_fractured", subpath="destructible/fractured.glb")
    table = _require_pub("tavern_table_cartoon")
    shelf = _require_pub("alchemy_shelf_cartoon")
    arch = _require_pub("stone_wall_arch")
    chest = _require_pub("iron_chest_smoke")
    chest_moss = _require_pub("iron_chest_smoke", prefix="iron_chest_moss", subpath="variant_moss.glb")
    sword = _require_pub("tool_wooden_sword")
    lantern = _require_pub("tool_glow_lantern")
    wand = _require_pub("tool_magic_wand")
    # Optional cozy_mailbox_cartoon if published in Part 1 benchmark
    mailbox = _require_pub("cozy_mailbox_cartoon") if _find_published_asset("cozy_mailbox_cartoon", published_root) else None

    # Heroes / Player Avatars & NPCs
    chibifox = _require_pub("chibifox_v23", prefix="npc_chibifox_v23")
    catknight = _require_pub("catknight_cartoon", prefix="npc_catknight_cartoon")
    bunny = _require_pub("merchant_bunny_cartoon", prefix="npc_merchant_bunny_cartoon")
    wizard = _require_pub("wizard_v23", prefix="npc_wizard_v23")
    hero_m12d = _require_pub("hero_m12d_upgraded", prefix="npc_hero_m12d_upgraded")

    # 4 Zones High-Density Embervale Town Layout (core town r<=34m, outer forest+mountains 36m-110m)
    # Note: assembler (x, y) maps to Three.js (x, -y). So Three.js North (z=-28) => y=+28.
    def _pt(tx: float, tz: float) -> tuple[float, float]:
        return (tx, -tz)

    cottage_specs = [
        # North Avenue (4 cottages facing road tx=0)
        ("cottage_n_w1", "North Ave West Cottage 1", -10.5, -14.5, math.pi * 0.5, 7.4, "#fff6eb", False),
        ("cottage_n_e1", "North Ave East Cottage 1", 10.5, -14.5, -math.pi * 0.5, 7.6, "#f7e6da", False),
        ("cottage_n_w2", "North Ave West Cottage 2", -10.5, -23.5, math.pi * 0.5, 7.8, "#f0ead8", False),
        ("cottage_guild_hall", "Embervale Guild Hall (Enterable)", 10.5, -23.5, -math.pi * 0.5, 8.2, "#fbe5d6", True),
        # West Avenue (3 cottages facing road tz=0)
        ("cottage_w_n1", "West Ave North Cottage", -15.5, -9.8, 0.0, 7.3, "#e9efe4", False),
        ("cottage_w_s1", "West Ave South Cottage", -15.5, 9.8, math.pi, 7.5, "#f9ede0", False),
        ("cottage_w_n2", "West Gate Cottage", -24.5, -9.8, 0.0, 7.9, "#f3dfd3", False),
        # East Avenue (3 cottages facing road tz=0)
        ("cottage_e_n1", "East Ave North Cottage", 15.5, -9.8, 0.0, 7.4, "#eef2e6", False),
        ("cottage_e_s1", "East Ave South Cottage", 15.5, 9.8, math.pi, 7.7, "#faecdc", False),
        ("cottage_e_s2", "East Gate Cottage", 24.5, 9.8, math.pi, 8.0, "#f2e1d5", False),
    ]

    buildings_assembled: list[dict[str, Any]] = []
    for cid, crole, tx, tz, yaw, h_m, tint, enterable in cottage_specs:
        ax, ay = _pt(tx, tz)
        b_entry: dict[str, Any] = {
            "lot_id": cid,
            "role": crole,
            "query": "cozy_guild_cottage",
            "center_xy": [ax, ay],
            "yaw_rad": round(yaw, 4),
            "footprint_m": [8.5, 8.5],
            "z_pad_m": plaza_z,
            "scale": 1.0,
            "target_height_m": h_m,
            "tint_hex": tint,
            "enterable": enterable,
            "interior_radius_m": 8.5 if enterable else 0.0,
            "interior_props": (
                [
                    {"asset_key": "tavern_table_cartoon", "x": ax - 0.8, "y": ay + 0.5, "z": plaza_z, "yaw_rad": 0.2, "scale": 1.0, "target_height_m": 1.0, **table},
                    {"asset_key": "alchemy_shelf_cartoon", "x": ax + 1.2, "y": ay + 1.5, "z": plaza_z, "yaw_rad": -math.pi * 0.5, "scale": 1.0, "target_height_m": 2.4, **shelf},
                    {"asset_key": "iron_chest_smoke", "x": ax - 1.2, "y": ay - 1.2, "z": plaza_z, "yaw_rad": 0.6, "scale": 1.0, "target_height_m": 0.8, **chest},
                ]
                if enterable
                else []
            ),
            **cottage,
        }
        buildings_assembled.append(b_entry)

    # North Avenue Landmark: 13.5m Wizard Tower at (tx=0, tz=-28) => (ax=0, ay=28)
    tw_x, tw_y = _pt(0.0, -28.0)
    buildings_assembled.append(
        {
            "lot_id": "wizard_tower",
            "role": "Archmage Wizard Tower (Landmark)",
            "query": "cartoon_wizard_tower",
            "center_xy": [tw_x, tw_y],
            "yaw_rad": 0.0,
            "footprint_m": [10.0, 10.0],
            "z_pad_m": plaza_z,
            "scale": 1.0,
            "target_height_m": 13.5,
            "tint_hex": "#ffffff",
            "enterable": True,
            "interior_radius_m": 11.5,
            "interior_props": [],
            **tower,
        }
    )

    # 4 Market Stalls tightly framing the Central Fountain Plaza (facing center (0,0))
    stall_coords = [
        ("market_stall_nw", "Market Stall NW", -7.2, -6.2),
        ("market_stall_ne", "Market Stall NE", 7.2, -6.2),
        ("market_stall_sw", "Market Stall SW", -7.2, 6.2),
        ("market_stall_se", "Market Stall SE", 7.2, 6.2),
    ]
    for sid, srole, tx, tz in stall_coords:
        ax, ay = _pt(tx, tz)
        syaw = round(math.atan2(-tx, -tz), 4)
        buildings_assembled.append(
            {
                "lot_id": sid,
                "role": srole,
                "query": "market_stall_cartoon",
                "center_xy": [ax, ay],
                "yaw_rad": syaw,
                "footprint_m": [4.5, 4.0],
                "z_pad_m": plaza_z,
                "scale": 1.0,
                "target_height_m": 3.4,
                "tint_hex": "#ffffff",
                "enterable": False,
                **stall,
            }
        )

    # Central Fountain + Wizard Tower Open-Air Alchemy Courtyard + Cottage Front Mailboxes & Tables
    plaza_props: list[dict[str, Any]] = [
        {"prop_id": "plaza_fountain", "asset_key": "village_fountain", "x": 0.0, "y": 0.0, "z": plaza_z, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": 3.6, **fountain},
        # Wizard Tower open-air alchemy courtyard (tx in [-4, 4], tz in [-23, -19] => ay in [19, 23])
        {"prop_id": "tower_alchemy_shelf", "asset_key": "alchemy_shelf_cartoon", "x": -3.0, "y": 22.0, "z": plaza_z, "yaw_rad": 0.4, "scale": 1.0, "target_height_m": 2.4, **shelf},
        {"prop_id": "tower_alchemy_table", "asset_key": "tavern_table_cartoon", "x": 2.8, "y": 21.5, "z": plaza_z, "yaw_rad": -0.3, "scale": 1.0, "target_height_m": 1.0, **table},
        {"prop_id": "tower_alchemy_chest", "asset_key": "iron_chest_smoke", "x": -2.6, "y": 19.6, "z": plaza_z, "yaw_rad": 0.8, "scale": 1.0, "target_height_m": 0.8, **chest},
        # Plaza benches/tables beside stalls
        {"prop_id": "plaza_table_w", "asset_key": "tavern_table_cartoon", "x": -5.5, "y": 0.0, "z": plaza_z, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": 1.0, **table},
        {"prop_id": "plaza_table_e", "asset_key": "tavern_table_cartoon", "x": 5.5, "y": 0.0, "z": plaza_z, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": 1.0, **table},
    ]
    if mailbox:
        for idx, (mx, mz, myaw) in enumerate([(-6.8, -14.5, 1.57), (6.8, -14.5, -1.57), (-15.5, -6.2, 0.0), (15.5, 6.2, 3.14)]):
            ax, ay = _pt(mx, mz)
            plaza_props.append({"prop_id": f"cottage_mailbox_{idx}", "asset_key": "cozy_mailbox_cartoon", "x": ax, "y": ay, "z": plaza_z, "yaw_rad": myaw, "scale": 1.0, "target_height_m": 1.35, **mailbox})

    # Street lamps (6 around Central Plaza + avenues)
    lamp_coords_three = [
        (-8.8, -4.2), (8.8, -4.2), (-8.8, 4.2), (8.8, 4.2), (-4.2, -9.2), (4.2, 9.2),
        (-4.8, -17.5), (4.8, -17.5), (-18.5, -4.2), (18.5, 4.2),
    ]
    street_lamps = [
        {
            "lamp_id": f"plaza_lamp_{i}",
            "x": lx,
            "y": -lz,
            "z": plaza_z,
            "yaw_rad": round(math.atan2(-lx, -lz), 4),
            "scale": 1.0,
            "target_height_m": 4.2,
            **lamp,
        }
        for i, (lx, lz) in enumerate(lamp_coords_three)
    ]

    # Zone C: West Gate Whispering Woods (Three.js x in [-38, -22], z in [-8, 12] => y in [-12, 8])
    barrels = [
        # Group 1 (contains Relic Key)
        {"barrel_id": "woods_barrel_0", "x": -30.5, "y": -3.5, "z": plaza_z, "yaw_rad": 0.2, "scale": 1.0, "target_height_m": 0.95, "has_key": True, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
        {"barrel_id": "woods_barrel_1", "x": -31.8, "y": -4.6, "z": plaza_z, "yaw_rad": 1.1, "scale": 1.0, "target_height_m": 0.92, "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
        # Group 2
        {"barrel_id": "woods_barrel_2", "x": -34.2, "y": 2.4, "z": plaza_z, "yaw_rad": -0.7, "scale": 1.0, "target_height_m": 0.98, "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
        {"barrel_id": "woods_barrel_3", "x": -35.4, "y": 3.5, "z": plaza_z, "yaw_rad": 0.5, "scale": 1.0, "target_height_m": 0.95, "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
        # Market stall decorative barrels
        {"barrel_id": "plaza_barrel_0", "x": -8.8, "y": 5.5, "z": plaza_z, "yaw_rad": 0.3, "scale": 1.0, "target_height_m": 0.95, "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
        {"barrel_id": "plaza_barrel_1", "x": 8.8, "y": -5.5, "z": plaza_z, "yaw_rad": 1.4, "scale": 1.0, "target_height_m": 0.95, "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]},
    ]
    fence_coords_three = [
        (-26.5, -5.2, 1.57), (-26.5, 5.2, 1.57),
        (-6.2, -13.5, 0.0), (6.2, -13.5, 0.0),
        (-13.5, -6.2, 1.57), (13.5, 6.2, 1.57),
    ]
    fences = [
        {"fence_id": f"fence_{i}", "x": fx, "y": -fz, "z": plaza_z, "yaw_rad": fyaw, "scale": 1.0, "target_height_m": 1.35, **fence}
        for i, (fx, fz, fyaw) in enumerate(fence_coords_three)
    ]
    boulder_coords_three = [
        (-28.5, -6.5, 2.2), (-36.0, 6.5, 2.6), (-33.5, -7.5, 1.9), (36.5, -7.5, 2.4), (35.5, 8.2, 2.0),
    ]
    boulders = [
        {"boulder_id": f"boulder_{i}", "x": bx, "y": -bz, "z": plaza_z, "yaw_rad": round(i * 1.1, 3), "scale": 1.0, "target_height_m": bh, **boulder}
        for i, (bx, bz, bh) in enumerate(boulder_coords_three)
    ]

    # Zone D: East Gate Ancient Ruins Altar (Three.js x in [24, 38], z in [-8, 10])
    # 5 stone_wall_arch (5.2m) in a semicircle around (tx=32, tz=0)
    ruins_center_x, ruins_center_z = 31.5, 0.0
    ruins_arches = []
    for i, ang in enumerate([-1.15, -0.58, 0.0, 0.58, 1.15]):
        ax_t = ruins_center_x + math.cos(ang) * 6.0
        az_t = ruins_center_z + math.sin(ang) * 6.0
        ruins_arches.append(
            {
                "arch_id": f"ruins_arch_{i}",
                "x": round(ax_t, 3),
                "y": round(-az_t, 3),
                "z": plaza_z,
                "yaw_rad": round(math.atan2(ruins_center_x - ax_t, ruins_center_z - az_t), 4),
                "scale": 1.0,
                "target_height_m": 5.2,
                **arch,
            }
        )
    ruins_chest = {
        "chest_id": "ruins_moss_chest",
        "x": 30.8,
        "y": 0.0,
        "z": plaza_z,
        "yaw_rad": -1.57,
        "scale": 1.0,
        "target_height_m": 0.80,
        **chest_moss,
    }
    ruins_portal = {"x": 34.2, "y": 0.0, "z": plaza_z}

    # 270+ Ring Forest + Street Corner Trees (8.5m - 13.0m) without blocking roads or clipping buildings
    rpg_trees: list[dict[str, Any]] = []
    rng = __import__("random").Random(42)
    # Street corner & town park trees (r in [13, 33], off-road and clear of buildings)
    town_tree_spots = [
        (-13.5, -19.5), (13.5, -19.5), (-19.5, -14.5), (19.5, -14.5),
        (-19.5, 14.5), (19.5, 14.5), (-11.5, 14.5), (11.5, 14.5),
        (-28.5, 14.5), (28.5, -14.5), (-14.5, 22.0), (14.5, 22.0),
        (-29.0, -14.5), (29.0, 14.5), (-6.5, 17.5), (6.5, 17.5),
    ]
    for i, (tx, tz) in enumerate(town_tree_spots):
        rpg_trees.append({
            "x": tx,
            "y": -tz,
            "z": plaza_z,
            "yaw_rad": round(rng.uniform(0, math.tau), 3),
            "scale": 1.0,
            "target_height_m": round(rng.uniform(8.5, 11.2), 2),
            "species": "oak" if i % 2 == 0 else "pine",
        })
    # Dense surrounding forest (r in [36, 92], excluding West Woods clearing & East Ruins clearing)
    attempts = 0
    while len(rpg_trees) < 275 and attempts < 4000:
        attempts += 1
        rad = rng.uniform(35.5, 92.0)
        ang = rng.uniform(0, math.tau)
        tx = math.cos(ang) * rad
        tz = math.sin(ang) * rad
        # Keep clear of West Woods gameplay clearing and East Ruins clearing
        if -38.5 <= tx <= -22.0 and -6.5 <= tz <= 8.5:
            continue
        if 24.0 <= tx <= 39.0 and -8.5 <= tz <= 8.5:
            continue
        # Minimum spacing 4.2m between trees
        if any((tx - t["x"]) ** 2 + (-tz - t["y"]) ** 2 < 17.5 for t in rpg_trees[-45:]):
            continue
        rpg_trees.append({
            "x": round(tx, 2),
            "y": round(-tz, 2),
            "z": plaza_z,
            "yaw_rad": round(rng.uniform(0, math.tau), 3),
            "scale": 1.0,
            "target_height_m": round(rng.uniform(8.8, 13.0), 2),
            "species": "pine" if (len(rpg_trees) % 3 != 0) else "oak",
        })

    # 4 Patrol & Ambient NPCs with real metric heights
    npc_defs = [
        {
            "npc_id": "npc_catknight",
            "name": "Sir Whiskers (Cat Knight)",
            "asset": catknight,
            "role": "Plaza Guard Captain",
            "target_height_m": 1.60,
            "waypoints": [{"x": 5.0, "y": 5.0, "z": plaza_z}, {"x": 5.0, "y": -5.0, "z": plaza_z}, {"x": -5.0, "y": -5.0, "z": plaza_z}, {"x": -5.0, "y": 5.0, "z": plaza_z}],
            "dialogue": "Welcome to Embervale Town! Walk north down the cobblestone avenue to the 13.5m Wizard Tower and speak with Archmage Elio.",
        },
        {
            "npc_id": "npc_bunny_merchant",
            "name": "Pip (Bunny Merchant)",
            "asset": bunny,
            "role": "Plaza Market Merchant",
            "target_height_m": 1.45,
            "waypoints": [{"x": -5.6, "y": 4.2, "z": plaza_z}, {"x": -5.6, "y": -4.2, "z": plaza_z}],
            "dialogue": "Fresh supplies at the Embervale Market! Press [1], [2], [3] to switch between Wooden Sword, Lantern, and Wand.",
        },
        {
            "npc_id": "npc_hero_patrol",
            "name": "Captain Rowan",
            "asset": hero_m12d,
            "role": "East Avenue Ranger",
            "target_height_m": 1.75,
            "waypoints": [{"x": 11.5, "y": 0.0, "z": plaza_z}, {"x": 23.0, "y": 0.0, "z": plaza_z}],
            "dialogue": "The ancient stone arches beyond the East Gate hum with magic. Don't forget the Relic Key from the West Woods barrels!",
        },
        {
            "npc_id": "npc_wizard_elio",
            "name": "Archmage Elio",
            "asset": wizard,
            "role": "Tower Archmage",
            "target_height_m": 1.75,
            "waypoints": [{"x": 1.8, "y": 21.5, "z": plaza_z}],
            "dialogue": "The Mossy Ruins portal sleeps! Equip Wooden Sword [1], cross the West Gate to smash the forest barrels for the Relic Key, then unlock the East Altar Chest.",
        },
    ]
    npc_schedules: list[dict[str, Any]] = []
    for nd in npc_defs:
        a = nd["asset"]
        anims = a.get("animations") or []
        idle_clip = next((x for x in anims if "idle" in x.lower()), anims[0] if anims else "idle")
        walk_clip = next((x for x in anims if "walk" in x.lower()), anims[-1] if anims else "walk")
        npc_schedules.append(
            {
                "npc_id": nd["npc_id"],
                "name": nd["name"],
                "asset_id": a["asset_id"],
                "role": nd["role"],
                "behavior": "patrol_and_talk",
                "scale": _calibrate_uniform_scale(float((a.get("dimensions_m") or [1, 1, 1.7])[2]), nd["target_height_m"], s_min, s_max),
                "target_height_m": nd["target_height_m"],
                "capsule_radius_m": float(reg["humanoid"]["capsule_radius_m"]),
                "idle_clip": idle_clip,
                "walk_clip": walk_clip,
                "interaction_radius_m": 3.5,
                "dialogue": nd["dialogue"],
                "waypoints": nd["waypoints"],
                "master_glb": a["master_glb"],
                "web_glb": a["web_glb"],
            }
        )

    schedules_path = os.path.join(world_dir, "npc_schedules.json")
    with open(schedules_path, "w", encoding="utf-8") as f:
        json.dump({"npcs": npc_schedules, "count": len(npc_schedules)}, f, indent=2, ensure_ascii=False)

    # Write world_manifest.json for W7 Zero-Fake-Cube Art Gate
    world_manifest = {
        "schema_version": "1.0.0",
        "world_id": bp["world_id"],
        "cube_placeholder_count": 0,
        "all_from_published": all(e["source"] == "published" for e in manifest_entries),
        "all_textured": all(e["has_base_color_texture"] for e in manifest_entries if not e.get("is_derivative")),
        "asset_count": len(manifest_entries),
        "assets": manifest_entries,
    }
    world_manifest_path = os.path.join(world_dir, "world_manifest.json")
    with open(world_manifest_path, "w", encoding="utf-8") as f:
        json.dump(world_manifest, f, indent=2, ensure_ascii=False)

    scene_data = {
        "schema_version": "2.0.0",
        "rpg_mode": True,
        "world_id": bp["world_id"],
        "plaza_z": plaza_z,
        "buildings": buildings_assembled,
        "plaza_props": plaza_props,
        "chests": [ruins_chest],
        "ruins_arches": ruins_arches,
        "ruins_portal": ruins_portal,
        "barrels": barrels,
        "fences": fences,
        "boulders": boulders,
        "street_lamps": street_lamps,
        "tree_asset": pine,
        "oak_tree_asset": oak,
        "rpg_trees": rpg_trees,
        "player_avatars": {
            "chibifox_v23": chibifox,
            "catknight_cartoon": catknight,
            "hero_m12d_upgraded": hero_m12d,
        },
        "tools": {
            "sword": sword,
            "lantern": lantern,
            "wand": wand,
        },
        "npc_schedules_path": schedules_path,
        "world_manifest_path": world_manifest_path,
        "npcs": npc_schedules,
        "rag_hits_summary": [{"slot": e["slot"], "rag_match_id": e["asset_id"], "source": "published_verified"} for e in manifest_entries],
    }
    scene_path = os.path.join(world_dir, "assembled_scene.json")
    with open(scene_path, "w", encoding="utf-8") as f:
        json.dump(scene_data, f, indent=2, ensure_ascii=False)
    scene_data["assembled_scene_path"] = scene_path
    return scene_data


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

    if bp.get("rpg_mode") or "cozy_rpg" in str(bp.get("world_id") or ""):
        return _assemble_cozy_rpg_world(bp, world_dir, assets_dir, published_root, rag_store_dir)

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
