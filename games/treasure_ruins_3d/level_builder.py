#!/usr/bin/env python3
"""Treasure Ruins 3D — declarative level builder (spatial_solver + Pre-Flight + NavMesh).

No hand-guessed coordinates: every entity is declared in the scene DSL with metric sizes (taken from the REAL
published `.glb` accessor bounds times a declared uniform scale) and constraints; `solve_scene` (SLSQP) resolves
the transforms and `run_preflight_suite` + recast-navigation WASM NavMesh verify the result.

Outputs `games/treasure_ruins_3d/level_layout.json` consumed by the Godot, Three.js and Unity targets.
"""
from __future__ import annotations

import heapq
import json
import math
import os
import sys
from typing import Any

GAME_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_ROOT = os.path.realpath(os.path.join(GAME_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.spatial_solver.preflight import (  # noqa: E402
    DOORWAY_MIN_HEIGHT_M,
    DOORWAY_MIN_WIDTH_M,
    check_doorway_clearance,
    run_preflight_suite,
    verify_navmesh_connectivity,
)
from src.spatial_solver.schema import validate_scene_spec  # noqa: E402
from src.spatial_solver.solver import solve_scene  # noqa: E402

LAYOUT_PATH = os.path.join(GAME_DIR, "level_layout.json")

PUBLISHED = {
    "hero": "artifacts/published/hero/hero_m12d_upgraded/asset_master.glb",
    "arch": "artifacts/published/modular/stone_wall_arch/asset_master.glb",
    "chest": "artifacts/published/prop/iron_chest_smoke/asset_master.glb",
}
GAME_ASSETS = {
    "hero": "assets/hero.glb",
    "arch": "assets/stone_wall_arch.glb",
    "chest": "assets/iron_chest_smoke.glb",
}
# Declared uniform scales (stylised world: hero 1.12 m, giant ruins arches, small chests).
ASSET_SCALE = {"hero": 1.0, "arch": 2.0, "chest": 0.8}

# Shared gameplay contract (mirrored by main.gd / TreasureSim.js / Unity; locked by agent-gate Gate 3).
RULES = {
    "TIME_LIMIT_S": 90.0,
    "CHEST_COUNT": 3,
    "PLAYER_SPEED": 3.2,
    "JUMP_VELOCITY": 5.5,
    "GRAVITY": 15.0,
    "PLAYER_RADIUS": 0.3,
    "PICKUP_RADIUS": 1.0,
    "PORTAL_RADIUS": 1.2,
    "FALL_Y": -4.0,
    "FLOOR_HALF": 8.0,
}

ROOM_MIN = [-8.0, 0.0, -8.0]
ROOM_MAX = [8.0, 4.0, 8.0]
PLAYER_RADIUS = RULES["PLAYER_RADIUS"]
ROUTE_CELL_M = 0.2
ROUTE_INFLATE_M = PLAYER_RADIUS + 0.12
EDGE_MARGIN_M = 0.7


# ---------------------------------------------------------------------------
# Real GLB metrics
# ---------------------------------------------------------------------------

def read_glb_bounds(path: str) -> dict[str, list[float]]:
    """Return metric AABB min/max of all non-placeholder mesh POSITION accessors in a GLB (glTF Y-up)."""
    with open(path, "rb") as f:
        data = f.read()
    json_len = int.from_bytes(data[12:16], "little")
    doc = json.loads(data[20 : 20 + json_len].decode("utf-8"))
    mins: list[list[float]] = []
    maxs: list[list[float]] = []
    for mesh in doc.get("meshes", []):
        if str(mesh.get("name", "")).startswith("Icosphere"):
            continue  # Blender bone-display placeholder, not part of the asset
        for prim in mesh.get("primitives", []):
            acc = doc["accessors"][prim["attributes"]["POSITION"]]
            if "min" in acc and "max" in acc:
                mins.append(acc["min"])
                maxs.append(acc["max"])
    if not mins:
        raise ValueError(f"No POSITION accessor bounds found in {path}")
    return {
        "min": [min(m[i] for m in mins) for i in range(3)],
        "max": [max(m[i] for m in maxs) for i in range(3)],
    }


def _size_from_bounds(b: dict[str, list[float]], scale: float) -> list[float]:
    return [round((b["max"][i] - b["min"][i]) * scale, 4) for i in range(3)]


# ---------------------------------------------------------------------------
# Obstacle geometry (OBB circle test) + grid A* route
# ---------------------------------------------------------------------------

def _inside_obb(px: float, pz: float, ob: dict[str, Any], inflate: float) -> bool:
    cx, _, cz = ob["position_m"]
    w, _, d = ob["size_m"]
    yaw = float(ob["yaw_rad"])
    dx, dz = px - cx, pz - cz
    c, s = math.cos(yaw), math.sin(yaw)
    lx = dx * c - dz * s
    lz = dx * s + dz * c
    return abs(lx) <= w * 0.5 + inflate and abs(lz) <= d * 0.5 + inflate


def _is_free(px: float, pz: float, obstacles: list[dict[str, Any]], inflate: float = ROUTE_INFLATE_M) -> bool:
    if abs(px) > RULES["FLOOR_HALF"] - EDGE_MARGIN_M or abs(pz) > RULES["FLOOR_HALF"] - EDGE_MARGIN_M:
        return False
    return not any(_inside_obb(px, pz, ob, inflate) for ob in obstacles)


def _segment_free(a: tuple[float, float], b: tuple[float, float], obstacles: list[dict[str, Any]]) -> bool:
    dist = math.hypot(b[0] - a[0], b[1] - a[1])
    n = max(2, int(dist / 0.1))
    for i in range(n + 1):
        t = i / n
        if not _is_free(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, obstacles):
            return False
    return True


def plan_route(
    start: tuple[float, float], goal: tuple[float, float], obstacles: list[dict[str, Any]]
) -> list[list[float]] | None:
    """Deterministic grid A* (8-neighbour, no corner cutting) + line-of-sight simplification."""
    lo = -RULES["FLOOR_HALF"]
    n = int(round((2 * RULES["FLOOR_HALF"]) / ROUTE_CELL_M)) + 1

    def to_cell(p: tuple[float, float]) -> tuple[int, int]:
        return int(round((p[0] - lo) / ROUTE_CELL_M)), int(round((p[1] - lo) / ROUTE_CELL_M))

    def to_world(c: tuple[int, int]) -> tuple[float, float]:
        return lo + c[0] * ROUTE_CELL_M, lo + c[1] * ROUTE_CELL_M

    free_cache: dict[tuple[int, int], bool] = {}

    def free(c: tuple[int, int]) -> bool:
        if c not in free_cache:
            x, z = to_world(c)
            free_cache[c] = 0 <= c[0] < n and 0 <= c[1] < n and _is_free(x, z, obstacles)
        return free_cache[c]

    s, g = to_cell(start), to_cell(goal)
    if not free(s) or not free(g):
        return None
    pq: list[tuple[float, int, tuple[int, int]]] = [(0.0, 0, s)]
    gs: dict[tuple[int, int], float] = {s: 0.0}
    came: dict[tuple[int, int], tuple[int, int]] = {}
    tie = 0
    nbrs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    while pq:
        _, _, cur = heapq.heappop(pq)
        if cur == g:
            cells = [cur]
            while cur in came:
                cur = came[cur]
                cells.append(cur)
            cells.reverse()
            pts = [to_world(c) for c in cells]
            pts[0] = start
            pts[-1] = goal
            # line-of-sight simplification (greedy, deterministic)
            out = [pts[0]]
            i = 0
            while i < len(pts) - 1:
                j = len(pts) - 1
                while j > i + 1 and not _segment_free(pts[i], pts[j], obstacles):
                    j -= 1
                out.append(pts[j])
                i = j
            return [[round(p[0], 4), round(p[1], 4)] for p in out]
        for dx, dz in nbrs:
            nb = (cur[0] + dx, cur[1] + dz)
            if not free(nb):
                continue
            if dx != 0 and dz != 0 and not (free((cur[0] + dx, cur[1])) and free((cur[0], cur[1] + dz))):
                continue
            ng = gs[cur] + math.hypot(dx, dz)
            if ng < gs.get(nb, math.inf):
                gs[nb] = ng
                came[nb] = cur
                tie += 1
                h = math.hypot(g[0] - nb[0], g[1] - nb[1])
                heapq.heappush(pq, (ng + h, tie, nb))
    return None


def approach_point(
    target: tuple[float, float], toward: tuple[float, float], obstacles: list[dict[str, Any]], radius: float
) -> tuple[float, float]:
    """Free point `radius` m from `target`, preferring the direction facing `toward`."""
    base = math.atan2(toward[1] - target[1], toward[0] - target[0])
    for k in range(0, 24):
        sign = 1 if k % 2 == 0 else -1
        ang = base + sign * math.ceil(k / 2) * (math.pi / 12)
        p = (target[0] + radius * math.cos(ang), target[1] + radius * math.sin(ang))
        if _is_free(p[0], p[1], obstacles):
            return round(p[0], 4), round(p[1], 4)
    raise RuntimeError(f"No free approach point around {target}")


# ---------------------------------------------------------------------------
# Scene DSL
# ---------------------------------------------------------------------------

def build_scene_spec(sizes: dict[str, list[float]]) -> tuple[dict[str, Any], dict[str, list[float]]]:
    arch = sizes["arch"]
    chest = sizes["chest"]
    entities: list[dict[str, Any]] = [
        {"id": "spawn_pad", "asset": "marker/spawn_pad", "size_m": [1.2, 0.05, 1.2], "rot_dof": "yaw_only"},
        {"id": "portal", "asset": "procedural/portal_ring", "size_m": [2.0, 2.6, 0.5], "rot_dof": "yaw_only"},
    ]
    arch_ids = [f"arch_{i}" for i in range(1, 5)]
    chest_ids = [f"chest_{i}" for i in range(1, 4)]
    entities += [{"id": a, "asset": PUBLISHED["arch"], "size_m": arch, "rot_dof": "yaw_only"} for a in arch_ids]
    entities += [{"id": c, "asset": PUBLISHED["chest"], "size_m": chest, "rot_dof": "yaw_only"} for c in chest_ids]

    cons: list[dict[str, Any]] = []
    n = 0

    def add(ctype: str, subject: str, **kw: Any) -> None:
        nonlocal n
        n += 1
        cons.append({"id": f"c{n:02d}", "type": ctype, "subject": subject, **kw})

    for e in entities:
        add("grounded_on", e["id"], target="floor")
    add("flush_against", "spawn_pad", target="wall_south", gap_m=0.8)
    add("flush_against", "portal", target="wall_north", gap_m=0.4)
    for a in arch_ids:
        add("min_clearance", a, target=[x for x in arch_ids if x != a] + ["spawn_pad", "portal"], min_m=2.2)
    for c in chest_ids:
        add("min_clearance", c, target=arch_ids, min_m=1.4)
        add("min_clearance", c, target=["spawn_pad", "portal"] + [x for x in chest_ids if x != c], min_m=3.0)
    add("within_zone", "ALL", zone="room_bounds_m")

    spec = {"room_bounds_m": {"min": ROOM_MIN, "max": ROOM_MAX}, "entities": entities, "constraints": cons}
    # Designer intent hints only (solver resolves exact feasible transforms).
    hints = {
        "spawn_pad": [0.0, 7.0, 0.0],
        "portal": [0.0, -7.2, 0.0],
        "arch_1": [-3.0, -3.6, 1.5708],
        "arch_2": [4.0, -3.0, 0.0],
        "arch_3": [-3.5, 3.0, 1.5708],
        "arch_4": [3.0, 1.1, 1.5708],
        "chest_1": [-6.0, -5.5, 0.0],
        "chest_2": [6.0, 0.5, 0.0],
        "chest_3": [0.0, 1.0, 0.0],
    }
    return spec, hints


def _aabb_gap(a: dict[str, Any], b: dict[str, Any]) -> float:
    gx = max(a["aabb_min"][0] - b["aabb_max"][0], b["aabb_min"][0] - a["aabb_max"][0], 0.0)
    gz = max(a["aabb_min"][2] - b["aabb_max"][2], b["aabb_min"][2] - a["aabb_max"][2], 0.0)
    return math.hypot(gx, gz)


def _tr(resolved: dict[str, Any], eid: str) -> dict[str, Any]:
    t = resolved[eid]
    return {
        "id": eid,
        "position_m": [round(v, 4) + 0.0 for v in t["position_m"]],
        "yaw_rad": round(t["yaw_rad"], 4) + 0.0,
        "size_m": [round(v, 4) for v in t["size_m"]],
        "aabb_min": [round(v, 4) for v in t["aabb_min"]],
        "aabb_max": [round(v, 4) for v in t["aabb_max"]],
    }


def build_level(write: bool = True) -> dict[str, Any]:
    raw: dict[str, dict[str, list[float]]] = {}
    for key, rel in PUBLISHED.items():
        path = os.path.join(REPO_ROOT, rel)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Real published asset required: {path}")
        raw[key] = read_glb_bounds(path)
    sizes = {k: _size_from_bounds(raw[k], ASSET_SCALE[k]) for k in raw}

    spec, hints = build_scene_spec(sizes)
    validate_scene_spec(spec)
    sol = solve_scene(spec, initial_positions=hints, restarts=6)
    if not (sol["feasible"] and sol["converged"]):
        raise RuntimeError(f"Spatial solver failed: conflicts={sol['conflict_ids']} loss={sol['final_loss']}")
    resolved = sol["resolved_transforms"]

    arches = [_tr(resolved, f"arch_{i}") for i in range(1, 5)]
    chests = [_tr(resolved, f"chest_{i}") for i in range(1, 4)]
    portal = _tr(resolved, "portal")
    spawn = _tr(resolved, "spawn_pad")

    # --- Pre-Flight (zero penetration, grounding min_y == 0, corridor clearance, camera, NavMesh) ---
    corridors: list[dict[str, float | str]] = []
    arch_ids = [a["id"] for a in arches]
    for i, ai in enumerate(arch_ids):
        for aj in arch_ids[i + 1 :]:
            corridors.append(
                {
                    "id": f"corridor_{ai}_{aj}",
                    "width_m": round(_aabb_gap(resolved[ai], resolved[aj]), 4),
                    "height_m": ROOM_MAX[1],
                }
            )
    cams = [{"camera_pos": [0.0, 14.0, 12.0], "target_id": c["id"]} for c in chests]
    pre = run_preflight_suite(spec, resolved, doorways=corridors, camera_checks=cams)

    obstacles = arches
    spawn_xz = (spawn["position_m"][0], spawn["position_m"][2])
    portal_xz = (portal["position_m"][0], portal["position_m"][2])
    chest_xz = {c["id"]: (c["position_m"][0], c["position_m"][2]) for c in chests}

    # Greedy nearest-neighbour visiting order (deterministic).
    order: list[str] = []
    cur = spawn_xz
    remaining = dict(chest_xz)
    while remaining:
        nxt = min(sorted(remaining), key=lambda k: math.hypot(remaining[k][0] - cur[0], remaining[k][1] - cur[1]))
        order.append(nxt)
        cur = remaining.pop(nxt)

    targets: list[tuple[str, tuple[float, float]]] = []
    prev = spawn_xz
    for cid in order:
        ap = approach_point(chest_xz[cid], prev, obstacles, 0.8)
        targets.append((cid, ap))
        prev = chest_xz[cid]
    targets.append(("portal", approach_point(portal_xz, prev, obstacles, 1.0)))

    route: list[dict[str, Any]] = []
    nav_results: list[dict[str, Any]] = []
    cur = spawn_xz
    for tid, goal in targets:
        wp = plan_route(cur, goal, obstacles)
        if wp is None:
            raise RuntimeError(f"No collision-free route to {tid} from {cur}")
        route.append({"target": tid, "approach_xz": [goal[0], goal[1]], "waypoints": wp})
        nav = verify_navmesh_connectivity(spec, resolved, [cur[0], 0.0, cur[1]], [goal[0], 0.0, goal[1]])
        nav_results.append({"target": tid, **nav})
        cur = goal

    corridor_ok = check_doorway_clearance(corridors)
    nav_ok = all(n.get("reachable") for n in nav_results)
    nav_backend = nav_results[0].get("backend") if nav_results else None
    preflight = {
        "passed": bool(pre["passed"] and nav_ok and corridor_ok["passed"]),
        "fail_reasons": list(pre["fail_reasons"])
        + ([] if nav_ok else [f"navmesh_unreachable: {nav_results}"]),
        "solver_final_loss": sol["final_loss"],
        "collision_passed": pre["collision_and_grounding"]["passed"],
        "grounding_min_y": min(t["position_m"][1] for t in (*arches, *chests, portal, spawn)),
        "corridor_min_width_m": min(float(c["width_m"]) for c in corridors),
        "corridor_required_m": [DOORWAY_MIN_WIDTH_M, DOORWAY_MIN_HEIGHT_M],
        "camera_occlusion_passed": all(c["passed"] for c in pre["camera_occlusion"]),
        "navmesh_backend": nav_backend,
        "navmesh_all_reachable": nav_ok,
        "navmesh_queries": [
            {"target": n["target"], "reachable": n.get("reachable"), "waypoints": n.get("waypoint_count")}
            for n in nav_results
        ],
    }

    layout = {
        "schema": "treasure_ruins_3d/level_layout/v1",
        "room_bounds_m": {"min": ROOM_MIN, "max": ROOM_MAX},
        "assets": GAME_ASSETS,
        "asset_sources": PUBLISHED,
        "asset_raw_bounds_m": {k: {"min": [round(v, 5) for v in b["min"]], "max": [round(v, 5) for v in b["max"]]} for k, b in raw.items()},
        "asset_scale": ASSET_SCALE,
        "player": {
            "radius_m": PLAYER_RADIUS,
            "height_m": round(raw["hero"]["max"][1] - raw["hero"]["min"][1], 4),
            "animations": {"idle": "idle", "walk": "walk"},
            "available_animations": ["idle", "idle_breathing", "walk", "walk_forward", "wave_hand"],
        },
        "spawn": {"position_m": spawn["position_m"]},
        "arches": arches,
        "chests": chests,
        "portal": portal,
        "rules": RULES,
        "reference_route": route,
        "preflight": preflight,
    }
    if not preflight["passed"]:
        raise RuntimeError(f"Pre-Flight failed: {preflight['fail_reasons']}")
    if write:
        with open(LAYOUT_PATH, "w", encoding="utf-8") as f:
            json.dump(layout, f, indent=2, ensure_ascii=False)
            f.write("\n")
    return layout


def main() -> int:
    layout = build_level(write=True)
    print(json.dumps({"layout": LAYOUT_PATH, "preflight": layout["preflight"]}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
