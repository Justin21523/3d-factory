#!/usr/bin/env python3
"""Two-stage hybrid deterministic spatial solver (DR-B2 Section 4.2).

Stage 1: Discrete feasibility checks + conflict-core diagnosis + 5cm grid initial seed.
Stage 2: Support DAG topological sort for exact Y elevation + scipy.optimize SLSQP
         continuous zero-collision layout solver (XZ + yaw_only).
"""
from __future__ import annotations

import collections
import math
from typing import Any

import numpy as np
from scipy.optimize import minimize

from .schema import WALL_SIDES, validate_scene_spec


def _rotated_extents_xz(w: float, d: float, yaw: float) -> tuple[float, float]:
    c = abs(math.cos(yaw))
    s = abs(math.sin(yaw))
    return (w * c + d * s) * 0.5, (w * s + d * c) * 0.5


def _box_signed_distance_xz(
    x1: float, z1: float, hx1: float, hz1: float,
    x2: float, z2: float, hx2: float, hz2: float,
) -> float:
    """Signed distance between two axis-aligned XZ footprints (< 0 means overlap/penetration)."""
    dx = abs(x1 - x2) - (hx1 + hx2)
    dz = abs(z1 - z2) - (hz1 + hz2)
    if dx < 0.0 and dz < 0.0:
        return max(dx, dz)  # negative overlap depth
    return math.hypot(max(dx, 0.0), max(dz, 0.0))


def _support_dag_elevations(spec: dict[str, Any]) -> tuple[dict[str, float], dict[str, str | None], list[str]]:
    """Compute exact Y base elevation for every entity via topological sort of support DAG."""
    rmin_y = float(spec["room_bounds_m"]["min"][1])
    entities = {e["id"]: e for e in spec["entities"]}
    parent: dict[str, str | None] = {eid: None for eid in entities}
    support_cids: dict[str, str] = {}
    conflicts: list[str] = []

    for c in spec["constraints"]:
        ctype = c["type"]
        subj = c["subject"]
        if ctype == "on_top_of":
            tgt = c["target"]
            if subj == tgt:
                conflicts.append(c["id"])
                continue
            if parent[subj] is not None and parent[subj] != tgt:
                conflicts.extend([support_cids[subj], c["id"]])
            parent[subj] = tgt
            support_cids[subj] = c["id"]
        elif ctype == "grounded_on":
            tgt = c.get("target", "floor")
            if tgt != "floor":
                parent[subj] = tgt
                support_cids[subj] = c["id"]

    # Detect cycles via Kahn's algorithm
    children: dict[str, list[str]] = collections.defaultdict(list)
    indeg: dict[str, int] = {eid: 0 for eid in entities}
    for eid, sup in parent.items():
        if sup is not None:
            children[sup].append(eid)
            indeg[eid] += 1

    q = collections.deque([eid for eid, deg in indeg.items() if deg == 0])
    elev: dict[str, float] = {}
    visited = 0
    while q:
        cur = q.popleft()
        visited += 1
        sup = parent[cur]
        if sup is None:
            elev[cur] = rmin_y
        else:
            sup_h = float(entities[sup]["size_m"][1])
            elev[cur] = elev[sup] + sup_h
        for ch in children[cur]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                q.append(ch)

    if visited != len(entities):
        for eid, deg in indeg.items():
            if deg > 0 and eid in support_cids:
                conflicts.append(support_cids[eid])

    return elev, parent, sorted(set(conflicts))


def check_stage1_feasibility(spec: dict[str, Any]) -> dict[str, Any]:
    """Stage 1: Discrete feasibility checks & conflict-core diagnosis."""
    validate_scene_spec(spec)
    rmin = [float(v) for v in spec["room_bounds_m"]["min"]]
    rmax = [float(v) for v in spec["room_bounds_m"]["max"]]
    room_w = rmax[0] - rmin[0]
    room_h = rmax[1] - rmin[1]
    room_d = rmax[2] - rmin[2]
    room_diag = math.hypot(room_w, room_d)

    entities = {e["id"]: e for e in spec["entities"]}
    conflicts: set[str] = set()
    diagnostics: list[str] = []

    elev, parent, dag_conflicts = _support_dag_elevations(spec)
    for cid in dag_conflicts:
        conflicts.add(cid)
        diagnostics.append(f"Support DAG cycle or conflicting support in constraint '{cid}'")

    zone_cids = [c["id"] for c in spec["constraints"] if c["type"] == "within_zone"]
    if not zone_cids:
        zone_cids = ["room_bounds_m"]

    # Individual entity bounds + stacked height check
    for eid, ent in entities.items():
        w, h, d = (float(x) for x in ent["size_m"])
        if min(w, d) > max(room_w, room_d) or max(w, d) > max(room_w, room_d):
            if w > room_w + 1e-6 or d > room_d + 1e-6:
                conflicts.update(zone_cids)
                diagnostics.append(f"Entity '{eid}' footprint ({w}x{d}m) exceeds room ({room_w}x{room_d}m)")
        if eid in elev:
            top_y = elev[eid] + h
            if top_y > rmax[1] + 1e-6:
                conflicts.update(zone_cids)
                diagnostics.append(f"Entity '{eid}' top Y ({top_y:.2f}m) exceeds room height ({rmax[1]:.2f}m)")

    # Total footprint area check for floor-level entities
    floor_area = room_w * room_d
    ground_area = sum(
        float(ent["size_m"][0]) * float(ent["size_m"][2])
        for eid, ent in entities.items()
        if parent.get(eid) is None
    )
    if ground_area > floor_area + 1e-6:
        conflicts.update(zone_cids)
        diagnostics.append(f"Total floor footprint ({ground_area:.2f}m^2) exceeds room area ({floor_area:.2f}m^2)")

    # Per-constraint feasibility checks
    wall_assignments: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for c in spec["constraints"]:
        cid = c["id"]
        ctype = c["type"]
        subj = c["subject"]

        if ctype == "flush_against":
            wall = c["target"]
            gap = float(c.get("gap_m", 0.0))
            wall_assignments[subj].append((wall, cid))
            if gap < 0 or gap >= min(room_w, room_d):
                conflicts.add(cid)
                diagnostics.append(f"Constraint '{cid}': flush_against gap_m={gap} impossible for room")

        elif ctype == "on_top_of":
            tgt = c["target"]
            margin = float(c.get("margin_m", 0.0))
            sw, _, sd = (float(x) for x in entities[subj]["size_m"])
            tw, _, td = (float(x) for x in entities[tgt]["size_m"])
            if sw + 2 * margin > tw + 1e-6 or sd + 2 * margin > td + 1e-6:
                conflicts.add(cid)
                diagnostics.append(
                    f"Constraint '{cid}': '{subj}' ({sw}x{sd}m, margin={margin}) does not fit on '{tgt}' ({tw}x{td}m)"
                )

        elif ctype == "min_clearance":
            min_m = float(c["min_m"])
            if min_m > room_diag:
                conflicts.add(cid)
                conflicts.update(zone_cids)
                diagnostics.append(
                    f"Constraint '{cid}': min_clearance={min_m}m exceeds room diagonal ({room_diag:.2f}m)"
                )

        elif ctype == "facing":
            dist_range = c.get("dist_m", [0.4, 0.8])
            if isinstance(dist_range, (int, float)):
                d_min = d_max = float(dist_range)
            else:
                d_min, d_max = float(dist_range[0]), float(dist_range[1])
            if d_min < 0 or d_max < d_min or d_min > room_diag:
                conflicts.add(cid)
                diagnostics.append(f"Constraint '{cid}': invalid/impossible facing dist_m={dist_range}")

    # Opposite walls simultaneously for one object smaller than room
    for eid, entries in wall_assignments.items():
        walls = {w for w, _ in entries}
        cids = [cid for _, cid in entries]
        ew, _, ed = (float(x) for x in entities[eid]["size_m"])
        if ("wall_north" in walls and "wall_south" in walls) and abs(ed - room_d) > 1e-3:
            conflicts.update(cids)
            diagnostics.append(f"Entity '{eid}' cannot be flush_against both wall_north and wall_south")
        if ("wall_west" in walls and "wall_east" in walls) and abs(ew - room_w) > 1e-3:
            conflicts.update(cids)
            diagnostics.append(f"Entity '{eid}' cannot be flush_against both wall_west and wall_east")

    return {
        "feasible": len(conflicts) == 0,
        "conflict_ids": sorted(conflicts),
        "diagnostics": diagnostics,
        "elevations": elev,
        "support_parent": parent,
    }


def _discrete_grid_seed(
    spec: dict[str, Any],
    elev: dict[str, float],
    parent: dict[str, str | None],
    grid_step: float = 0.05,
) -> dict[str, tuple[float, float, float]]:
    """5cm discrete grid non-overlapping seed for floor entities, then stack children."""
    rmin = [float(v) for v in spec["room_bounds_m"]["min"]]
    rmax = [float(v) for v in spec["room_bounds_m"]["max"]]
    entities = {e["id"]: e for e in spec["entities"]}
    placed: dict[str, tuple[float, float, float]] = {}

    # Order floor entities largest footprint first
    floor_ids = sorted(
        [eid for eid, sup in parent.items() if sup is None],
        key=lambda eid: float(entities[eid]["size_m"][0]) * float(entities[eid]["size_m"][2]),
        reverse=True,
    )

    for eid in floor_ids:
        w, _, d = (float(x) for x in entities[eid]["size_m"])
        hx, hz = w * 0.5, d * 0.5
        xs = np.arange(rmin[0] + hx, rmax[0] - hx + 1e-9, max(grid_step, 0.25))
        zs = np.arange(rmin[2] + hz, rmax[2] - hz + 1e-9, max(grid_step, 0.25))
        best_pos = ((rmin[0] + rmax[0]) * 0.5, (rmin[2] + rmax[2]) * 0.5, 0.0)
        found = False
        for z in zs:
            for x in xs:
                ok = True
                for pid, (px, pz, _) in placed.items():
                    pw, _, pd = (float(v) for v in entities[pid]["size_m"])
                    if _box_signed_distance_xz(float(x), float(z), hx, hz, px, pz, pw * 0.5, pd * 0.5) < 0.05:
                        ok = False
                        break
                if ok:
                    best_pos = (float(x), float(z), 0.0)
                    found = True
                    break
            if found:
                break
        placed[eid] = best_pos

    # Place stacked entities at their parent's center
    for eid in entities:
        if eid not in placed:
            cur = eid
            chain = [cur]
            while parent[cur] is not None and parent[cur] not in placed:
                cur = parent[cur]  # type: ignore[assignment]
                chain.append(cur)
            root_pos = placed.get(parent[cur] or "", ((rmin[0] + rmax[0]) * 0.5, (rmin[2] + rmax[2]) * 0.5, 0.0))
            for item in reversed(chain):
                placed[item] = root_pos
    return placed


def solve_scene(
    spec: dict[str, Any],
    initial_positions: dict[str, list[float] | tuple[float, ...]] | None = None,
    restarts: int = 4,
) -> dict[str, Any]:
    """Run two-stage hybrid solver on a declarative scene DSL spec."""
    stage1 = check_stage1_feasibility(spec)
    if not stage1["feasible"]:
        return {
            "converged": False,
            "feasible": False,
            "conflict_ids": stage1["conflict_ids"],
            "diagnostics": stage1["diagnostics"],
            "final_loss": None,
            "resolved_transforms": {},
        }

    rmin = [float(v) for v in spec["room_bounds_m"]["min"]]
    rmax = [float(v) for v in spec["room_bounds_m"]["max"]]
    entities = spec["entities"]
    ent_map = {e["id"]: e for e in entities}
    eids = [e["id"] for e in entities]
    idx_of = {eid: i for i, eid in enumerate(eids)}
    elev: dict[str, float] = stage1["elevations"]
    parent: dict[str, str | None] = stage1["support_parent"]
    constraints = spec["constraints"]

    # Non-supporting entity pairs (stacked children share footprint with parent, not penalized against parent)
    def is_support_pair(a: str, b: str) -> bool:
        cur = a
        while parent[cur] is not None:
            if parent[cur] == b:
                return True
            cur = parent[cur]  # type: ignore[assignment]
        cur = b
        while parent[cur] is not None:
            if parent[cur] == a:
                return True
            cur = parent[cur]  # type: ignore[assignment]
        return False

    collision_pairs: list[tuple[str, str]] = []
    for i in range(len(eids)):
        for j in range(i + 1, len(eids)):
            a, b = eids[i], eids[j]
            if not is_support_pair(a, b):
                collision_pairs.append((a, b))

    # Fixed orientation hint: if flush_against wall_north, yaw=0 faces +Z (south into room)
    def build_loss_fn(soft_weight: float = 1.0):
        def loss(vec: np.ndarray) -> float:
            total = 0.0
            state: dict[str, tuple[float, float, float, float, float]] = {}
            for eid in eids:
                i = idx_of[eid]
                x = float(vec[3 * i])
                z = float(vec[3 * i + 1])
                yaw = float(vec[3 * i + 2])
                w, _, d = (float(v) for v in ent_map[eid]["size_m"])
                hx, hz = _rotated_extents_xz(w, d, yaw)
                state[eid] = (x, z, yaw, hx, hz)

            # 1. Room bounds
            for eid in eids:
                x, z, _yaw, hx, hz = state[eid]
                total += 100.0 * max(0.0, (rmin[0] + hx) - x) ** 2
                total += 100.0 * max(0.0, x - (rmax[0] - hx)) ** 2
                total += 100.0 * max(0.0, (rmin[2] + hz) - z) ** 2
                total += 100.0 * max(0.0, z - (rmax[2] - hz)) ** 2

            # 2. Pairwise non-overlap (XZ signed distance >= 0)
            for a, b in collision_pairs:
                xa, za, _, hxa, hza = state[a]
                xb, zb, _, hxb, hzb = state[b]
                sd = _box_signed_distance_xz(xa, za, hxa, hza, xb, zb, hxb, hzb)
                if sd < 0.0:
                    total += 200.0 * (sd ** 2)

            # 3. Declarative constraints
            for c in constraints:
                ctype = c["type"]
                subj = c["subject"]
                if ctype == "flush_against":
                    x, z, yaw, hx, hz = state[subj]
                    gap = float(c.get("gap_m", 0.0))
                    wall = c["target"]
                    if wall == "wall_north":
                        total += 150.0 * ((z - hz) - (rmin[2] + gap)) ** 2
                        total += 5.0 * (math.sin(yaw * 0.5) ** 2)
                    elif wall == "wall_south":
                        total += 150.0 * ((rmax[2] - gap) - (z + hz)) ** 2
                        total += 5.0 * (math.cos(yaw * 0.5) ** 2)
                    elif wall == "wall_west":
                        total += 150.0 * ((x - hx) - (rmin[0] + gap)) ** 2
                    elif wall == "wall_east":
                        total += 150.0 * ((rmax[0] - gap) - (x + hx)) ** 2

                elif ctype == "on_top_of":
                    xs, zs, _, hxs, hzs = state[subj]
                    xt, zt, _, hxt, hzt = state[c["target"]]
                    margin = float(c.get("margin_m", 0.0))
                    total += 120.0 * max(0.0, (xt - hxt + margin) - (xs - hxs)) ** 2
                    total += 120.0 * max(0.0, (xs + hxs) - (xt + hxt - margin)) ** 2
                    total += 120.0 * max(0.0, (zt - hzt + margin) - (zs - hzs)) ** 2
                    total += 120.0 * max(0.0, (zs + hzs) - (zt + hzt - margin)) ** 2

                elif ctype == "facing":
                    xs, zs, yaws, hxs, hzs = state[subj]
                    xt, zt, yawt, hxt, hzt = state[c["target"]]
                    dist_range = c.get("dist_m", [0.4, 0.8])
                    if isinstance(dist_range, (int, float)):
                        d_min = d_max = float(dist_range)
                    else:
                        d_min, d_max = float(dist_range[0]), float(dist_range[1])

                    # Place subject in front of target (+Z in target's local frame) and aligned along X
                    fx = math.sin(yawt)
                    fz = math.cos(yawt)
                    rx, rz = xs - xt, zs - zt
                    proj_front = rx * fx + rz * fz
                    proj_lat = -rx * fz + rz * fx
                    gap_front = proj_front - (hxt + hzs) if abs(fz) >= abs(fx) else proj_front - (hzt + hxs)
                    total += 120.0 * max(0.0, d_min - gap_front) ** 2
                    total += 120.0 * max(0.0, gap_front - d_max) ** 2
                    total += 40.0 * (proj_lat ** 2)
                    # Facing toward target: local +Z points from subject to target
                    desired_yaw = math.atan2(xt - xs, zt - zs)
                    total += 20.0 * (1.0 - math.cos(yaws - desired_yaw))

                elif ctype == "min_clearance":
                    xs, zs, _, hxs, hzs = state[subj]
                    min_m = float(c["min_m"])
                    tgts = c["target"]
                    tgt_list = [tgts] if isinstance(tgts, str) else list(tgts)
                    for t in tgt_list:
                        xt, zt, _, hxt, hzt = state[t]
                        sd = _box_signed_distance_xz(xs, zs, hxs, hzs, xt, zt, hxt, hzt)
                        if sd < min_m:
                            total += 150.0 * ((min_m - sd) ** 2)

            # Small yaw regularization so boxes remain orthogonal unless facing requires otherwise
            for eid in eids:
                _, _, yaw, _, _ = state[eid]
                total += soft_weight * 1e-4 * (math.sin(2.0 * yaw) ** 2)

            return float(total)

        return loss

    loss_fn = build_loss_fn()

    # Build bounds for optimizer
    bounds = []
    for eid in eids:
        w, _, d = (float(v) for v in ent_map[eid]["size_m"])
        rmin_half = min(w, d) * 0.5
        bounds.append((rmin[0] + rmin_half, rmax[0] - rmin_half))
        bounds.append((rmin[2] + rmin_half, rmax[2] - rmin_half))
        bounds.append((-math.pi, math.pi))

    # Candidate starts: user-supplied initial_positions (if given) + discrete grid seed + deterministic restarts
    seeds: list[np.ndarray] = []
    grid_seed = _discrete_grid_seed(spec, elev, parent)
    if initial_positions:
        v0 = []
        for eid in eids:
            if eid in initial_positions:
                p = initial_positions[eid]
                v0.extend([float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0])
            else:
                gx, gz, gyaw = grid_seed[eid]
                v0.extend([gx, gz, gyaw])
        seeds.append(np.array(v0, dtype=float))

    v_grid = []
    for eid in eids:
        gx, gz, gyaw = grid_seed[eid]
        v_grid.extend([gx, gz, gyaw])
    seeds.append(np.array(v_grid, dtype=float))

    rng = np.random.default_rng(42)
    for _ in range(max(1, restarts)):
        vr = []
        for eid in eids:
            w, _, d = (float(v) for v in ent_map[eid]["size_m"])
            m = max(w, d) * 0.5
            x_lo = min(rmin[0] + m, (rmin[0] + rmax[0]) * 0.5)
            x_hi = max(rmax[0] - m, (rmin[0] + rmax[0]) * 0.5)
            z_lo = min(rmin[2] + m, (rmin[2] + rmax[2]) * 0.5)
            z_hi = max(rmax[2] - m, (rmin[2] + rmax[2]) * 0.5)
            vr.extend([float(rng.uniform(x_lo, x_hi)), float(rng.uniform(z_lo, z_hi)), 0.0])
        seeds.append(np.array(vr, dtype=float))

    best_vec = seeds[0]
    best_loss = float("inf")
    for s in seeds:
        res = minimize(
            loss_fn,
            s,
            method="SLSQP",
            bounds=bounds,
            options={"maxiter": 600, "ftol": 1e-12},
        )
        val = float(res.fun)
        if val < best_loss:
            best_loss = val
            best_vec = res.x
        if best_loss <= 1e-9:
            break

    # Assemble resolved transforms
    resolved: dict[str, dict[str, Any]] = {}
    for eid in eids:
        i = idx_of[eid]
        x = float(best_vec[3 * i])
        z = float(best_vec[3 * i + 1])
        yaw = float(best_vec[3 * i + 2])
        w, h, d = (float(v) for v in ent_map[eid]["size_m"])
        hx, hz = _rotated_extents_xz(w, d, yaw)
        y_base = elev[eid]
        resolved[eid] = {
            "asset": ent_map[eid]["asset"],
            "position_m": [round(x, 6), round(y_base, 6), round(z, 6)],
            "yaw_rad": round(yaw, 6),
            "size_m": [w, h, d],
            "aabb_min": [round(x - hx, 6), round(y_base, 6), round(z - hz, 6)],
            "aabb_max": [round(x + hx, 6), round(y_base + h, 6), round(z + hz, 6)],
            "support_parent": parent[eid],
        }

    return {
        "converged": best_loss < 1e-4,
        "feasible": True,
        "conflict_ids": [],
        "diagnostics": [],
        "final_loss": float(best_loss),
        "resolved_transforms": resolved,
    }
