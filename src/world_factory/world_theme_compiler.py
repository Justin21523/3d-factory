#!/usr/bin/env python3
"""Data-Driven RPG World Compiler (P3-6 Phase 0).

Compiles any `WorldThemeSpec` into a full 4-zone, metric-normalized,
OBB-collision-verified, 100%-real-GLB 3D RPG world across Godot 4.7.2,
Three.js 0.187.0 (Spring-Arm camera + 2048x2048 Splatmap), and Unity 6.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
import os
import random
import shutil
from typing import Any

from src.spatial_solver.solver import _box_signed_distance_xz, _rotated_extents_xz

from .blender_terrain_gn import build_terrain_and_chunks
from .navmesh_and_engines import (
    bake_world_navmesh,
    deploy_godot_world,
    deploy_threejs_world,
    deploy_unity_world,
)
from .rag_world_assembler import (
    DEFAULT_PUBLISHED_ROOT,
    _calibrate_uniform_scale,
    _find_published_asset,
    _has_base_color_texture,
)
from .world_planner import DEFAULT_WORLDS_ROOT, plan_world_blueprint
from .world_qc_runner import run_world_qc_and_walkthrough
from .route_planner import DEFAULT_CLEARANCE_M, MIN_ROUTE_SPAN_M, ObstacleGrid, footprint_from_glb, plan_route


DEFAULT_ASSET_HEIGHTS_M: dict[str, float] = {
    "fountain": 3.6,
    "stall": 3.4,
    "lamp": 4.2,
    "cottage": 7.6,
    "landmark_tower": 13.5,
    "tree_primary": 9.8,
    "tree_secondary": 10.6,
    "fence": 1.35,
    "boulder": 2.2,
    "barrel": 0.95,
    "table": 1.0,
    "shelf": 2.4,
    "arch": 5.2,
    "chest": 0.80,
    "signpost": 1.35,
    "tool_1": 0.75,
    "tool_2": 0.55,
    "tool_3": 0.85,
    "hero_player": 1.50,
    "hero_npc": 1.65,
}


@dataclass
class WorldThemeSpec:
    world_id: str
    theme_name: str
    prompt: str
    assets: dict[str, str]
    theme_visuals: dict[str, Any] = field(default_factory=dict)
    layout_archetype: str = "winding_hollow_village"
    terrain_profile: dict[str, Any] = field(default_factory=dict)
    water_plane: dict[str, Any] = field(default_factory=dict)
    asset_heights_m: dict[str, float] = field(default_factory=dict)
    quest_waypoints: list[list[float]] = field(default_factory=list)
    theme_dialogues: dict[str, Any] = field(default_factory=dict)
    seed: int = 42

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def role_height(self, role: str) -> float:
        return float(self.asset_heights_m.get(role, DEFAULT_ASSET_HEIGHTS_M.get(role, 1.0)))


def verify_zero_obb_collisions(scene_data: dict[str, Any], world_dir: str) -> dict[str, Any]:
    """Verify & enforce zero 2D OBB collisions across buildings, plaza props, and NPCs using spatial_solver."""
    building_boxes: list[tuple[str, float, float, float, float, float]] = []
    for b in scene_data.get("buildings", []):
        cx, cy = float(b["center_xy"][0]), float(b["center_xy"][1])
        fp = b.get("obb_footprint_m") or b.get("footprint_m") or [6.0, 6.0]
        # 0.95× 實尺碰撞盒（舊版為 0.72× 估計占地）
        w, d = float(fp[0]) * 0.95, float(fp[1]) * 0.95
        yaw = float(b.get("yaw_rad", 0.0))
        hx, hz = _rotated_extents_xz(w, d, yaw)
        building_boxes.append((b["lot_id"], cx, cy, hx, hz))

    nudged: list[dict[str, Any]] = []
    def _all_props() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for key in ("plaza_props", "street_lamps", "barrels", "fences", "boulders"):
            out.extend(scene_data.get(key, []))
        return out

    def _half(p: dict[str, Any]) -> tuple[float, float]:
        fp = p.get("footprint_m") or [1.2, 1.2]
        return max(0.3, float(fp[0]) * 0.475), max(0.3, float(fp[1]) * 0.475)

    # Check & nudge every prop against buildings (real GLB footprint, 0.95x)
    for p in _all_props():
        px, py = float(p["x"]), float(p["y"])
        phx, phz = _half(p)
        for bid, bx, by, bhx, bhz in building_boxes:
            sd = _box_signed_distance_xz(px, py, phx, phz, bx, by, bhx, bhz)
            if sd < 0.0:
                ang = math.atan2(py - by, px - bx) if (px != bx or py != by) else 0.0
                shift = (abs(sd) + 0.8) * 1.5
                p["x"] = round(px + math.cos(ang) * shift, 3)
                p["y"] = round(py + math.sin(ang) * shift, 3)
                nudged.append({"item": p.get("prop_id") or p.get("lamp_id") or p.get("barrel_id") or p.get("fence_id") or p.get("boulder_id"), "vs": bid, "shift_m": round(shift, 3)})
                px, py = p["x"], p["y"]

    # Check & nudge NPC initial waypoints against buildings and plaza props
    prop_boxes = [
        (p.get("prop_id") or p.get("lamp_id") or p.get("barrel_id") or p.get("fence_id") or p.get("boulder_id") or "prop",
         float(p["x"]), float(p["y"]), *_half(p))
        for p in _all_props()
    ]
    all_static = building_boxes + prop_boxes
    for npc in scene_data.get("npcs", []):
        for wp in npc.get("waypoints", []):
            nx, ny = float(wp["x"]), float(wp["y"])
            for _pass in range(3):
                moved = False
                for oid, ox, oy, ohx, ohz in all_static:
                    sd = _box_signed_distance_xz(nx, ny, 0.45, 0.45, ox, oy, ohx, ohz)
                    if sd < 0.0:
                        dx_p = (0.45 + ohx) - abs(nx - ox)
                        dz_p = (0.45 + ohz) - abs(ny - oy)
                        if dx_p <= dz_p:
                            nx = round(ox + (0.45 + ohx + 0.6) * (1.0 if nx >= ox else -1.0), 3)
                        else:
                            ny = round(oy + (0.45 + ohz + 0.6) * (1.0 if ny >= oy else -1.0), 3)
                        wp["x"], wp["y"] = nx, ny
                        nudged.append({"item": npc.get("npc_id"), "vs": oid, "shift_m": round(min(dx_p, dz_p) + 0.6, 3)})
                        moved = True
                if not moved:
                    break

    # Final OBB collision count check
    remaining = 0
    for npc in scene_data.get("npcs", []):
        for wp in npc.get("waypoints", []):
            for _oid, ox, oy, ohx, ohz in all_static:
                if _box_signed_distance_xz(float(wp["x"]), float(wp["y"]), 0.4, 0.4, ox, oy, ohx, ohz) < -0.05:
                    remaining += 1

    prop_vs_building = 0
    for p in _all_props():
        phx, phz = _half(p)
        for _bid, bx, by, bhx, bhz in building_boxes:
            if _box_signed_distance_xz(float(p["x"]), float(p["y"]), phx, phz, bx, by, bhx, bhz) < -0.05:
                prop_vs_building += 1
    remaining += prop_vs_building
    report = {
        "ok": remaining == 0,
        "prop_vs_building_overlaps": prop_vs_building,
        "collision_box_scale": 0.95,
        "nudged_count": len(nudged),
        "nudged": nudged,
        "remaining_collisions": remaining,
    }
    with open(os.path.join(world_dir, "spatial_obb_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    return report


def _generate_archetype_layout(spec: WorldThemeSpec, plaza_z: float) -> dict[str, Any]:
    """Generate distinct spatial topology (cottages, tower, stalls, props, ruins, trees, waypoints) per archetype."""
    arch = spec.layout_archetype or "winding_hollow_village"
    h_cot = spec.role_height("cottage")
    h_twr = spec.role_height("landmark_tower")
    h_stl = spec.role_height("stall")
    h_fnt = spec.role_height("fountain")
    h_lmp = spec.role_height("lamp")
    h_fnc = spec.role_height("fence")
    h_bld = spec.role_height("boulder")
    h_brl = spec.role_height("barrel")
    h_arc = spec.role_height("arch")
    h_chs = spec.role_height("chest")
    h_sgn = spec.role_height("signpost")

    if arch == "tiered_harbor_promenade":
        # Harbor quay along X=-28..28, Z=-36..14; stepped upper clocktower terrace at Z <= -24 (+1.2m)
        cot_specs = [
            ("harbor_warehouse_w1", "West Quay Warehouse", -19.0, -10.0, 1.57, h_cot * 0.96, "#efe5d8", False, plaza_z),
            ("harbor_chandlery_w2", "Gearwright Chandlery", -19.0, 2.0, 1.57, h_cot * 0.94, "#e6dcd0", True, plaza_z),
            ("harbor_inn_e1", "Brass Anchor Tavern", 19.0, -10.0, -1.57, h_cot * 1.02, "#f2e2ce", True, plaza_z),
            ("harbor_foundry_e2", "Steam Boiler Foundry", 19.0, 2.0, -1.57, h_cot * 1.04, "#ddd4c8", False, plaza_z),
            ("harbor_customs_nw", "Customs House NW", -14.0, -24.0, 0.0, h_cot * 1.06, "#ead9c8", False, plaza_z + 0.8),
            ("harbor_guild_ne", "Clockwork Guild Hall", 14.0, -24.0, 0.0, h_cot * 1.08, "#f5e3cf", True, plaza_z + 0.8),
            ("harbor_dockhouse_sw", "South Pier Office", -22.0, 12.0, 0.78, h_cot * 0.92, "#e0d6c8", False, plaza_z),
            ("harbor_lighthouse_se", "Drydock Watchhouse", 22.0, 12.0, -0.78, h_cot * 0.95, "#eae0d2", False, plaza_z),
            ("harbor_terrace_w", "Upper Terrace Manor W", -26.0, -20.0, 1.57, h_cot * 1.0, "#e2d4c2", False, plaza_z + 0.8),
            ("harbor_terrace_e", "Upper Terrace Manor E", 26.0, -20.0, -1.57, h_cot * 1.0, "#e8dac8", False, plaza_z + 0.8),
        ]
        tower_spec = ("landmark_tower", f"{spec.theme_name} Clocktower", 0.0, -34.0, 0.0, h_twr, plaza_z + 1.2)
        stall_specs = [
            ("harbor_stall_1", "Pier Stall W1", -9.0, -4.0),
            ("harbor_stall_2", "Pier Stall E1", 9.0, -4.0),
            ("harbor_stall_3", "Pier Stall W2", -9.0, 6.0),
            ("harbor_stall_4", "Pier Stall E2", 9.0, 6.0),
        ]
        fountain_xy = (0.0, -12.0, plaza_z)
        ruins_xy = (33.0, -14.0, plaza_z)
        waypoints = [[0.0, -10.0], [-11.0, 2.0], [0.0, 12.0], [11.0, 2.0], [0.0, 24.0], [26.0, 14.0], [-26.0, 6.0], [0.0, 0.0]]
        tree_skip = lambda tx, tz: (-28.0 <= tx <= 28.0 and -38.0 <= tz <= 18.0)

    elif arch == "spiral_canopy_terraces":
        # Golden-angle spiral terraces radiating from central sanctum (0, 0)
        cot_specs = []
        angles = [0.4, 1.35, 2.3, 3.25, 4.2, 5.15, 0.9, 1.85, 2.8, 3.75]
        radii = [16.5, 19.5, 22.5, 25.5, 28.5, 20.5, 24.0, 27.0, 31.0, 34.0]
        for idx, (ang, rad) in enumerate(zip(angles, radii)):
            tx, tz = round(math.cos(ang) * rad, 2), round(math.sin(ang) * rad, 2)
            tier_z = plaza_z + (0.35 * (idx % 3))
            cot_specs.append((
                f"grove_sanctum_{idx}",
                f"Canopy Terrace {idx + 1}",
                tx,
                tz,
                round(math.atan2(-tx, -tz), 4),
                h_cot * (0.94 + 0.03 * (idx % 4)),
                "#e6f6ee" if idx % 2 == 0 else "#dcf2ea",
                idx in (1, 5),
                tier_z,
            ))
        tower_spec = ("landmark_tower", f"{spec.theme_name} Moonspire", 0.0, -14.0, 0.0, h_twr, plaza_z + 0.6)
        stall_specs = [
            ("grove_stall_n", "Elixir Shrine N", -6.5, -6.5),
            ("grove_stall_e", "Crystal Loom E", 7.5, -3.0),
            ("grove_stall_s", "Starlight Stall S", 4.5, 7.5),
            ("grove_stall_w", "Botanist Booth W", -7.5, 4.5),
        ]
        fountain_xy = (0.0, 2.5, plaza_z)
        ruins_xy = (29.0, 12.0, plaza_z)
        waypoints = [[0.0, -2.0], [10.0, -8.0], [14.0, 6.0], [0.0, 14.0], [-14.0, 8.0], [-12.0, -10.0], [22.0, -10.0], [0.0, 0.0]]
        tree_skip = lambda tx, tz: (tx * tx + tz * tz < 15.0 ** 2)

    elif arch == "canyon_lava_citadel":
        # Twin obsidian fortress ridges flanking central basalt causeway, north citadel on +1.8m plateau
        cot_specs = [
            ("forge_ridge_w1", "West Basalt Bastion 1", -17.5, -14.0, 1.57, h_cot * 1.0, "#3a3538", False, plaza_z + 0.6),
            ("forge_ridge_w2", "West Smelter Hall", -17.5, -2.0, 1.57, h_cot * 1.04, "#453b3b", True, plaza_z + 0.6),
            ("forge_ridge_w3", "West Obsidian Armory", -17.5, 10.0, 1.57, h_cot * 0.98, "#3e373a", False, plaza_z + 0.6),
            ("forge_ridge_e1", "East Basalt Bastion 1", 17.5, -14.0, -1.57, h_cot * 1.0, "#3a3538", False, plaza_z + 0.6),
            ("forge_ridge_e2", "East Runeforge Guild", 17.5, -2.0, -1.57, h_cot * 1.06, "#483a38", True, plaza_z + 0.6),
            ("forge_ridge_e3", "East Slag Depot", 17.5, 10.0, -1.57, h_cot * 0.96, "#3c3436", False, plaza_z + 0.6),
            ("forge_citadel_nw", "Citadel Guardhouse NW", -11.5, -26.0, 0.4, h_cot * 1.08, "#4a3836", False, plaza_z + 1.2),
            ("forge_citadel_ne", "Citadel Guardhouse NE", 11.5, -26.0, -0.4, h_cot * 1.08, "#4a3836", False, plaza_z + 1.2),
            ("forge_south_w", "South Causeway Gate W", -11.0, 18.0, 0.0, h_cot * 0.95, "#3b3536", False, plaza_z),
            ("forge_south_e", "South Causeway Gate E", 11.0, 18.0, 0.0, h_cot * 0.95, "#3b3536", False, plaza_z),
        ]
        tower_spec = ("landmark_tower", f"{spec.theme_name} Dragon Citadel", 0.0, -34.0, 0.0, h_twr, plaza_z + 1.8)
        stall_specs = [
            ("forge_anvil_nw", "Anvil Stall NW", -6.8, -8.5),
            ("forge_anvil_ne", "Anvil Stall NE", 6.8, -8.5),
            ("forge_anvil_sw", "Quench Stall SW", -6.8, 7.5),
            ("forge_anvil_se", "Ember Stall SE", 6.8, 7.5),
        ]
        fountain_xy = (0.0, 0.0, plaza_z)
        ruins_xy = (31.0, -4.0, plaza_z)
        waypoints = [[0.0, -12.0], [0.0, 12.0], [12.0, 14.0], [12.0, -12.0], [0.0, 26.0], [-12.0, 10.0], [-28.0, 2.0], [0.0, 0.0]]
        tree_skip = lambda tx, tz: (-24.0 <= tx <= 24.0 and -38.0 <= tz <= 24.0)

    elif arch == "archipelago_causeway_lagoon":
        # 4 distinct lagoon islands connected by causeways
        cot_specs = [
            # Center Plaza Isle
            ("isle_center_nw", "Plaza Pearl Villa NW", -9.5, -9.5, 0.78, h_cot * 0.96, "#e8f8fb", False, plaza_z + 0.35),
            ("isle_center_ne", "Plaza Coral Guild NE", 9.5, -9.5, -0.78, h_cot * 1.02, "#e0f4fa", True, plaza_z + 0.35),
            # North Temple Isle (0, -28)
            ("isle_north_w", "Temple Cloister W", -9.0, -27.0, 1.57, h_cot * 1.0, "#eef9fc", False, plaza_z + 0.5),
            ("isle_north_e", "Temple Cloister E", 9.0, -27.0, -1.57, h_cot * 1.0, "#eef9fc", True, plaza_z + 0.5),
            # West Pearl Isle (-26, 4)
            ("isle_west_1", "Pearl Harbour House", -26.0, -3.5, 0.0, h_cot * 0.95, "#e2f5f8", False, plaza_z + 0.35),
            ("isle_west_2", "Tidecaller Cottage", -26.0, 10.5, 3.14, h_cot * 0.98, "#dcf1f5", False, plaza_z + 0.35),
            ("isle_west_3", "Shellsmith Lodge", -33.0, 3.5, 1.57, h_cot * 0.94, "#e6f7fa", False, plaza_z + 0.35),
            # East Reef Isle (26, -4)
            ("isle_east_1", "Reef Observatory W", 25.0, -11.0, 0.0, h_cot * 0.96, "#e4f6f9", False, plaza_z + 0.35),
            ("isle_east_2", "Trident Hall E", 25.0, 4.0, 3.14, h_cot * 1.0, "#dff2f7", False, plaza_z + 0.35),
            ("isle_east_3", "Lagoon Boathouse", 33.0, -3.5, -1.57, h_cot * 0.94, "#e8f8fc", False, plaza_z + 0.35),
        ]
        tower_spec = ("landmark_tower", f"{spec.theme_name} Trident Spire", 0.0, -36.0, 0.0, h_twr, plaza_z + 0.6)
        stall_specs = [
            ("lagoon_stall_1", "Conch Bazaar W", -6.0, 4.0),
            ("lagoon_stall_2", "Conch Bazaar E", 6.0, 4.0),
            ("lagoon_stall_3", "West Isle Kiosk", -20.0, 3.5),
            ("lagoon_stall_4", "East Isle Kiosk", 20.0, -3.5),
        ]
        fountain_xy = (0.0, 0.0, plaza_z + 0.35)
        ruins_xy = (29.0, 10.0, plaza_z + 0.35)
        waypoints = [[0.0, 0.0], [0.0, 22.0], [18.0, 8.0], [26.0, -8.0], [0.0, -10.0], [-22.0, -4.0], [-28.0, 4.0], [0.0, 0.0]]
        tree_skip = lambda tx, tz: (tx * tx + tz * tz < 14.0 ** 2) or ((tx + 26.0) ** 2 + (tz - 4.0) ** 2 < 10.0 ** 2) or ((tx - 26.0) ** 2 + (tz + 4.0) ** 2 < 10.0 ** 2)

    elif arch == "mesa_switchback_mining_town":
        # 兩層紅岩台地：下層主街（z 4..16）、之字形坡道、上層台地（z -18..-30, +1.2 m）、東側礦坑遺跡
        cot_specs = [
            ("mesa_main_w1", "Gilded Spur Saloon", -13.0, 14.0, 1.57, h_cot * 1.02, "#f1dcc4", True, plaza_z),
            ("mesa_main_w2", "Assay Office", -13.0, 3.0, 1.57, h_cot * 0.96, "#ead3b8", False, plaza_z),
            ("mesa_main_e1", "Livery Stable", 13.0, 14.0, -1.57, h_cot * 1.0, "#e6cfb2", False, plaza_z),
            ("mesa_main_e2", "Copperbluff Bank", 13.0, 3.0, -1.57, h_cot * 1.04, "#f0dac0", True, plaza_z),
            ("mesa_mid_w", "Blacksmith Shed", -24.0, -6.0, 0.9, h_cot * 0.94, "#dcc3a6", False, plaza_z + 0.6),
            ("mesa_mid_e", "Boarding House", 24.0, -8.0, -0.9, h_cot * 0.98, "#e8d0b4", False, plaza_z + 0.6),
            ("mesa_top_w1", "Prospector Bunkhouse", -18.0, -22.0, 0.3, h_cot * 0.95, "#e2c9ab", False, plaza_z + 1.2),
            ("mesa_top_w2", "Powder Magazine", -6.0, -28.0, 0.0, h_cot * 0.92, "#d8bea0", False, plaza_z + 1.2),
            ("mesa_top_e1", "Claims Office", 8.0, -24.0, -0.2, h_cot * 1.0, "#ecd5ba", True, plaza_z + 1.2),
            ("mesa_top_e2", "Ore Crusher Mill", 20.0, -30.0, -0.5, h_cot * 1.06, "#dec5a8", False, plaza_z + 1.2),
        ]
        tower_spec = ("landmark_tower", f"{spec.theme_name} Headframe", -28.0, -34.0, 0.35, h_twr, plaza_z + 1.2)
        stall_specs = [
            ("mesa_stall_1", "Dry Goods Stall", -5.0, 9.0),
            ("mesa_stall_2", "Feed Stall", 5.0, 9.0),
            ("mesa_stall_3", "Tool Stall", -5.0, -1.0),
            ("mesa_stall_4", "Pan & Sluice Stall", 5.0, -1.0),
        ]
        fountain_xy = (0.0, 4.0, plaza_z)
        ruins_xy = (36.0, -18.0, plaza_z + 0.6)
        waypoints = [[-34.0, 20.0], [0.0, 20.0], [-6.0, 4.0], [8.0, -10.0], [-10.0, -16.0], [2.0, -34.0], [22.0, -18.0]]
        tree_skip = lambda tx, tz: (-30.0 <= tx <= 30.0 and -36.0 <= tz <= 22.0)

    else:
        # winding_hollow_village: S-curve cobblestone hollow
        cot_specs = [
            ("hollow_curve_w1", "Hollow Apothecary", -13.0, -11.0, 1.2, h_cot * 0.98, "#f3e5d8", True, plaza_z),
            ("hollow_curve_e1", "Pumpkin Bakery", 11.5, -16.5, -1.3, h_cot * 1.0, "#f8eadc", False, plaza_z),
            ("hollow_curve_nw", "Moonlit Coven Hall", -10.5, -24.0, 1.57, h_cot * 1.06, "#eadad2", True, plaza_z + 0.3),
            ("hollow_curve_ne", "Candlemaker Cottage", 12.5, -26.0, -1.57, h_cot * 0.96, "#f2e2d4", False, plaza_z + 0.3),
            ("hollow_west_1", "Bramble House W", -19.5, 4.0, 0.4, h_cot * 0.95, "#e9ddd3", False, plaza_z),
            ("hollow_west_2", "Lantern Keeper Shed", -27.5, -4.0, 0.8, h_cot * 0.94, "#eee2d6", False, plaza_z),
            ("hollow_south_w", "South Hollow Barn", -12.0, 13.5, 2.7, h_cot * 1.0, "#f5e7da", False, plaza_z),
            ("hollow_south_e", "Harvest Barn E", 13.5, 11.5, -2.5, h_cot * 0.98, "#ede0d4", False, plaza_z),
            ("hollow_east_1", "Owlery Cottage", 19.5, -4.0, -0.5, h_cot * 0.97, "#f0e3d7", False, plaza_z),
            ("hollow_east_2", "East Hollow Gatehouse", 24.5, 12.0, -2.9, h_cot * 1.02, "#e7d8cc", False, plaza_z),
        ]
        tower_spec = ("landmark_tower", f"{spec.theme_name} Witch Manor", -4.0, -31.0, 0.15, h_twr, plaza_z + 0.4)
        stall_specs = [
            ("hollow_stall_nw", "Potion Cart NW", -7.0, -4.8),
            ("hollow_stall_ne", "Pumpkin Cart NE", 7.2, -6.5),
            ("hollow_stall_sw", "Charm Booth SW", -7.5, 5.5),
            ("hollow_stall_se", "Talisman Booth SE", 7.5, 5.0),
        ]
        fountain_xy = (0.0, 0.0, plaza_z)
        ruins_xy = (31.5, 4.0, plaza_z)
        waypoints = [[0.0, -4.0], [-10.0, 8.0], [-4.0, 24.0], [10.0, 14.0], [14.0, -4.0], [28.0, -4.0], [-28.0, 2.0], [0.0, 0.0]]
        tree_skip = lambda tx, tz: (-32.0 <= tx <= 32.0 and -36.0 <= tz <= 20.0)

    return {
        "archetype": arch,
        "cot_specs": cot_specs,
        "tower_spec": tower_spec,
        "stall_specs": stall_specs,
        "fountain_xy": fountain_xy,
        "ruins_xy": ruins_xy,
        "waypoints": spec.quest_waypoints if spec.quest_waypoints else waypoints,
        "tree_skip": tree_skip,
        "heights": {
            "fountain": h_fnt,
            "stall": h_stl,
            "lamp": h_lmp,
            "fence": h_fnc,
            "boulder": h_bld,
            "barrel": h_brl,
            "arch": h_arc,
            "chest": h_chs,
            "signpost": h_sgn,
            "table": spec.role_height("table"),
            "shelf": spec.role_height("shelf"),
            "tree_primary": spec.role_height("tree_primary"),
            "tree_secondary": spec.role_height("tree_secondary"),
            "hero_player": spec.role_height("hero_player"),
            "hero_npc": spec.role_height("hero_npc"),
        },
    }
ROLE_SUBSTITUTES: dict[str, tuple[str, ...]] = {
    "tree_primary": ("tree_secondary",),
    "tree_secondary": ("tree_primary",),
    "cottage": ("stall", "landmark_tower"),
    "stall": ("cottage",),
    "landmark_tower": ("cottage",),
    "fence": ("boulder",),
    "boulder": ("barrel",),
    "table": ("shelf", "chest"),
    "shelf": ("table",),
    "chest": ("barrel", "table"),
    # 木桶是任務道具（打破拿鑰匙）：缺件時以寶箱／桌子外形替代，世界不中止（v26 第一次大考缺木桶 → FileNotFoundError）
    "barrel": ("chest", "table", "shelf"),
    "signpost": ("lamp", "fence"),
    "lamp": ("signpost",),
    "arch": ("fence",),
    "fountain": ("boulder",),
    "tool_1": ("tool_2", "tool_3"),
    "tool_2": ("tool_1", "tool_3"),
    "tool_3": ("tool_1", "tool_2"),
    "hero_npc": ("hero_player",),
    "hero_player": ("hero_npc",),
}


# 道具最大水平占地（m）：按高度等比放大後若超過，降低 target_height_m（VLM 實審抓到巨岩、巨型噴泉）
# 建物比一般道具高大：第三人稱相機在 6.8 m 後方，若路線只離牆 2.2 m，畫面一半會被牆面占滿
# （v25 大考：女巫南瓜攤、精靈林地都被 VLM 判為 camera clipping／absurd scale）。
BUILDING_CLEARANCE_M = 3.4
# 屋頂淡出半徑要依實際占地算；寫死 8.5 m 時，占地 11 m 以上的建物根本走不到觸發點（珊瑚主題 roofFade=False）。
ENTERABLE_TRIGGER_MARGIN_M = 2.2

# 水域盆地（three.js / 障礙格座標）：依原型給候選，離路線、建物、道具、遺跡 8 m 內者跳過，
# 被採用的盆地加入障礙格，樹木／NPC／道具都不會落水。地形在盆地內下凹，水面＝pz + water_plane.y。
TREE_CAMERA_MARGIN_M = 8.5  # 相機臂 6.8 m + 1.7 m 餘裕
WATER_BASIN_MARGIN_M = 8.0
WATER_BASIN_DEPTH_M = 1.6
WATER_BASIN_CANDIDATES: dict[str, list[list[dict[str, float | str]]]] = {
    "tiered_harbor_promenade": [[{"kind": "rect", "x0": -78.0, "x1": 78.0, "z0": 40.0, "z1": 82.0}],
                                [{"kind": "rect", "x0": -78.0, "x1": 78.0, "z0": -82.0, "z1": -46.0}]],
    "spiral_canopy_terraces": [[{"kind": "circle", "x": -48.0, "z": 46.0, "r": 13.0}],
                               [{"kind": "circle", "x": 48.0, "z": -46.0, "r": 13.0}],
                               [{"kind": "circle", "x": 50.0, "z": 44.0, "r": 12.0}]],
    "canyon_lava_citadel": [[{"kind": "rect", "x0": -88.0, "x1": 88.0, "z0": -60.0, "z1": -46.0}],
                            [{"kind": "rect", "x0": -88.0, "x1": 88.0, "z0": 44.0, "z1": 58.0}]],
    "archipelago_causeway_lagoon": [[{"kind": "rect", "x0": -82.0, "x1": 82.0, "z0": 40.0, "z1": 80.0},
                                     {"kind": "rect", "x0": -82.0, "x1": 82.0, "z0": -80.0, "z1": -46.0}],
                                    [{"kind": "rect", "x0": -82.0, "x1": 82.0, "z0": 40.0, "z1": 80.0}]],
    "mesa_switchback_mining_town": [[{"kind": "circle", "x": 50.0, "z": 42.0, "r": 11.0}],
                                    [{"kind": "circle", "x": -50.0, "z": -42.0, "r": 11.0}]],
}
WATER_BASIN_FALLBACK = [[{"kind": "circle", "x": 52.0, "z": 46.0, "r": 11.0}], [{"kind": "circle", "x": -52.0, "z": -46.0, "r": 11.0}]]


def _dist_to_poly(pts: list[tuple[float, float]], x: float, z: float) -> float:
    """點到折線（線段）的最短距離。"""
    if not pts:
        return float("inf")
    if len(pts) == 1:
        return math.hypot(x - pts[0][0], z - pts[0][1])
    best = float("inf")
    for (ax, az), (bx, bz) in zip(pts, pts[1:]):
        vx, vz = bx - ax, bz - az
        L2 = vx * vx + vz * vz
        t = 0.0 if L2 < 1e-9 else max(0.0, min(1.0, ((x - ax) * vx + (z - az) * vz) / L2))
        best = min(best, math.hypot(x - (ax + t * vx), z - (az + t * vz)))
    return best


def _basin_dist(b: dict[str, Any], x: float, z: float) -> float:
    """點到盆地邊界的有號距離（內部為負）。"""
    if b["kind"] == "circle":
        return math.hypot(x - float(b["x"]), z - float(b["z"])) - float(b["r"])
    dx = max(float(b["x0"]) - x, 0.0, x - float(b["x1"]))
    dz = max(float(b["z0"]) - z, 0.0, z - float(b["z1"]))
    if dx == 0.0 and dz == 0.0:
        return -min(x - float(b["x0"]), float(b["x1"]) - x, z - float(b["z0"]), float(b["z1"]) - z)
    return math.hypot(dx, dz)


def choose_water_basins(archetype: str, keep_out: list[tuple[float, float, float]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """keep_out = [(x, z, radius)]；回傳 (採用的盆地, 嘗試紀錄)。"""
    tried: list[dict[str, Any]] = []
    for cand in WATER_BASIN_CANDIDATES.get(archetype, []) + WATER_BASIN_FALLBACK:
        clash = next(((x, z) for b in cand for (x, z, r) in keep_out if _basin_dist(b, x, z) < r + WATER_BASIN_MARGIN_M), None)
        if clash is None:
            return [dict(b) for b in cand], tried
        tried.append({"basins": cand, "clash_at": [round(clash[0], 1), round(clash[1], 1)]})
    return [], tried


ROLE_MAX_FOOTPRINT_M: dict[str, float] = {
    "fountain": 7.5, "lamp": 2.6, "fence": 4.5, "boulder": 3.2, "barrel": 1.3, "table": 2.4,
    "shelf": 2.6, "chest": 1.8, "signpost": 1.6, "arch": 6.5,
}


def _clamp_footprint(item: dict[str, Any], role: str) -> dict[str, Any] | None:
    cap = ROLE_MAX_FOOTPRINT_M.get(role)
    if not cap or not item.get("master_glb"):
        return None
    h = float(item["target_height_m"])
    fp = footprint_from_glb(item["master_glb"], h)
    if max(fp) <= cap:
        return None
    new_h = round(h * cap / max(fp), 3)
    item["target_height_m"] = new_h
    item["footprint_m"] = [round(fp[0] * new_h / h, 3), round(fp[1] * new_h / h, 3)]
    return {"role": role, "from_h": round(h, 3), "to_h": new_h, "footprint_was": [round(fp[0], 2), round(fp[1], 2)]}


def _along(route: list[tuple[float, float]], frac: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """折線上弧長比例 frac 處的點與單位切線。"""
    seg = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(route, route[1:])]
    total = sum(seg) or 1.0
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    for (a, b), L in zip(zip(route, route[1:]), seg):
        if acc + L >= target and L > 1e-9:
            t = (target - acc) / L
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        acc += L
    a, b = route[-2], route[-1]
    L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    return b, ((b[0] - a[0]) / L, (b[1] - a[1]) / L)


def _assemble_themed_scene(
    bp: dict[str, Any],
    spec: WorldThemeSpec,
    world_dir: str,
    published_root: str,
) -> dict[str, Any]:
    assets_dir = os.path.join(world_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)
    reg = bp["metric_registry"]
    s_min = float(reg["scale_tolerance"]["uniform_min"])
    s_max = float(reg["scale_tolerance"]["uniform_max"])
    plaza_z = float(bp["central_plaza"]["z_m"])

    manifest_entries: list[dict[str, Any]] = []

    def _copy_track(src_path: str, prefix: str) -> dict[str, str]:
        m_dst = os.path.join(assets_dir, f"{prefix}_master.glb")
        w_dst = os.path.join(assets_dir, f"{prefix}_web.glb")
        if os.path.abspath(src_path) != os.path.abspath(m_dst):
            shutil.copy2(src_path, m_dst)
        shutil.copy2(m_dst, w_dst)
        return {"master_glb": m_dst, "web_glb": w_dst}

    substitutions: list[dict[str, str]] = []

    def _require(role_key: str, prefix: str | None = None, subpath: str = "asset_master.glb") -> dict[str, Any]:
        aid = spec.assets[role_key]
        found = _find_published_asset(aid, published_root)
        if not found:
            # 同主題相近角色替代（記錄於 world_manifest.substitutions），全部找不到才失敗
            for alt_role in ROLE_SUBSTITUTES.get(role_key, ()):
                alt = spec.assets.get(alt_role)
                if alt and _find_published_asset(alt, published_root):
                    substitutions.append({"role": role_key, "missing": aid, "used": alt, "used_role": alt_role})
                    aid = alt
                    found = _find_published_asset(alt, published_root)
                    break
        if not found:
            raise FileNotFoundError(f"Theme '{spec.world_id}' asset '{aid}' (role={role_key}) not found in {published_root}")
        src_p = os.path.join(os.path.dirname(found["master_glb_path"]), subpath)
        if not os.path.isfile(src_p):
            src_p = found["master_glb_path"]
        key = prefix or aid
        tracks = _copy_track(src_p, key)
        has_tex = _has_base_color_texture(src_p)
        manifest_entries.append({
            "slot": key,
            "role": role_key,
            "asset_id": aid,
            "category": found["category"],
            "source": "published",
            "published_path": src_p,
            "web_glb": tracks["web_glb"],
            "has_base_color_texture": has_tex,
            "is_derivative": (subpath != "asset_master.glb" and "fractured" in subpath),
            "is_cube_placeholder": False,
        })
        return {**found, **tracks}

    # Resolve all 20 themed assets
    fountain = _require("fountain")
    stall = _require("stall")
    lamp = _require("lamp")
    cottage = _require("cottage")
    tower = _require("landmark_tower")
    tree1 = _require("tree_primary")
    tree2 = _require("tree_secondary")
    fence = _require("fence")
    boulder = _require("boulder")
    barrel = _require("barrel")
    # 木桶被替代時，替代資產沒有可破碎版本：即時產生（任務「打破木桶拿鑰匙」不能因缺件中止）
    b_src = barrel.get("master_glb_path") or ""
    if b_src and os.path.isfile(b_src) and not os.path.isfile(os.path.join(os.path.dirname(b_src), "destructible", "fractured.glb")):
        from ..asset_factory.physics_variants import generate_destructible_pair

        generate_destructible_pair(b_src, os.path.join(os.path.dirname(b_src), "destructible"), pieces=8)
    barrel_frac = _require("barrel", prefix=f"{spec.assets['barrel']}_fractured", subpath="destructible/fractured.glb")
    table = _require("table")
    shelf = _require("shelf")
    arch = _require("arch")
    chest = _require("chest")
    signpost = _require("signpost")
    tool1 = _require("tool_1")
    tool2 = _require("tool_2")
    tool3 = _require("tool_3")
    hero_player = _require("hero_player", prefix=f"npc_{spec.assets['hero_player']}")
    hero_npc = _require("hero_npc", prefix=f"npc_{spec.assets['hero_npc']}")

    def _pt(tx: float, tz: float) -> tuple[float, float]:
        return (tx, -tz)

    layout = _generate_archetype_layout(spec, plaza_z)
    h_map = layout["heights"]
    # 替代資產沿用「它原本角色」的高度（3A 第 2 輪：仙人掌補白楊樹的位，被放大到 8 m）
    for sub in substitutions:
        if sub["role"] in h_map and sub["used_role"] in h_map:
            h_map[sub["role"]] = h_map[sub["used_role"]]
    buildings: list[dict[str, Any]] = []
    for cid, crole, tx, tz, yaw, h_m, tint, enterable, z_pad in layout["cot_specs"]:
        ax, ay = _pt(tx, tz)
        buildings.append({
            "lot_id": cid,
            "role": crole,
            "query": spec.assets["cottage"],
            "center_xy": [ax, ay],
            "yaw_rad": round(yaw, 4),
            "footprint_m": [8.5, 8.5],
            "z_pad_m": round(z_pad, 3),
            "scale": 1.0,
            "target_height_m": round(h_m, 3),
            "tint_hex": tint,
            "enterable": enterable,
            "interior_radius_m": 8.5 if enterable else 0.0,
            "interior_props": (
                [
                    {"asset_key": "table", "x": ax - 0.8, "y": ay + 0.5, "z": round(z_pad, 3), "yaw_rad": 0.2, "scale": 1.0, "target_height_m": h_map["table"], **table},
                    {"asset_key": "shelf", "x": ax + 1.2, "y": ay + 1.5, "z": round(z_pad, 3), "yaw_rad": -1.57, "scale": 1.0, "target_height_m": h_map["shelf"], **shelf},
                    {"asset_key": "chest", "x": ax - 1.2, "y": ay - 1.2, "z": round(z_pad, 3), "yaw_rad": 0.6, "scale": 1.0, "target_height_m": h_map["chest"], **chest},
                ]
                if enterable else []
            ),
            **cottage,
        })

    tid, trole, ttx, ttz, tyaw, th_m, tz_pad = layout["tower_spec"]
    tw_x, tw_y = _pt(ttx, ttz)
    buildings.append({
        "lot_id": tid,
        "role": trole,
        "query": spec.assets["landmark_tower"],
        "center_xy": [tw_x, tw_y],
        "yaw_rad": round(tyaw, 4),
        "footprint_m": [10.0, 10.0],
        "z_pad_m": round(tz_pad, 3),
        "scale": 1.0,
        "target_height_m": round(th_m, 3),
        "tint_hex": "#ffffff",
        "enterable": True,
        "interior_radius_m": 11.5,
        "interior_props": [],
        **tower,
    })

    for sid, srole, tx, tz in layout["stall_specs"]:
        ax, ay = _pt(tx, tz)
        buildings.append({
            "lot_id": sid,
            "role": srole,
            "query": spec.assets["stall"],
            "center_xy": [ax, ay],
            "yaw_rad": round(math.atan2(-tx, -tz), 4),
            "footprint_m": [4.5, 4.0],
            "z_pad_m": plaza_z,
            "scale": 1.0,
            "target_height_m": h_map["stall"],
            "tint_hex": "#ffffff",
            "enterable": False,
            **stall,
        })

    fx, fz, f_pad = layout["fountain_xy"]
    f_ax, f_ay = _pt(fx, fz)
    tw_t = (ttx, ttz)
    ruins_center_x, ruins_center_z, ruins_pad = layout["ruins_xy"]

    # ---------------- 障礙格（真實 GLB 占地 × 目標高度）
    def _fp(asset: dict[str, Any], h: float) -> tuple[float, float]:
        return footprint_from_glb(asset.get("master_glb"), h)

    pts_all = [(float(b["center_xy"][0]), -float(b["center_xy"][1])) for b in buildings]
    pts_all += [(fx, fz), (ruins_center_x, ruins_center_z)] + [tuple(w) for w in layout["waypoints"]]
    span_pad = 30.0
    bounds = (min(p[0] for p in pts_all) - span_pad, min(p[1] for p in pts_all) - span_pad,
              max(p[0] for p in pts_all) + span_pad, max(p[1] for p in pts_all) + span_pad)
    grid = ObstacleGrid(bounds)
    obstacle_log: list[dict[str, Any]] = []

    def _block(name: str, tx: float, tz: float, fp: tuple[float, float], yaw: float, inflate: float = DEFAULT_CLEARANCE_M) -> None:
        grid.add_box(tx, tz, fp[0], fp[1], yaw, inflate)
        obstacle_log.append({"id": name, "x": round(tx, 2), "z": round(tz, 2), "footprint_m": [round(fp[0], 2), round(fp[1], 2)]})

    for b_ in buildings:
        fp = _fp(b_, float(b_["target_height_m"]))
        b_["obb_footprint_m"] = [round(fp[0], 3), round(fp[1], 3)]
        if b_.get("enterable"):
            b_["interior_radius_m"] = round(max(float(b_.get("interior_radius_m") or 0.0),
                                                max(fp) / 2.0 + BUILDING_CLEARANCE_M + ENTERABLE_TRIGGER_MARGIN_M), 3)
        _block(b_["lot_id"], float(b_["center_xy"][0]), -float(b_["center_xy"][1]), fp, float(b_["yaw_rad"]),
               inflate=BUILDING_CLEARANCE_M)

    plaza_props = [
        {"prop_id": "plaza_fountain", "asset_key": "fountain", "x": f_ax, "y": f_ay, "z": f_pad, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": h_map["fountain"], **fountain},
        {"prop_id": "tower_courtyard_shelf", "asset_key": "shelf", "x": tw_x - 3.2, "y": tw_y - 5.5, "z": tz_pad, "yaw_rad": 0.4, "scale": 1.0, "target_height_m": h_map["shelf"], **shelf},
        {"prop_id": "tower_courtyard_table", "asset_key": "table", "x": tw_x + 3.0, "y": tw_y - 5.8, "z": tz_pad, "yaw_rad": -0.3, "scale": 1.0, "target_height_m": h_map["table"], **table},
        {"prop_id": "tower_courtyard_chest", "asset_key": "chest", "x": tw_x - 2.8, "y": tw_y - 7.5, "z": tz_pad, "yaw_rad": 0.8, "scale": 1.0, "target_height_m": h_map["chest"], **chest},
    ]
    f_fp = _fp(fountain, h_map["fountain"])
    t_off = max(f_fp) / 2.0 + 3.2
    plaza_props += [
        {"prop_id": "plaza_table_w", "asset_key": "table", "x": f_ax - t_off, "y": f_ay, "z": f_pad, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": h_map["table"], **table},
        {"prop_id": "plaza_table_e", "asset_key": "table", "x": f_ax + t_off, "y": f_ay, "z": f_pad, "yaw_rad": 0.0, "scale": 1.0, "target_height_m": h_map["table"], **table},
    ]
    for p_ in plaza_props:
        fp = _fp(p_, float(p_["target_height_m"]))
        p_["footprint_m"] = [round(fp[0], 3), round(fp[1], 3)]
        _block(p_["prop_id"], float(p_["x"]), -float(p_["y"]), fp, float(p_["yaw_rad"]))

    ruins_arches = []
    for i, ang in enumerate([-1.15, -0.58, 0.0, 0.58, 1.15]):
        ax_t = ruins_center_x + math.cos(ang) * 6.0
        az_t = ruins_center_z + math.sin(ang) * 6.0
        ruins_arches.append({
            "arch_id": f"ruins_arch_{i}",
            "x": round(ax_t, 3),
            "y": round(-az_t, 3),
            "z": ruins_pad,
            "yaw_rad": round(math.atan2(ruins_center_x - ax_t, ruins_center_z - az_t), 4),
            "scale": 1.0,
            "target_height_m": h_map["arch"],
            **arch,
        })
        _block(f"ruins_arch_{i}", ax_t, az_t, _fp(arch, h_map["arch"]), ruins_arches[-1]["yaw_rad"], inflate=1.2)
    ruins_chest = {"chest_id": "ruins_chest", "x": ruins_center_x - 0.7, "y": -ruins_center_z, "z": ruins_pad, "yaw_rad": -1.57, "scale": 1.0, "target_height_m": h_map["chest"], **chest}
    _block("ruins_chest", ruins_center_x - 0.7, ruins_center_z, _fp(chest, h_map["chest"]), -1.57, inflate=1.2)
    ruins_portal = {"x": ruins_center_x + 2.7, "y": -ruins_center_z, "z": ruins_pad}

    # ---------------- 路線 P0：版面航點 → 遺跡入口；跨度不足時往反方向延伸
    raw_wps = [(float(w[0]), float(w[1])) for w in layout["waypoints"]]
    while len(raw_wps) > 2 and math.hypot(raw_wps[-1][0] - raw_wps[0][0], raw_wps[-1][1] - raw_wps[0][1]) < 1.0:
        raw_wps.pop()  # 原版面最後回到起點（通常是噴泉中心），去掉
    # 造訪一棟可進入建物（觸發屋頂淡出）：在每棟 enterable 建物四周找「A* 真的走得到」的點。
    # 可達性以遺跡入口（路線必經終點）為準：噴泉中心常被噴泉／桌子的膨脹區包成封閉小區，
    # 從那裡出發會誤判「全部走不到」（v25 女巫主題 roofFade=False）。
    reach_anchor = grid.nearest_free(ruins_center_x - 5.0, ruins_center_z)
    enterables = [b_ for b_ in buildings if b_.get("enterable")]

    def _find_visit(g: ObstacleGrid, near: tuple[float, float]) -> dict[str, Any]:
        info: dict[str, Any] = {"picked": None, "tried": []}
        order = sorted(enterables, key=lambda b_: math.hypot(float(b_["center_xy"][0]) - near[0], -float(b_["center_xy"][1]) - near[1]))
        for b_ in order:
            bx_, bz_ = float(b_["center_xy"][0]), -float(b_["center_xy"][1])
            limit = float(b_.get("interior_radius_m") or 6.0) - 1.0
            fp = b_.get("obb_footprint_m") or [6.0, 6.0]
            reach = max(fp) / 2.0 + BUILDING_CLEARANCE_M + 0.6
            if reach > limit:
                info["tried"].append({"lot": b_["lot_id"], "reason": f"reach {reach:.1f} > interior {limit:.1f}"})
                continue
            found = None
            for k in range(16):
                ang = k * math.tau / 16
                for rr in (reach, (reach + limit) / 2.0, limit):
                    cx_, cz_ = bx_ + math.cos(ang) * rr, bz_ + math.sin(ang) * rr
                    if g.is_free(cx_, cz_) and reach_anchor and g.astar(reach_anchor, (cx_, cz_)) is not None:
                        found = (cx_, cz_)
                        break
                if found:
                    break
            if found:
                info["picked"] = {"lot": b_["lot_id"], "point": [round(found[0], 2), round(found[1], 2)],
                                  "center": [bx_, bz_], "trigger_m": float(b_.get("interior_radius_m") or 6.0)}
                return info
            info["tried"].append({"lot": b_["lot_id"], "reason": "no reachable approach point"})
        return info

    def _insert_visit(wps: list[tuple[float, float]], pt: tuple[float, float]) -> None:
        ni = min(range(len(wps)), key=lambda i: math.hypot(wps[i][0] - pt[0], wps[i][1] - pt[1]))
        wps.insert(ni + 1, pt)

    visit_info = _find_visit(grid, raw_wps[len(raw_wps) // 2])
    if visit_info["picked"]:
        _insert_visit(raw_wps, tuple(visit_info["picked"]["point"]))
    raw_wps.append((ruins_center_x - 5.0, ruins_center_z))
    xs = [w[0] for w in raw_wps]
    if max(xs) - min(xs) < MIN_ROUTE_SPAN_M + 4.0:
        far_x = max(xs) - (MIN_ROUTE_SPAN_M + 6.0)
        raw_wps.insert(0, (far_x, raw_wps[0][1]))
    route0 = plan_route(grid, raw_wps)
    r0 = [tuple(p_) for p_ in route0["points"]]

    # ---------------- 沿路線生成道具（避開建物，與路線保持距離）
    placed: list[tuple[float, float, float]] = []

    def _dist_to_route(px: float, pz: float) -> float:
        # 量到「線段」而不是加密點（點距 6 m，只量點會讓道具貼在兩點之間的路線上）
        best = float("inf")
        for (ax_, az_), (bx2, bz2) in zip(r0, r0[1:]):
            vx, vz = bx2 - ax_, bz2 - az_
            L2 = vx * vx + vz * vz
            t_ = 0.0 if L2 < 1e-9 else max(0.0, min(1.0, ((px - ax_) * vx + (pz - az_) * vz) / L2))
            best = min(best, math.hypot(px - (ax_ + t_ * vx), pz - (az_ + t_ * vz)))
        return best if len(r0) > 1 else min((math.hypot(px - q[0], pz - q[1]) for q in r0), default=float("inf"))

    def _free_near_route(px: float, pz: float, radius: float, clear: float = DEFAULT_CLEARANCE_M) -> bool:
        if not grid.is_free(px, pz):
            return False
        if _dist_to_route(px, pz) < radius + clear:
            return False
        return all(math.hypot(px - q[0], pz - q[1]) >= radius + q[2] + 0.6 for q in placed)

    def _beside(frac: float, offset: float, side: float, radius: float, clear: float = DEFAULT_CLEARANCE_M) -> tuple[float, float, float] | None:
        (px, pz), (dx, dz) = _along(r0, frac)
        nx_, nz_ = -dz, dx
        for extra in (0.0, 1.5, 3.0, 4.5, 6.0):
            for sd in (side, -side):
                cx_, cz_ = px + nx_ * sd * (offset + extra), pz + nz_ * sd * (offset + extra)
                if _free_near_route(cx_, cz_, radius, clear):
                    placed.append((cx_, cz_, radius))
                    return cx_, cz_, math.atan2(dx, dz)
        return None

    def _prop_radius(asset: dict[str, Any], h: float) -> float:
        fp = _fp(asset, h)
        return 0.5 * math.hypot(fp[0], fp[1])

    street_lamps = []
    lamp_r = _prop_radius(lamp, h_map["lamp"])
    for i in range(10):
        hit = _beside(0.04 + 0.092 * i, lamp_r + BUILDING_CLEARANCE_M, 1.0 if i % 2 == 0 else -1.0, lamp_r, clear=BUILDING_CLEARANCE_M)
        if hit:
            lx, lz, yaw = hit
            street_lamps.append({"lamp_id": f"route_lamp_{i}", "x": round(lx, 3), "y": round(-lz, 3), "z": plaza_z, "yaw_rad": round(yaw, 4), "scale": 1.0, "target_height_m": h_map["lamp"], **lamp})

    for idx, frac in enumerate((0.12, 0.38, 0.62, 0.86)):
        hit = _beside(frac, 1.0, -1.0 if idx % 2 == 0 else 1.0, _prop_radius(signpost, h_map["signpost"]))
        if hit:
            sx_, sz_, yaw = hit
            plaza_props.append({"prop_id": f"signpost_{idx}", "asset_key": "signpost", "x": round(sx_, 3), "y": round(-sz_, 3), "z": plaza_z, "yaw_rad": round(yaw, 4), "scale": 1.0, "target_height_m": h_map["signpost"], **signpost})

    barrels = []
    brl_r = _prop_radius(barrel, h_map["barrel"])
    for k in range(3):
        hit = _beside(0.56 + 0.02 * k, 0.6 + 1.2 * k, 1.0, brl_r)
        if hit:
            bx_, bz_, _ = hit
            barrels.append({"barrel_id": f"woods_barrel_{k}", "x": round(bx_, 3), "y": round(-bz_, 3), "z": plaza_z, "yaw_rad": round(0.4 * k, 3), "scale": 1.0, "target_height_m": h_map["barrel"] * (1.0, 0.96, 1.03)[k], "has_key": k == 0, **barrel, "fractured_web_glb": barrel_frac["web_glb"]})
    hit = _beside(0.2, 0.8, -1.0, brl_r)
    if hit:
        barrels.append({"barrel_id": "plaza_barrel_0", "x": round(hit[0], 3), "y": round(-hit[1], 3), "z": plaza_z, "yaw_rad": 0.3, "scale": 1.0, "target_height_m": h_map["barrel"], "has_key": False, **barrel, "fractured_web_glb": barrel_frac["web_glb"]})

    fences = []
    fnc_r = _prop_radius(fence, h_map["fence"])
    for i, frac in enumerate((0.70, 0.74, 0.78, 0.82)):
        hit = _beside(frac, 1.2, 1.0, fnc_r)
        if hit:
            fx_, fz_, yaw = hit
            fences.append({"fence_id": f"fence_{i}", "x": round(fx_, 3), "y": round(-fz_, 3), "z": plaza_z, "yaw_rad": round(yaw + 1.5708, 4), "scale": 1.0, "target_height_m": h_map["fence"], **fence})

    boulders = []
    bld_r = _prop_radius(boulder, h_map["boulder"] * 1.18)
    for i, (frac, bh_m) in enumerate(((0.08, 1.0), (0.3, 1.18), (0.52, 1.09), (0.9, 0.92))):
        hit = _beside(frac, 3.5, -1.0 if i % 2 else 1.0, bld_r)
        if hit:
            boulders.append({"boulder_id": f"boulder_{i}", "x": round(hit[0], 3), "y": round(-hit[1], 3), "z": plaza_z, "yaw_rad": round(i * 1.1, 3), "scale": 1.0, "target_height_m": h_map["boulder"] * bh_m, **boulder})

    for grp in (street_lamps, barrels, fences, boulders):
        for it in grp:
            fp = _fp(it, float(it["target_height_m"]))
            it["footprint_m"] = [round(fp[0], 3), round(fp[1], 3)]
            _block(next(v for k, v in it.items() if k.endswith("_id")), float(it["x"]), -float(it["y"]), fp, float(it["yaw_rad"]), inflate=1.0)
    for p_ in plaza_props:
        if p_["prop_id"].startswith("signpost_"):
            fp = _fp(p_, float(p_["target_height_m"]))
            p_["footprint_m"] = [round(fp[0], 3), round(fp[1], 3)]
            _block(p_["prop_id"], float(p_["x"]), -float(p_["y"]), fp, float(p_["yaw_rad"]), inflate=1.0)

    # ---------------- 最終路線 P1（含全部道具障礙）
    route1 = plan_route(grid, raw_wps)
    route_pts = [tuple(p_) for p_ in route1["points"]]

    def _visit_hit(pts: list[tuple[float, float]], vi: dict[str, Any]) -> bool:
        pk = vi.get("picked")
        if not pk or not pts:
            return False
        cx_, cz_ = pk["center"]
        return min(math.hypot(x_ - cx_, z_ - cz_) for x_, z_ in pts) < pk["trigger_m"] - 0.5

    if not _visit_hit(route_pts, visit_info):
        # 造訪點在 P0 時走得到，但沿路道具放下後被封住（v25 珊瑚主題）：在最終障礙格上重挑並重新規劃
        old_pk = visit_info.get("picked")
        if old_pk:
            raw_wps = [w_ for w_ in raw_wps if not (abs(w_[0] - old_pk["point"][0]) < 1e-6 and abs(w_[1] - old_pk["point"][1]) < 1e-6)]
        visit2 = _find_visit(grid, raw_wps[len(raw_wps) // 2])
        visit_info["final_grid_retry"] = visit2
        if visit2["picked"]:
            _insert_visit(raw_wps, tuple(visit2["picked"]["point"]))
            route1 = plan_route(grid, raw_wps)
            route_pts = [tuple(p_) for p_ in route1["points"]]
            visit_info["picked"] = visit2["picked"]
    visit_info["route_hits_trigger"] = _visit_hit(route_pts, visit_info)
    layout["waypoints"] = [list(p_) for p_ in route_pts]

    # ---------------- 水域盆地（水面看得見：v25 水面整片埋在 pz=2.0 地面以下）
    water_basins: list[dict[str, Any]] = []
    basin_log: dict[str, Any] = {"enabled": bool((spec.water_plane or {}).get("enabled"))}
    if basin_log["enabled"]:
        keep_out: list[tuple[float, float, float]] = [(float(x_), float(z_), 0.0) for x_, z_ in route_pts]
        keep_out += [(float(b_["center_xy"][0]), -float(b_["center_xy"][1]), max(b_.get("obb_footprint_m") or [8.0]) / 2.0) for b_ in buildings]
        keep_out += [(float(o["x"]), float(o["z"]), max(o["footprint_m"]) / 2.0) for o in obstacle_log]
        keep_out.append((float(ruins_center_x), float(ruins_center_z), 10.0))
        water_basins, basin_tried = choose_water_basins(layout["archetype"], keep_out)
        basin_log.update({"basins": water_basins, "rejected": basin_tried})
        for b_ in water_basins:
            if b_["kind"] == "circle":
                grid.add_circle(float(b_["x"]), float(b_["z"]), float(b_["r"]) + 1.5)
            else:
                cx_, cz_ = (float(b_["x0"]) + float(b_["x1"])) / 2, (float(b_["z0"]) + float(b_["z1"])) / 2
                grid.add_box(cx_, cz_, float(b_["x1"]) - float(b_["x0"]), float(b_["z1"]) - float(b_["z0"]), 0.0, 1.5)
            b_["depth_m"] = WATER_BASIN_DEPTH_M

    # ---------------- 樹：避開路線走廊與遺跡
    rpg_trees: list[dict[str, Any]] = []
    rng = random.Random(spec.seed)
    tree_skip = layout["tree_skip"]
    attempts = 0
    # 樹冠不是碰撞體、相機在角色後方 6.8 m：樹與路線的距離要算進「樹冠半徑」。
    # v25 珊瑚樹 8 m×1.22 的樹冠半徑 >5 m，固定 10 m 會讓相機鑽進樹冠（錄影 t=20 s）。
    canopy_r = {
        "pine": 0.5 * max(_fp(tree1, h_map["tree_primary"] * 1.22)),
        "oak": 0.5 * max(_fp(tree2, h_map["tree_secondary"] * 1.22)),
    }
    tree_route_clear = {k: max(10.0, v + TREE_CAMERA_MARGIN_M) for k, v in canopy_r.items()}
    while len(rpg_trees) < 230 and attempts < 9000:
        attempts += 1
        rad = rng.uniform(18.0, 92.0)
        ang = rng.uniform(0, math.tau)
        tx, tz = math.cos(ang) * rad, math.sin(ang) * rad
        if tree_skip(tx, tz):
            continue
        if (ruins_center_x - 8.5 <= tx <= ruins_center_x + 8.5 and ruins_center_z - 9.0 <= tz <= ruins_center_z + 9.0):
            continue
        if not grid.is_free(tx, tz):
            continue
        sp = "pine" if (len(rpg_trees) % 3 != 0) else "oak"
        if _dist_to_poly(route_pts, tx, tz) < tree_route_clear[sp]:
            continue
        if any((tx - t["x"]) ** 2 + (-tz - t["y"]) ** 2 < 17.5 for t in rpg_trees[-45:]):
            continue
        base_th = h_map["tree_primary"] if sp == "pine" else h_map["tree_secondary"]
        rpg_trees.append({"x": round(tx, 2), "y": round(-tz, 2), "z": plaza_z, "yaw_rad": round(rng.uniform(0, math.tau), 3), "scale": 1.0, "target_height_m": round(base_th * rng.uniform(0.88, 1.22), 2), "species": sp})

    # ---------------- NPC 巡邏點（依世界實際地標，不再共用座標）
    def _free_pt(tx: float, tz: float) -> dict[str, float]:
        f = grid.nearest_free(tx, tz) or (tx, tz)
        return {"x": round(f[0], 3), "y": round(-f[1], 3), "z": plaza_z}

    g_r = max(f_fp) / 2.0 + 2.5
    st0 = layout["stall_specs"][0]
    (rg_a, _), (rg_b, _) = _along(route_pts, 0.3), _along(route_pts, 0.42)
    td = spec.theme_dialogues or {}
    npc_defs = [
        {"npc_id": "npc_guardian", "name": td.get("guardian_name", f"{spec.theme_name} Guardian"), "asset": hero_npc, "role": "Plaza Guard", "target_height_m": h_map["hero_npc"],
         "waypoints": [_free_pt(fx + g_r, fz), _free_pt(fx, fz + g_r), _free_pt(fx - g_r, fz)], "dialogue": td.get("guardian_dialogue", f"Welcome to {spec.theme_name}! Explore the landmark and recover the relic.")},
        {"npc_id": "npc_vendor", "name": td.get("vendor_name", f"{spec.theme_name} Quartermaster"), "asset": hero_player, "role": "Bazaar Merchant", "target_height_m": h_map["hero_player"],
         "waypoints": [_free_pt(st0[2] - 2.0, st0[3] + 3.5), _free_pt(st0[2] + 2.0, st0[3] + 3.5)], "dialogue": td.get("vendor_dialogue", "Press [1], [2], [3] anytime to switch your gear!")},
        {"npc_id": "npc_ranger", "name": td.get("ranger_name", f"{spec.theme_name} Scout"), "asset": hero_npc, "role": "Outpost Scout", "target_height_m": h_map["hero_npc"],
         "waypoints": [_free_pt(*rg_a), _free_pt(*rg_b)], "dialogue": td.get("ranger_dialogue", "The ancient shrine awaits beyond the eastern archways.")},
        {"npc_id": "npc_keeper", "name": td.get("keeper_name", f"{spec.theme_name} Keeper"), "asset": hero_npc, "role": "Sanctum Keeper", "target_height_m": h_map["hero_npc"] * 1.05,
         "waypoints": [_free_pt(tw_t[0] + 2.0, tw_t[1] + 6.0)], "dialogue": td.get("keeper_dialogue", "Break the crates for the Relic Key, then unlock the Sanctum Chest!")},
    ]
    clamps: list[dict[str, Any]] = []
    for it in plaza_props:
        c = _clamp_footprint(it, it["asset_key"])
        if c:
            clamps.append({"id": it["prop_id"], **c})
    for role, grp in (("lamp", street_lamps), ("barrel", barrels), ("fence", fences), ("boulder", boulders), ("arch", ruins_arches)):
        for it in grp:
            c = _clamp_footprint(it, role)
            if c:
                clamps.append({"id": next(v for k, v in it.items() if k.endswith("_id")), **c})
    c = _clamp_footprint(ruins_chest, "chest")
    if c:
        clamps.append({"id": "ruins_chest", **c})
    route_report = {
        "archetype": layout["archetype"],
        "scale_clamps": clamps,
        "route_points": len(route_pts),
        "span_m": route1["span_m"],
        "all_points_clear": route1["all_points_clear"],
        "unreachable": route0["unreachable"] + route1["unreachable"],
        "waypoints_moved": route0["waypoints_moved"],
        "clearance_m": DEFAULT_CLEARANCE_M,
        "enterable_visit": visit_info,
        "water_basins": basin_log,
        "tree_route_clear_m": {k: round(v, 2) for k, v in tree_route_clear.items()},
        "obstacles": obstacle_log,
        "props_placed": {"lamps": len(street_lamps), "barrels": len(barrels), "fences": len(fences), "boulders": len(boulders),
                         "signposts": sum(1 for p_ in plaza_props if p_["prop_id"].startswith("signpost_")), "trees": len(rpg_trees)},
    }
    with open(os.path.join(world_dir, "route_report.json"), "w", encoding="utf-8") as f:
        json.dump(route_report, f, indent=2, ensure_ascii=False)
    npc_schedules = []
    for nd in npc_defs:
        a = nd["asset"]
        anims = a.get("animations") or []
        idle_clip = next((x for x in anims if "idle" in x.lower()), anims[0] if anims else "idle")
        walk_clip = next((x for x in anims if "walk" in x.lower()), anims[-1] if anims else "walk")
        npc_schedules.append({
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
        })

    world_manifest = {
        "schema_version": "1.0.0",
        "world_id": bp["world_id"],
        "theme_name": spec.theme_name,
        "cube_placeholder_count": 0,
        "all_from_published": all(e["source"] == "published" for e in manifest_entries),
        "all_textured": all(e["has_base_color_texture"] for e in manifest_entries if not e.get("is_derivative")),
        "asset_count": len(manifest_entries),
        "substitutions": substitutions,
        "assets": manifest_entries,
    }
    world_manifest_path = os.path.join(world_dir, "world_manifest.json")
    with open(world_manifest_path, "w", encoding="utf-8") as f:
        json.dump(world_manifest, f, indent=2, ensure_ascii=False)

    scene_data: dict[str, Any] = {
        "schema_version": "2.1.0",
        "rpg_mode": True,
        "world_id": bp["world_id"],
        "theme_name": spec.theme_name,
        "layout_archetype": layout["archetype"],
        "terrain_profile": spec.terrain_profile,
        "water_plane": spec.water_plane,
        "quest_waypoints": layout["waypoints"],
        "water_basins": water_basins,
        "theme_dialogues": td,
        "theme_visuals": spec.theme_visuals,
        "plaza_z": plaza_z,
        "buildings": buildings,
        "plaza_props": plaza_props,
        "chests": [ruins_chest],
        "ruins_arches": ruins_arches,
        "ruins_portal": ruins_portal,
        "barrels": barrels,
        "fences": fences,
        "boulders": boulders,
        "street_lamps": street_lamps,
        "tree_asset": tree1,
        "oak_tree_asset": tree2,
        "rpg_trees": rpg_trees,
        "player_avatars": {
            spec.assets["hero_player"]: hero_player,
            spec.assets["hero_npc"]: hero_npc,
        },
        "tools": {
            "sword": tool1,
            "lantern": tool2,
            "wand": tool3,
        },
        "npcs": npc_schedules,
        "world_manifest_path": world_manifest_path,
        "route_report": route_report,
        "substitutions": substitutions,
    }

    obb_rep = verify_zero_obb_collisions(scene_data, world_dir)
    scene_data["spatial_obb_report"] = obb_rep

    schedules_path = os.path.join(world_dir, "npc_schedules.json")
    with open(schedules_path, "w", encoding="utf-8") as f:
        json.dump({"npcs": scene_data["npcs"], "count": len(scene_data["npcs"])}, f, indent=2, ensure_ascii=False)
    scene_data["npc_schedules_path"] = schedules_path

    scene_path = os.path.join(world_dir, "assembled_scene.json")
    with open(scene_path, "w", encoding="utf-8") as f:
        json.dump(scene_data, f, indent=2, ensure_ascii=False)
    scene_data["assembled_scene_path"] = scene_path
    return scene_data


def compile_themed_world(
    spec: WorldThemeSpec,
    *,
    published_root: str = DEFAULT_PUBLISHED_ROOT,
    worlds_root: str = DEFAULT_WORLDS_ROOT,
    record_video: bool = True,
    use_vlm: bool = True,
    frames_count: int = 300,
) -> dict[str, Any]:
    """Compile a WorldThemeSpec end-to-end into a certified 3-engine RPG world."""
    bp = plan_world_blueprint(
        spec.prompt,
        world_id=spec.world_id,
        world_size_m=512.0,
        chunk_size_m=64.0,
        seed=spec.seed,
        license_profile="personal_unrestricted",
        use_llm=False,
        worlds_root=worlds_root,
    )
    bp["rpg_mode"] = True
    with open(bp["blueprint_path"], "w", encoding="utf-8") as f:
        json.dump(bp, f, indent=2, ensure_ascii=False)

    world_dir = os.path.dirname(bp["blueprint_path"])
    terrain = build_terrain_and_chunks(bp["blueprint_path"])
    scene = _assemble_themed_scene(bp, spec, world_dir, published_root)
    nav = bake_world_navmesh(bp["blueprint_path"], terrain["flattened_heightfield_path"])
    godot = deploy_godot_world(bp["blueprint_path"], scene["assembled_scene_path"])
    three = deploy_threejs_world(bp["blueprint_path"], scene["assembled_scene_path"], terrain["scatter_instances_path"])
    unity = deploy_unity_world(bp["blueprint_path"], scene["assembled_scene_path"])
    cert = run_world_qc_and_walkthrough(
        world_dir, record_video=record_video, use_vlm=use_vlm, frames_count=frames_count
    )
    return {
        "ok": cert["passed"],
        "world_id": bp["world_id"],
        "theme_name": spec.theme_name,
        "world_dir": world_dir,
        "certificate_path": cert["certificate_path"],
        "witness_html_path": cert["witness_html_path"],
        "walkthrough_mp4": cert["w6"].get("walkthrough_mp4"),
        "passed": cert["passed"],
        "gates": cert["gates"],
        "spatial_obb_report": scene.get("spatial_obb_report"),
        "route_report": scene.get("route_report"),
        "substitutions": scene.get("substitutions"),
        "unity_export_dir": unity["unity_export_dir"],
    }
