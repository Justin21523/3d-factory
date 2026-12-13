#!/usr/bin/env python3
"""Deterministic Pre-Flight Geometry, Kinematics & NavMesh Connectivity Verifier (DR-B2 Section 4.3).

Four zero-LLM deterministic verification checks:
  1. 3D penetration depth & 5-point bottom grounding (trimesh / AABB-OBB)
  2. Jump parabola kinematics & 10-sample ceiling clearance (blocks UNREACHABLE_JUMP)
  3. Doorway / corridor humanoid capsule clearance (W_min=1.20m, H_min=1.95m) & 5-ray camera occlusion
  4. Linux NavMesh connectivity worker (Node.js recast-navigation-js WASM or deterministic Grid A* fallback)
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from typing import Any

import numpy as np
import trimesh

# Standard humanoid capsule + doorway minimums (DR-B2 Section 4.3)
HUMANOID_RADIUS_M = 0.35
HUMANOID_HEIGHT_M = 1.80
DOORWAY_MIN_WIDTH_M = 1.20
DOORWAY_MIN_HEIGHT_M = 1.95
MAX_PENETRATION_M = 0.005
MAX_GROUNDING_GAP_M = 0.01
MAX_CAMERA_OCCLUSION_FRAC = 0.25

NAVMESH_WORKER_MJS = os.path.join(
    os.path.dirname(os.path.realpath(__file__)),
    "navmesh_worker",
    "navmesh_preflight_worker.mjs",
)


def _ray_mesh_hits(mesh: trimesh.Trimesh, ray_origins: np.ndarray, ray_directions: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact ray-triangle intersection (uses trimesh.ray if rtree/pyembree available, else pure-NumPy Moller-Trumbore)."""
    try:
        locs, idx_ray, _ = mesh.ray.intersects_location(ray_origins=ray_origins, ray_directions=ray_directions)
        return locs, idx_ray
    except Exception:
        pass

    tris = mesh.triangles  # (T, 3, 3)
    if len(tris) == 0 or len(ray_origins) == 0:
        return np.zeros((0, 3), dtype=float), np.zeros((0,), dtype=int)

    v0 = tris[:, 0, :]
    v1 = tris[:, 1, :]
    v2 = tris[:, 2, :]
    e1 = v1 - v0
    e2 = v2 - v0
    eps = 1e-8
    hits_loc: list[np.ndarray] = []
    hits_idx: list[int] = []

    for r_idx, (orig, d) in enumerate(zip(ray_origins, ray_directions)):
        pvec = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, pvec)
        valid = np.abs(det) > eps
        if not np.any(valid):
            continue
        inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
        tvec = orig - v0
        u = np.einsum("ij,ij->i", tvec, pvec) * inv_det
        valid &= (u >= -1e-6) & (u <= 1.0 + 1e-6)
        qvec = np.cross(tvec, e1)
        v = np.einsum("j,ij->i", d, qvec) * inv_det
        valid &= (v >= -1e-6) & (u + v <= 1.0 + 1e-6)
        t = np.einsum("ij,ij->i", e2, qvec) * inv_det
        valid &= t > eps
        for t_hit in t[valid]:
            hits_loc.append(orig + float(t_hit) * d)
            hits_idx.append(r_idx)

    if not hits_loc:
        return np.zeros((0, 3), dtype=float), np.zeros((0,), dtype=int)
    return np.array(hits_loc, dtype=float), np.array(hits_idx, dtype=int)


def _entity_box_mesh(tr: dict[str, Any]) -> trimesh.Trimesh:
    """Create a world-positioned trimesh box matching resolved transform."""
    w, h, d = (float(v) for v in tr["size_m"])
    px, py, pz = (float(v) for v in tr["position_m"])
    yaw = float(tr.get("yaw_rad", 0.0))
    mesh = trimesh.creation.box(extents=[w, h, d])
    T_rot = trimesh.transformations.rotation_matrix(yaw, [0.0, 1.0, 0.0])
    T_trans = trimesh.transformations.translation_matrix([px, py + h * 0.5, pz])
    mesh.apply_transform(T_trans @ T_rot)
    return mesh


def check_collision_and_grounding(
    spec: dict[str, Any],
    resolved: dict[str, dict[str, Any]],
    max_penetration_m: float = MAX_PENETRATION_M,
    max_grounding_gap_m: float = MAX_GROUNDING_GAP_M,
) -> dict[str, Any]:
    """Check pairwise 3D penetration depth and 5-point bottom grounding against support surface."""
    rmin_y = float(spec["room_bounds_m"]["min"][1])
    entities = {e["id"]: e for e in spec["entities"]}
    meshes = {eid: _entity_box_mesh(tr) for eid, tr in resolved.items()}
    eids = list(resolved.keys())

    # Build support relationship set so stacked child/parent contact isn't flagged as penetration
    def is_support_related(a: str, b: str) -> bool:
        cur = a
        while resolved[cur].get("support_parent") is not None:
            if resolved[cur]["support_parent"] == b:
                return True
            cur = resolved[cur]["support_parent"]
        cur = b
        while resolved[cur].get("support_parent") is not None:
            if resolved[cur]["support_parent"] == a:
                return True
            cur = resolved[cur]["support_parent"]
        return False

    penetrations: list[dict[str, Any]] = []
    # Use trimesh.collision.CollisionManager when python-fcl is installed; fallback to exact AABB/OBB overlap
    used_fcl = False
    try:
        cm = trimesh.collision.CollisionManager()
        for eid, m in meshes.items():
            cm.add_object(eid, m)
        _hit, _names, contacts = cm.in_collision_internal(return_names=True, return_data=True)
        used_fcl = True
        pair_max_depth: dict[tuple[str, str], float] = {}
        for c in contacts:
            a, b = sorted(c.names)
            if is_support_related(a, b):
                continue
            depth = float(getattr(c, "depth", 0.0))
            if depth > pair_max_depth.get((a, b), 0.0):
                pair_max_depth[(a, b)] = depth
        for (a, b), depth in sorted(pair_max_depth.items()):
            if depth > max_penetration_m:
                penetrations.append({"pair": [a, b], "depth_m": round(depth, 6)})
    except Exception:
        # Exact AABB intersection fallback
        for i in range(len(eids)):
            for j in range(i + 1, len(eids)):
                a, b = eids[i], eids[j]
                if is_support_related(a, b):
                    continue
                amin, amax = resolved[a]["aabb_min"], resolved[a]["aabb_max"]
                bmin, bmax = resolved[b]["aabb_min"], resolved[b]["aabb_max"]
                ox = min(amax[0], bmax[0]) - max(amin[0], bmin[0])
                oy = min(amax[1], bmax[1]) - max(amin[1], bmin[1])
                oz = min(amax[2], bmax[2]) - max(amin[2], bmin[2])
                if ox > 0 and oy > 0 and oz > 0:
                    depth = min(ox, oy, oz)
                    if depth > max_penetration_m:
                        penetrations.append({"pair": [a, b], "depth_m": round(depth, 6)})

    # 5-point grounding check (center + 4 bottom corners) via raycast against support mesh or floor
    grounding_failures: list[dict[str, Any]] = []
    for eid, tr in resolved.items():
        if eid not in entities:
            continue
        amin, amax = tr["aabb_min"], tr["aabb_max"]
        y_bot = float(tr["position_m"][1])
        cx = 0.5 * (amin[0] + amax[0])
        cz = 0.5 * (amin[2] + amax[2])
        dx = 0.45 * (amax[0] - amin[0])
        dz = 0.45 * (amax[2] - amin[2])
        pts = [
            [cx, y_bot + 0.02, cz],
            [cx - dx, y_bot + 0.02, cz - dz],
            [cx + dx, y_bot + 0.02, cz - dz],
            [cx - dx, y_bot + 0.02, cz + dz],
            [cx + dx, y_bot + 0.02, cz + dz],
        ]
        sup = tr.get("support_parent")
        if sup is None:
            gap = abs(y_bot - rmin_y)
            if gap > max_grounding_gap_m:
                grounding_failures.append({"entity": eid, "support": "floor", "gap_m": round(gap, 6)})
        else:
            sup_mesh = meshes[sup]
            dirs = np.tile([0.0, -1.0, 0.0], (len(pts), 1))
            locs, idx_ray = _ray_mesh_hits(sup_mesh, np.array(pts), dirs)
            if len(locs) == 0:
                grounding_failures.append({"entity": eid, "support": sup, "reason": "no_support_hit"})
                continue
            # Check max vertical gap among all 5 rays
            hit_by_ray: dict[int, float] = {}
            for loc, ridx in zip(locs, idx_ray):
                y_hit = float(loc[1])
                if ridx not in hit_by_ray or y_hit > hit_by_ray[ridx]:
                    hit_by_ray[ridx] = y_hit
            if len(hit_by_ray) < len(pts):
                grounding_failures.append(
                    {"entity": eid, "support": sup, "reason": f"partial_overhang({len(hit_by_ray)}/5)"}
                )
            else:
                max_gap = max(abs(y_bot - yh) for yh in hit_by_ray.values())
                if max_gap > max_grounding_gap_m:
                    grounding_failures.append({"entity": eid, "support": sup, "gap_m": round(max_gap, 6)})

    return {
        "passed": len(penetrations) == 0 and len(grounding_failures) == 0,
        "used_fcl": used_fcl,
        "penetrations": penetrations,
        "grounding_failures": grounding_failures,
    }


def check_jump_kinematics(
    delta_h: float,
    gap_m: float,
    *,
    v_jump: float = 6.0,
    v_x_max: float = 5.0,
    g: float = 9.81,
    coyote_t: float = 0.10,
    safety_eta: float = 0.85,
    ceiling_y: float | None = None,
    start_y: float = 0.0,
    character_height: float = HUMANOID_HEIGHT_M,
) -> dict[str, Any]:
    """Validate platform jump using DR-B2 parabolic kinematics formula.

    Returns {reachable, reason, h_apex_m, t_flight_s, d_safe_m, d_theoretical_m, ceiling_clear}.
    """
    h_apex = (v_jump ** 2) / (2.0 * g)
    discriminant = (v_jump ** 2) - 2.0 * g * delta_h

    if discriminant < 0.0 or delta_h > h_apex:
        return {
            "reachable": False,
            "reason": "UNREACHABLE_JUMP",
            "detail": f"delta_h={delta_h:.3f}m > h_apex={h_apex:.3f}m (discriminant={discriminant:.3f})",
            "h_apex_m": round(h_apex, 4),
            "t_flight_s": 0.0,
            "d_safe_m": 0.0,
            "d_theoretical_m": 0.0,
            "ceiling_clear": True,
        }

    t_flight = (v_jump + math.sqrt(discriminant)) / g
    d_theoretical = v_x_max * (t_flight + coyote_t)
    d_safe = safety_eta * d_theoretical

    ceiling_clear = True
    if ceiling_y is not None:
        for k in range(1, 11):
            t = t_flight * (k / 10.0)
            y_char_top = start_y + v_jump * t - 0.5 * g * (t ** 2) + character_height
            if y_char_top > ceiling_y - 0.05:
                ceiling_clear = False
                break

    if not ceiling_clear:
        return {
            "reachable": False,
            "reason": "UNREACHABLE_JUMP",
            "detail": f"head_clearance_violation against ceiling_y={ceiling_y}",
            "h_apex_m": round(h_apex, 4),
            "t_flight_s": round(t_flight, 4),
            "d_safe_m": round(d_safe, 4),
            "d_theoretical_m": round(d_theoretical, 4),
            "ceiling_clear": False,
        }

    if gap_m > d_safe:
        return {
            "reachable": False,
            "reason": "UNREACHABLE_JUMP",
            "detail": f"gap_m={gap_m:.3f}m > d_safe={d_safe:.3f}m (delta_h={delta_h:.3f}m)",
            "h_apex_m": round(h_apex, 4),
            "t_flight_s": round(t_flight, 4),
            "d_safe_m": round(d_safe, 4),
            "d_theoretical_m": round(d_theoretical, 4),
            "ceiling_clear": True,
        }

    return {
        "reachable": True,
        "reason": "OK",
        "detail": f"gap_m={gap_m:.3f}m <= d_safe={d_safe:.3f}m",
        "h_apex_m": round(h_apex, 4),
        "t_flight_s": round(t_flight, 4),
        "d_safe_m": round(d_safe, 4),
        "d_theoretical_m": round(d_theoretical, 4),
        "ceiling_clear": True,
    }


def check_doorway_clearance(
    doorways: list[dict[str, float]],
    min_width_m: float = DOORWAY_MIN_WIDTH_M,
    min_height_m: float = DOORWAY_MIN_HEIGHT_M,
) -> dict[str, Any]:
    """Verify every doorway/corridor meets humanoid capsule clearance (1.20m x 1.95m)."""
    failures = []
    for i, dw in enumerate(doorways):
        w = float(dw.get("width_m", 0.0))
        h = float(dw.get("height_m", 0.0))
        did = str(dw.get("id", f"doorway_{i}"))
        if w < min_width_m or h < min_height_m:
            failures.append(
                {
                    "id": did,
                    "width_m": w,
                    "height_m": h,
                    "required_min": [min_width_m, min_height_m],
                }
            )
    return {"passed": len(failures) == 0, "failures": failures}


def check_camera_occlusion(
    camera_pos: list[float],
    target_id: str,
    resolved: dict[str, dict[str, Any]],
    max_occlusion_frac: float = MAX_CAMERA_OCCLUSION_FRAC,
) -> dict[str, Any]:
    """Shoot 5 rays (center + 4 AABB corners) from camera to target; check static occluders."""
    if target_id not in resolved:
        raise ValueError(f"Unknown target_id '{target_id}' for camera occlusion check")

    cam = np.array(camera_pos, dtype=float)
    tgt = resolved[target_id]
    tmin = np.array(tgt["aabb_min"], dtype=float)
    tmax = np.array(tgt["aabb_max"], dtype=float)
    center = 0.5 * (tmin + tmax)

    # 5 points: center + 4 front-facing/top-bottom corners
    sample_pts = [
        center,
        np.array([tmin[0], tmin[1], tmin[2]]),
        np.array([tmax[0], tmin[1], tmax[2]]),
        np.array([tmin[0], tmax[1], tmax[2]]),
        np.array([tmax[0], tmax[1], tmin[2]]),
    ]

    occluders = {eid: _entity_box_mesh(tr) for eid, tr in resolved.items() if eid != target_id}
    blocked_rays = 0
    center_blocked = False
    blocking_ids: set[str] = set()

    for r_i, pt in enumerate(sample_pts):
        vec = pt - cam
        dist_to_tgt = float(np.linalg.norm(vec))
        if dist_to_tgt < 1e-6:
            continue
        direction = vec / dist_to_tgt
        ray_blocked = False
        for oid, omesh in occluders.items():
            locs, _ = _ray_mesh_hits(omesh, cam.reshape(1, 3), direction.reshape(1, 3))
            for loc in locs:
                d_hit = float(np.linalg.norm(loc - cam))
                if 1e-4 < d_hit < dist_to_tgt - 1e-4:
                    ray_blocked = True
                    blocking_ids.add(oid)
                    break
            if ray_blocked:
                break
        if ray_blocked:
            blocked_rays += 1
            if r_i == 0:
                center_blocked = True

    occ_frac = blocked_rays / len(sample_pts)
    passed = (not center_blocked) and (occ_frac <= max_occlusion_frac)
    return {
        "passed": passed,
        "center_blocked": center_blocked,
        "occlusion_fraction": round(occ_frac, 4),
        "blocking_entities": sorted(blocking_ids),
    }


def _grid_astar_connectivity(
    walkable_bounds: dict[str, list[float]],
    obstacles: list[dict[str, list[float]]],
    spawn: list[float],
    goal: list[float],
    cell_m: float = 0.25,
    agent_radius_m: float = HUMANOID_RADIUS_M,
) -> dict[str, Any]:
    """Deterministic 2D Grid A* fallback when recast-navigation-js WASM is unavailable."""
    import heapq

    bmin = walkable_bounds["min"]
    bmax = walkable_bounds["max"]
    nx = max(2, int(math.ceil((bmax[0] - bmin[0]) / cell_m)))
    nz = max(2, int(math.ceil((bmax[2] - bmin[2]) / cell_m)))

    def to_cell(pt: list[float]) -> tuple[int, int]:
        ix = min(nx - 1, max(0, int((pt[0] - bmin[0]) / cell_m)))
        iz = min(nz - 1, max(0, int((pt[2] - bmin[2]) / cell_m)))
        return ix, iz

    blocked = set()
    for obs in obstacles:
        omin, omax = obs["aabb_min"], obs["aabb_max"]
        # Only obstacles overlapping humanoid height block walking
        if omax[1] < bmin[1] + 0.1 or omin[1] > bmin[1] + HUMANOID_HEIGHT_M:
            continue
        x0 = max(0, int(math.floor((omin[0] - agent_radius_m - bmin[0]) / cell_m)))
        x1 = min(nx - 1, int(math.floor((omax[0] + agent_radius_m - bmin[0]) / cell_m)))
        z0 = max(0, int(math.floor((omin[2] - agent_radius_m - bmin[2]) / cell_m)))
        z1 = min(nz - 1, int(math.floor((omax[2] + agent_radius_m - bmin[2]) / cell_m)))
        for ix in range(x0, x1 + 1):
            for iz in range(z0, z1 + 1):
                blocked.add((ix, iz))

    start = to_cell(spawn)
    end = to_cell(goal)
    if start in blocked or end in blocked:
        return {"reachable": False, "backend": "grid_astar_fallback", "waypoint_count": 0, "reason": "ENDPOINT_BLOCKED"}

    pq: list[tuple[float, tuple[int, int]]] = [(0.0, start)]
    g_score: dict[tuple[int, int], float] = {start: 0.0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    neighbors = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]

    while pq:
        _, cur = heapq.heappop(pq)
        if cur == end:
            path_len = 1
            while cur in came_from:
                cur = came_from[cur]
                path_len += 1
            return {"reachable": True, "backend": "grid_astar_fallback", "waypoint_count": path_len, "reason": "OK"}
        for dx, dz in neighbors:
            nb = (cur[0] + dx, cur[1] + dz)
            if not (0 <= nb[0] < nx and 0 <= nb[1] < nz) or nb in blocked:
                continue
            step_cost = math.hypot(dx, dz)
            tentative = g_score[cur] + step_cost
            if tentative < g_score.get(nb, math.inf):
                g_score[nb] = tentative
                came_from[nb] = cur
                h = math.hypot(end[0] - nb[0], end[1] - nb[1])
                heapq.heappush(pq, (tentative + h, nb))

    return {"reachable": False, "backend": "grid_astar_fallback", "waypoint_count": 0, "reason": "NO_PATH"}


def verify_navmesh_connectivity(
    spec: dict[str, Any],
    resolved: dict[str, dict[str, Any]],
    spawn: list[float],
    goal: list[float],
    jump_links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run Linux NavMesh connectivity worker (recast-navigation WASM if installed, else Grid A* fallback)."""
    node_bin = shutil.which("node")
    nm_modules = os.path.join(os.path.dirname(NAVMESH_WORKER_MJS), "node_modules", "recast-navigation")
    if node_bin and os.path.isfile(NAVMESH_WORKER_MJS) and os.path.isdir(nm_modules):
        # Build floor walkable mesh minus floor obstacles, or pass room floor + static box geometry to recast
        rmin = spec["room_bounds_m"]["min"]
        rmax = spec["room_bounds_m"]["max"]
        y = float(rmin[1])
        # Floor quad + obstacles as closed boxes
        meshes = [
            trimesh.creation.box(
                extents=[rmax[0] - rmin[0], 0.2, rmax[2] - rmin[2]],
                transform=trimesh.transformations.translation_matrix(
                    [0.5 * (rmin[0] + rmax[0]), y - 0.1, 0.5 * (rmin[2] + rmax[2])]
                ),
            )
        ]
        for tr in resolved.values():
            if tr.get("support_parent") is None:
                meshes.append(_entity_box_mesh(tr))
        combined = trimesh.util.concatenate(meshes)
        payload = {
            "positions": combined.vertices.flatten().tolist(),
            "indices": combined.faces.flatten().tolist(),
            "spawn": spawn,
            "goal": goal,
            "agent": {"radius": HUMANOID_RADIUS_M, "height": HUMANOID_HEIGHT_M, "stepHeight": 0.4, "maxSlopeDeg": 45.0},
            "jump_links": jump_links or [],
        }
        proc = subprocess.run(
            [node_bin, NAVMESH_WORKER_MJS],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            res = json.loads(proc.stdout.strip().splitlines()[-1])
            res["backend"] = "recast_navigation_wasm"
            return res

    obstacles = [
        {"aabb_min": tr["aabb_min"], "aabb_max": tr["aabb_max"]}
        for tr in resolved.values()
        if tr.get("support_parent") is None
    ]
    return _grid_astar_connectivity(spec["room_bounds_m"], obstacles, spawn, goal)


def run_preflight_suite(
    spec: dict[str, Any],
    resolved: dict[str, dict[str, Any]],
    *,
    jumps: list[dict[str, float]] | None = None,
    doorways: list[dict[str, float]] | None = None,
    camera_checks: list[dict[str, Any]] | None = None,
    nav_query: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """Run all configured deterministic Pre-Flight checks and summarize pass/fail."""
    fail_reasons: list[str] = []

    col = check_collision_and_grounding(spec, resolved)
    if not col["passed"]:
        if col["penetrations"]:
            fail_reasons.append(f"penetration_detected: {col['penetrations']}")
        if col["grounding_failures"]:
            fail_reasons.append(f"grounding_failed: {col['grounding_failures']}")

    jump_results = []
    for jp in jumps or []:
        jr = check_jump_kinematics(**jp)
        jump_results.append(jr)
        if not jr["reachable"]:
            fail_reasons.append(f"{jr['reason']}: {jr['detail']}")

    dw_res = check_doorway_clearance(doorways or [])
    if not dw_res["passed"]:
        fail_reasons.append(f"doorway_clearance_failed: {dw_res['failures']}")

    cam_results = []
    for cc in camera_checks or []:
        cr = check_camera_occlusion(cc["camera_pos"], cc["target_id"], resolved)
        cam_results.append({"target_id": cc["target_id"], **cr})
        if not cr["passed"]:
            fail_reasons.append(f"camera_occlusion_failed({cc['target_id']}): {cr}")

    nav_res = None
    if nav_query:
        nav_res = verify_navmesh_connectivity(spec, resolved, nav_query["spawn"], nav_query["goal"])
        if not nav_res["reachable"]:
            fail_reasons.append(f"navmesh_unreachable: {nav_res}")

    return {
        "passed": len(fail_reasons) == 0,
        "fail_reasons": fail_reasons,
        "collision_and_grounding": col,
        "jumps": jump_results,
        "doorways": dw_res,
        "camera_occlusion": cam_results,
        "navmesh": nav_res,
    }
