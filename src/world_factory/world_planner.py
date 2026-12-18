#!/usr/bin/env python3
"""Deterministic semantic world blueprint planner (Module M-D, Part 1).

Strictly forbids LLM-generated 3D coordinates (x, y, z). R9700 :8082 only
compiles natural-language prompts into semantic themes, building roles, NPC
archetypes, and lighting mood; all heightfields, A* roads, Lipschitz grade
envelopes, OBB building lots, and fog/lighting math are deterministic.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_REGISTRY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "metric_registry.json")
DEFAULT_LLM_ENDPOINT = os.environ.get("WORLD_PLANNER_LLM_URL", "http://127.0.0.1:8082/v1/chat/completions")
DEFAULT_WORLDS_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "artifacts",
    "worlds",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_metric_registry(path: str = DEFAULT_REGISTRY_PATH) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def slugify_world_id(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "").strip().lower()).strip("_")
    return (s[:40] or "embervale_world")


def _strip_any_coordinates(obj: Any) -> Any:
    """Hard guardrail: strip any LLM-hallucinated 3D coordinate keys."""
    forbidden = {"x", "y", "z", "pos", "position", "coords", "coordinates", "xyz", "location"}
    if isinstance(obj, dict):
        return {k: _strip_any_coordinates(v) for k, v in obj.items() if str(k).lower() not in forbidden}
    if isinstance(obj, list):
        return [_strip_any_coordinates(v) for v in obj]
    return obj


def _default_semantic_spec(prompt: str) -> dict[str, Any]:
    p_low = (prompt or "").lower()
    is_snow = any(k in p_low for k in ("snow", "frost", "winter", "雪", "冰"))
    biome = "alpine_crossroads" if is_snow else "temperate_highland_crossroads"
    return {
        "theme": prompt.strip() or "Embervale Crossroads Frontier Town",
        "biome": biome,
        "districts": ["Central Crossroads Plaza", "North Guild Quarter", "East Artisan Row", "South Watchpost"],
        "buildings": [
            {"lot_id": "lot_guild_hall", "role": "guild_hall", "query": "stone wall arch medieval guild hall", "footprint_m": [12.0, 8.0]},
            {"lot_id": "lot_blacksmith", "role": "smith_workshop", "query": "stone wall arch forge workshop", "footprint_m": [8.0, 8.0]},
            {"lot_id": "lot_tavern", "role": "inn_tavern", "query": "stone wall arch tavern inn", "footprint_m": [12.0, 8.0]},
            {"lot_id": "lot_watchtower", "role": "watchtower", "query": "stone wall arch guard tower", "footprint_m": [8.0, 8.0]},
            {"lot_id": "lot_arcane_study", "role": "arcane_sanctum", "query": "stone wall arch arcane tower", "footprint_m": [8.0, 8.0]},
            {"lot_id": "lot_market_stall", "role": "market_depot", "query": "iron chest smoke market supply", "footprint_m": [8.0, 8.0]},
        ],
        "npcs": [
            {"npc_id": "npc_adventurer_hero", "preferred_asset": "hero_m12d_upgraded", "role": "player_adventurer", "behavior": "plaza_and_main_road_patrol"},
            {"npc_id": "npc_chibifox_guard", "preferred_asset": "chibifox_v23", "role": "plaza_sentinel", "behavior": "central_plaza_loop"},
            {"npc_id": "npc_wizard_sage", "preferred_asset": "wizard_v23", "role": "sanctum_mage", "behavior": "east_sanctum_patrol"},
        ],
        "atmosphere": {
            "sky_top_hex": "#284b7a",
            "sky_horizon_hex": "#c9d9e8" if is_snow else "#d8cbb8",
            "fog_color_hex": "#c6d4e0" if is_snow else "#cfd6dc",
            "sun_elevation_deg": 38.0,
            "sun_azimuth_deg": 132.0,
        },
    }


def parse_semantic_world_prompt(
    prompt: str,
    *,
    use_llm: bool = True,
    llm_endpoint: str = DEFAULT_LLM_ENDPOINT,
) -> tuple[dict[str, Any], str]:
    """Compile prompt into semantic world spec without any 3D coordinates."""
    fallback = _default_semantic_spec(prompt)
    if not use_llm:
        return fallback, "deterministic_offline"
    try:
        sys_msg = (
            "You are a game world semantic compiler. Return ONLY valid JSON with keys: "
            "theme (string), biome (string), districts (list of 3-4 strings), "
            "buildings (list of 6 objects with lot_id, role, query), "
            "atmosphere (sky_top_hex, sky_horizon_hex, fog_color_hex, sun_elevation_deg, sun_azimuth_deg). "
            "NEVER output x, y, z coordinates or positions."
        )
        payload = json.dumps(
            {
                "model": "llm-local/iq3s",
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": f"Compile 3D world semantic blueprint for: {prompt}"},
                ],
                "temperature": 0.2,
                # P3-9：iq3s 預設會先輸出 thinking，450 token／8 s 必定逾時而回退（smoke 實測 planner_source=deterministic_fallback_offline）；
                # 與 VLM 審計相同，關閉 thinking 並放寬上限。
                "max_tokens": 1024,
                "chat_template_kwargs": {"enable_thinking": False},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            llm_endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.DOTALL)
        if not m:
            return fallback, "deterministic_fallback_parse"
        parsed = _strip_any_coordinates(json.loads(m.group(0)))
        if not isinstance(parsed, dict):
            return fallback, "deterministic_fallback_type"
        merged = dict(fallback)
        for k in ("theme", "biome", "districts"):
            if parsed.get(k):
                merged[k] = parsed[k]
        if isinstance(parsed.get("atmosphere"), dict):
            merged["atmosphere"] = {**fallback["atmosphere"], **parsed["atmosphere"]}
        if isinstance(parsed.get("buildings"), list) and len(parsed["buildings"]) >= 6:
            cleaned_b = []
            for idx, b in enumerate(parsed["buildings"][:6]):
                base_b = fallback["buildings"][idx]
                if isinstance(b, dict):
                    cleaned_b.append(
                        {
                            "lot_id": str(b.get("lot_id") or base_b["lot_id"]),
                            "role": str(b.get("role") or base_b["role"]),
                            "query": str(b.get("query") or base_b["query"]),
                            "footprint_m": base_b["footprint_m"],
                        }
                    )
            if len(cleaned_b) == 6:
                merged["buildings"] = cleaned_b
        return merged, "llm-local/iq3s"
    except Exception:
        return fallback, "deterministic_fallback_offline"


def generate_base_heightfield(world_size_m: float = 512.0, resolution: int = 513, seed: int = 42) -> np.ndarray:
    """Generate smooth deterministic 513x513 heightfield (meters, float32)."""
    rng = np.random.default_rng(seed)
    p1, p2, p3 = rng.uniform(0.0, 2.0 * math.pi, size=3)
    half = world_size_m * 0.5
    xs = np.linspace(-half, half, resolution, dtype=np.float64)
    ys = np.linspace(-half, half, resolution, dtype=np.float64)
    xx, yy = np.meshgrid(xs, ys, indexing="xy")  # row=y, col=x
    r = np.sqrt(xx * xx + yy * yy)

    # Gentle rolling terrain (~1.5m near crossroads, rising smoothly to ~11m near outer hills)
    macro = 2.2 * np.sin(xx * 0.014 + p1) * np.cos(yy * 0.013 + p2)
    meso = 0.85 * np.sin((xx + yy) * 0.028 + p3) + 0.55 * np.cos((xx - yy) * 0.033 + p1)
    bowl = np.clip((r - 36.0) / (half * 0.85), 0.0, 1.0) ** 1.6 * 7.5
    plaza_blend = np.clip((r - 24.0) / 30.0, 0.0, 1.0)
    h = 2.0 + (macro + meso) * (0.25 + 0.75 * plaza_blend) + bowl
    return h.astype(np.float32)


def sample_heightfield(hf: np.ndarray, x: float, y: float, world_size_m: float = 512.0) -> float:
    """Bilinear sample of heightfield at centered world (x, y)."""
    n = hf.shape[0]
    half = world_size_m * 0.5
    u = np.clip((x + half) / world_size_m, 0.0, 1.0) * (n - 1)
    v = np.clip((y + half) / world_size_m, 0.0, 1.0) * (n - 1)
    c0 = int(math.floor(u))
    r0 = int(math.floor(v))
    c1 = min(c0 + 1, n - 1)
    r1 = min(r0 + 1, n - 1)
    fx = u - c0
    fy = v - r0
    h00 = float(hf[r0, c0])
    h10 = float(hf[r0, c1])
    h01 = float(hf[r1, c0])
    h11 = float(hf[r1, c1])
    return (h00 * (1 - fx) + h10 * fx) * (1 - fy) + (h01 * (1 - fx) + h11 * fx) * fy


def _astar_road_polyline(
    hf: np.ndarray,
    start_xy: tuple[float, float],
    end_xy: tuple[float, float],
    *,
    world_size_m: float = 512.0,
    grid_n: int = 129,
) -> list[tuple[float, float, float]]:
    """Slope-penalized A* path on coarse grid, returning [(x, y, z), ...]."""
    half = world_size_m * 0.5
    cell_m = world_size_m / (grid_n - 1)

    def to_idx(xy: tuple[float, float]) -> tuple[int, int]:
        gx = int(round(np.clip((xy[0] + half) / cell_m, 0, grid_n - 1)))
        gy = int(round(np.clip((xy[1] + half) / cell_m, 0, grid_n - 1)))
        return gx, gy

    def to_xy(gx: int, gy: int) -> tuple[float, float]:
        return -half + gx * cell_m, -half + gy * cell_m

    s_idx = to_idx(start_xy)
    e_idx = to_idx(end_xy)
    open_heap: list[tuple[float, tuple[int, int]]] = [(0.0, s_idx)]
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    g_score: dict[tuple[int, int], float] = {s_idx: 0.0}
    neighbors = [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)]

    while open_heap:
        _, cur = heapq.heappop(open_heap)
        if cur == e_idx:
            break
        cx, cy = to_xy(*cur)
        cz = sample_heightfield(hf, cx, cy, world_size_m)
        for dx, dy in neighbors:
            nx_i, ny_i = cur[0] + dx, cur[1] + dy
            if not (0 <= nx_i < grid_n and 0 <= ny_i < grid_n):
                continue
            step_len = cell_m * (math.sqrt(2.0) if dx != 0 and dy != 0 else 1.0)
            nx_w, ny_w = to_xy(nx_i, ny_i)
            nz = sample_heightfield(hf, nx_w, ny_w, world_size_m)
            slope = abs(nz - cz) / max(step_len, 1e-6)
            penalty = 1.0 + 18.0 * (slope * slope) + (50.0 if slope > 0.14 else 0.0)
            tentative = g_score[cur] + step_len * penalty
            nxt = (nx_i, ny_i)
            if tentative < g_score.get(nxt, float("inf")):
                came_from[nxt] = cur
                g_score[nxt] = tentative
                h_est = math.hypot((e_idx[0] - nx_i) * cell_m, (e_idx[1] - ny_i) * cell_m)
                heapq.heappush(open_heap, (tentative + h_est, nxt))

    path_idx = [e_idx]
    while path_idx[-1] in came_from:
        path_idx.append(came_from[path_idx[-1]])
    path_idx.reverse()

    # Subsample slightly to ~8m segments while keeping exact endpoints
    pts = [to_xy(gx, gy) for gx, gy in path_idx]
    if len(pts) > 2:
        pts[0] = start_xy
        pts[-1] = end_xy
    return [(x, y, sample_heightfield(hf, x, y, world_size_m)) for x, y in pts]


def project_lipschitz_grade(
    points: list[tuple[float, float, float]],
    *,
    max_grade: float,
    anchor_start_z: float | None = None,
    anchor_end_z: float | None = None,
) -> tuple[list[tuple[float, float, float]], float]:
    """Bidirectional Lipschitz grade envelope projection ensuring |dz|/ds <= max_grade."""
    if len(points) < 2:
        return list(points), 0.0
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [float(p[2]) for p in points]
    if anchor_start_z is not None:
        zs[0] = float(anchor_start_z)
    if anchor_end_z is not None:
        zs[-1] = float(anchor_end_z)
    ds_list = [max(math.hypot(xs[i + 1] - xs[i], ys[i + 1] - ys[i]), 1e-6) for i in range(len(points) - 1)]

    # Iterative bidirectional projection (converges cleanly even when both ends are anchored)
    eps_margin = max_grade * 0.995  # safety margin against float rounding
    for _ in range(12):
        for i, ds in enumerate(ds_list):
            limit = ds * eps_margin
            if zs[i + 1] > zs[i] + limit:
                zs[i + 1] = zs[i] + limit
            elif zs[i + 1] < zs[i] - limit:
                zs[i + 1] = zs[i] - limit
        if anchor_end_z is not None:
            zs[-1] = float(anchor_end_z)
        for i in range(len(ds_list) - 1, -1, -1):
            limit = ds_list[i] * eps_margin
            if zs[i] > zs[i + 1] + limit:
                zs[i] = zs[i + 1] + limit
            elif zs[i] < zs[i + 1] - limit:
                zs[i] = zs[i + 1] - limit
        if anchor_start_z is not None:
            zs[0] = float(anchor_start_z)

    out = [(round(xs[i], 4), round(ys[i], 4), round(zs[i], 6)) for i in range(len(points))]
    max_obs = 0.0
    for i in range(len(out) - 1):
        ds = math.hypot(out[i + 1][0] - out[i][0], out[i + 1][1] - out[i][1])
        if ds > 1e-6:
            max_obs = max(max_obs, abs(out[i + 1][2] - out[i][2]) / ds)
    return out, round(max_obs, 6)


def compute_lighting_preset(atmosphere: dict[str, Any], visibility_distance_m: float = 400.0) -> dict[str, Any]:
    """Compute cross-engine aligned fog densities & AgX tonemapping preset."""
    d_vis = max(float(visibility_distance_m), 10.0)
    godot_exp = round(math.log(50.0) / d_vis, 6)  # 0.009780 at 400m
    threejs_exp2 = round(math.sqrt(math.log(50.0)) / d_vis, 6)  # 0.004945 at 400m
    return {
        "schema_version": "1.0.0",
        "visibility_distance_m": d_vis,
        "tonemap": "AgX",
        "exposure": 1.0,
        "godot_exp_density": godot_exp,
        "threejs_exp2_density": threejs_exp2,
        "sky_top_hex": atmosphere.get("sky_top_hex", "#284b7a"),
        "sky_horizon_hex": atmosphere.get("sky_horizon_hex", "#d8cbb8"),
        "fog_color_hex": atmosphere.get("fog_color_hex", "#cfd6dc"),
        "sun_elevation_deg": float(atmosphere.get("sun_elevation_deg", 38.0)),
        "sun_azimuth_deg": float(atmosphere.get("sun_azimuth_deg", 132.0)),
        "sun_energy": 2.4,
        "ambient_energy": 0.45,
    }


def plan_world_blueprint(
    prompt: str,
    *,
    world_id: str | None = None,
    world_size_m: float = 512.0,
    chunk_size_m: float = 64.0,
    seed: int = 42,
    license_profile: str = "personal_unrestricted",
    use_llm: bool = True,
    worlds_root: str = DEFAULT_WORLDS_ROOT,
) -> dict[str, Any]:
    """Generate deterministic world_blueprint.json, lighting_preset.json, and base_heightfield.npy."""
    reg = load_metric_registry()
    wid = slugify_world_id(world_id or prompt)
    world_dir = os.path.join(os.path.abspath(worlds_root), wid)
    os.makedirs(world_dir, exist_ok=True)

    sem, planner_source = parse_semantic_world_prompt(prompt, use_llm=use_llm)
    hf = generate_base_heightfield(world_size_m=world_size_m, resolution=513, seed=seed)
    hf_path = os.path.join(world_dir, "base_heightfield.npy")
    np.save(hf_path, hf)

    plaza_r = float(reg["doorway_and_roads"]["central_plaza_radius_m"])
    plaza_z = round(sample_heightfield(hf, 0.0, 0.0, world_size_m), 6)

    main_max_g = float(reg["doorway_and_roads"]["main_road_max_grade"])
    side_max_g = float(reg["doorway_and_roads"]["side_road_max_grade"])
    pad_offset = float(reg["modular_building"]["pad_above_road_m"])

    # 4 main crossroads arteries radiating from plaza + 2 side roads
    road_specs = [
        ("road_north", "main", (0.0, plaza_r - 2.0), (0.0, 200.0), 7.0, main_max_g),
        ("road_south", "main", (0.0, -(plaza_r - 2.0)), (0.0, -200.0), 7.0, main_max_g),
        ("road_east", "main", (plaza_r - 2.0, 0.0), (200.0, 0.0), 7.0, main_max_g),
        ("road_west", "main", (-(plaza_r - 2.0), 0.0), (-200.0, 0.0), 7.0, main_max_g),
        ("road_ne_side", "side", (48.0, 0.0), (112.0, 96.0), 4.0, side_max_g),
        ("road_sw_side", "side", (-48.0, 0.0), (-112.0, -96.0), 4.0, side_max_g),
    ]
    roads: list[dict[str, Any]] = []
    for rid, rtype, s_xy, e_xy, width_m, max_g in road_specs:
        raw_pts = _astar_road_polyline(hf, s_xy, e_xy, world_size_m=world_size_m)
        anchor_s = plaza_z if rtype == "main" else None
        proj_pts, obs_grade = project_lipschitz_grade(raw_pts, max_grade=max_g, anchor_start_z=anchor_s)
        roads.append(
            {
                "road_id": rid,
                "road_type": rtype,
                "width_m": width_m,
                "max_allowed_grade": max_g,
                "max_observed_grade": obs_grade,
                "points": [{"x": p[0], "y": p[1], "z": p[2]} for p in proj_pts],
            }
        )

    def _road_z_near(rx: float, ry: float) -> float:
        best_d = float("inf")
        best_z = plaza_z
        for rd in roads:
            for pt in rd["points"]:
                d = math.hypot(pt["x"] - rx, pt["y"] - ry)
                if d < best_d:
                    best_d = d
                    best_z = float(pt["z"])
        return best_z

    # Deterministic OBB building lots flanking plaza & main roads (zero overlap, door_apron facing road)
    lot_placements = [
        (-16.0, 42.0, 0.0),        # facing +X toward road_north
        (16.0, 62.0, math.pi),     # facing -X toward road_north
        (44.0, 16.0, -math.pi / 2),  # facing -Y toward road_east
        (68.0, -16.0, math.pi / 2),  # facing +Y toward road_east
        (-44.0, -16.0, math.pi / 2), # facing +Y toward road_west
        (16.0, -46.0, math.pi),    # facing -X toward road_south
    ]
    buildings_meta = sem["buildings"][:6]
    building_lots: list[dict[str, Any]] = []
    apron_w, apron_d = reg["doorway_and_roads"]["door_apron_m"]
    for idx, b in enumerate(buildings_meta):
        lx, ly, yaw = lot_placements[idx]
        fw, fd = b.get("footprint_m", [8.0, 8.0])
        z_road = _road_z_near(lx, ly)
        z_pad = round(z_road + pad_offset, 6)
        # Door faces local +X rotated by yaw
        dx = math.cos(yaw)
        dy = math.sin(yaw)
        apron_cx = round(lx + dx * (fw * 0.5 + apron_d * 0.5), 4)
        apron_cy = round(ly + dy * (fw * 0.5 + apron_d * 0.5), 4)
        building_lots.append(
            {
                "lot_id": b["lot_id"],
                "role": b["role"],
                "query": b["query"],
                "center_xy": [lx, ly],
                "yaw_rad": round(yaw, 6),
                "footprint_m": [float(fw), float(fd)],
                "z_road_m": round(z_road, 6),
                "z_pad_m": z_pad,
                "foundation_skirt_depth_m": 1.2,
                "door_clear_width_m": float(reg["doorway_and_roads"]["single_door_min_clear_width_m"]),
                "door_apron": {
                    "center_xy": [apron_cx, apron_cy],
                    "size_m": [float(apron_w), float(apron_d)],
                    "yaw_rad": round(yaw, 6),
                    "z_m": z_pad,
                },
            }
        )

    # Key gameplay anchors (spawn, chests, exit portal, street lamps)
    spawn_pt = {"x": 0.0, "y": -14.0, "z": plaza_z}
    portal_pt = {"x": 0.0, "y": 14.0, "z": plaza_z}
    chests = [
        {"chest_id": "chest_north", "x": 4.8, "y": 46.0, "z": _road_z_near(4.8, 46.0)},
        {"chest_id": "chest_east", "x": 52.0, "y": -4.8, "z": _road_z_near(52.0, -4.8)},
        {"chest_id": "chest_west", "x": -52.0, "y": 4.8, "z": _road_z_near(-52.0, 4.8)},
    ]

    lighting_preset = compute_lighting_preset(
        sem.get("atmosphere", {}),
        visibility_distance_m=float(reg["lighting"]["visibility_distance_m"]),
    )
    lighting_path = os.path.join(world_dir, "lighting_preset.json")
    with open(lighting_path, "w", encoding="utf-8") as f:
        json.dump(lighting_preset, f, indent=2, ensure_ascii=False)

    n_chunks = int(round(world_size_m / chunk_size_m))
    blueprint: dict[str, Any] = {
        "schema_version": "1.0.0",
        "world_id": wid,
        "created_at": _now_iso(),
        "prompt": prompt,
        "planner_source": planner_source,
        "license_profile": license_profile,
        "seed": seed,
        "world_size_m": float(world_size_m),
        "chunk_size_m": float(chunk_size_m),
        "chunks_grid": [n_chunks, n_chunks],
        "metric_registry": reg,
        "theme": sem["theme"],
        "biome": sem["biome"],
        "districts": sem["districts"],
        "central_plaza": {
            "center_xy": [0.0, 0.0],
            "radius_m": plaza_r,
            "z_m": plaza_z,
        },
        "roads": roads,
        "building_lots": building_lots,
        "npcs": sem["npcs"],
        "gameplay": {
            "spawn": spawn_pt,
            "exit_portal": portal_pt,
            "chests": chests,
        },
        "base_heightfield_path": hf_path,
        "lighting_preset_path": lighting_path,
    }
    digest = hashlib.sha256(
        json.dumps({k: v for k, v in blueprint.items() if k != "sha256"}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    blueprint["sha256"] = digest

    bp_path = os.path.join(world_dir, "world_blueprint.json")
    with open(bp_path, "w", encoding="utf-8") as f:
        json.dump(blueprint, f, indent=2, ensure_ascii=False)
    blueprint["blueprint_path"] = bp_path
    return blueprint
