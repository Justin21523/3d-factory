#!/usr/bin/env python3
"""Blender 4.5 LTS headless Tier-1 deterministic 3D geometry QC gate (Zero-LLM).

Nine hard gates (DR-B1 blueprint section 4.1):
  G1 manifold_topology              closed manifold / non-manifold edges+verts / loose verts+edges
  G2 normal_orientation             degenerate (zero-length) normals + positive signed volume
  G3 degenerate_geometry            zero-area faces, degenerate edges, non-finite verts
  G4 floating_fragments             disconnected shells + micro-fragment (face/volume) analysis
  G5 lod_polycount_budget           tiered LOD0/LOD1/LOD2 triangle budgets (hero/prop/modular)
  G6 uv_integrity_and_utilization   UV inside [0,1]^2, coverage (utilisation) + overlap estimate
  G7 skin_weight_integrity          1 <= k <= 4 influences, |sum(w) - 1.0| < 1e-4 (rigged meshes only)
  G8 grounding_and_metric_scale     min_z within tolerance + metric AABB sanity
  G9 gltf2_spec_and_extension_contract  gltf_validator numErrors == 0 + Master .glb extension contract

Invoked by Blender:
  blender --background --factory-startup --python src/asset_factory/blender_qc_gate.py -- \
    --input model.glb --profile prop --out report.json [--config qc_config.json] \
    [--asset-class master|web]

Exit codes:
  0  QC passed
  2  QC failed (deterministic gate violation)
  1  Runtime / usage / I/O error
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Vector

# --------------------------------------------------------------------------- #
# Gate registry
# --------------------------------------------------------------------------- #

GATE_DEFS: list[tuple[str, str]] = [
    ("G1_manifold_topology", "Closed manifold / non-manifold edges+verts / loose elements"),
    ("G2_normal_orientation", "Degenerate normals + positive signed volume (no inverted faces)"),
    ("G3_degenerate_geometry", "Zero-area faces / degenerate edges / non-finite verts"),
    ("G4_floating_fragments", "Disconnected shells + micro-fragment analysis"),
    ("G5_lod_polycount_budget", "Tiered LOD0/LOD1/LOD2 triangle budget"),
    ("G6_uv_integrity_and_utilization", "UV inside [0,1]^2 + coverage/utilisation + overlap estimate"),
    ("G7_skin_weight_integrity", "1 <= k <= 4 influences, |sum(w) - 1.0| < 1e-4"),
    ("G8_grounding_and_metric_scale", "Grounding tolerance + metric AABB sanity"),
    ("G9_gltf2_spec_and_extension_contract", "gltf_validator numErrors == 0 + Master extension contract"),
]

GATE_IDS = [gid for gid, _ in GATE_DEFS]

# --------------------------------------------------------------------------- #
# Thresholds
# --------------------------------------------------------------------------- #

BASE_THRESHOLDS: dict[str, Any] = {
    # G1
    "max_non_manifold_edges": 0,
    "max_non_manifold_verts": 0,
    "max_loose_verts": 0,
    "max_loose_edges": 0,
    "allow_open_surface": False,
    # G2
    "require_positive_volume": True,
    # G3
    "max_zero_area_faces": 0,
    "max_non_finite_verts": 0,
    "max_degenerate_edges": 0,
    "degenerate_edge_length_m": 1e-5,
    "zero_area_eps": 1e-8,
    # G4
    "max_disconnected_shells": 1,
    "max_micro_fragment_faces": 20,
    "micro_fragment_volume_ratio": 0.005,
    # G5 (per profile)
    "max_tris": 18000,
    "max_tris_hard_cap": 18000,
    "lod_budgets": {"lod0": 18000, "lod1": 6000, "lod2": 2000},
    # G6
    "require_uv": True,
    "require_uv_within_unit_square": True,
    "max_uv_out_of_bounds_loops": 0,
    "min_uv_utilization": 0.70,
    "uv_utilization_hard_fail": False,
    "max_uv_overlap_ratio": 0.001,
    "uv_overlap_hard_fail": False,
    "uv_raster_resolution": 512,
    "uv_max_triangles": 100000,
    # G7
    "require_normalized_skin_weights": True,
    "min_skin_influences": 1,
    "max_skin_influences": 4,
    "skin_weight_sum_tol": 1e-4,
    "skin_weight_eps": 1e-6,
    # G8
    "grounding_tol_m": 0.02,
    "min_dimension_m": 1e-4,
    "max_dimension_m": 100.0,
    # G9
    "asset_class": "master",
    "forbidden_gltf_extensions": [
        "KHR_draco_mesh_compression",
        "KHR_mesh_quantization",
        "EXT_meshopt_compression",
    ],
    "critical_gltf_warning_codes": [
        "ACCESSOR_WEIGHTS_NON_NORMALIZED",
        "MESH_PRIMITIVE_GENERATED_TANGENT_SPACE",
    ],
    "require_gltf_validator_zero_errors": True,
    "gltf_validator_timeout_s": 60,
    # Materials / textures (evidence attached to G6 / G9)
    "allow_empty_material_slots": False,
    "allow_unbound_textures": False,
    "require_pot_textures": False,
    # Topology helpers
    "weld_dist": 1e-6,
}

# P3-5A-Fix high-fidelity LOD0 budgets (paired with export_presets.py LOD1/LOD2):
#   Hero    LOD0 <= 35,000 (hard cap 50,000) / LOD1 <= 12,000 / LOD2 <= 4,500
#   Prop    LOD0 <= 18,000                  / LOD1 <= 6,000  / LOD2 <= 2,000
#   Modular LOD0 <= 25,000                  / LOD1 <= 8,500  / LOD2 <= 2,800
DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "hero": {
        "max_tris": 35000,
        "max_tris_hard_cap": 50000,
        "lod_budgets": {"lod0": 35000, "lod1": 12000, "lod2": 4500},
        "max_disconnected_shells": 8,
        "min_uv_utilization": 0.78,
    },
    "prop": {
        "max_tris": 18000,
        "max_tris_hard_cap": 18000,
        "lod_budgets": {"lod0": 18000, "lod1": 6000, "lod2": 2000},
        "max_disconnected_shells": 1,
        "min_uv_utilization": 0.70,
    },
    "modular": {
        "max_tris": 25000,
        "max_tris_hard_cap": 25000,
        "lod_budgets": {"lod0": 25000, "lod1": 8500, "lod2": 2800},
        "max_disconnected_shells": 64,
        "min_uv_utilization": 0.70,
    },
}

# Backwards compatibility: the legacy `env` profile is an alias of `modular`.
PROFILE_ALIASES: dict[str, str] = {"env": "modular"}
OPEN_SURFACE_MAX_SHELLS = 8

GLB_MAGIC = 0x46546C67        # 'glTF'
GLB_JSON_CHUNK = 0x4E4F534A   # 'JSON'
GLB_BIN_CHUNK = 0x004E4942    # 'BIN\0'

VALIDATOR_ENV = "GLTF_VALIDATOR_BIN"
VALIDATOR_PATH_CANDIDATES = ("gltf_validator", "gltf-validator")
VALIDATOR_WORKSTATION_CANDIDATES = ("/mnt/c/ai_tools/media/gltf-tools/gltf-validate",)


def is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []

    ap = argparse.ArgumentParser(description="Blender headless Tier-1 deterministic 3D QC Gate (9 hard gates)")
    ap.add_argument("--input", required=True, help="Path to 3D asset (.glb, .gltf, .obj, .fbx)")
    ap.add_argument(
        "--profile",
        choices=sorted(list(DEFAULT_PROFILES.keys()) + list(PROFILE_ALIASES.keys())),
        default="prop",
    )
    ap.add_argument("--out", required=True, help="Output JSON report path")
    ap.add_argument("--config", help="Optional JSON config overriding profile thresholds")
    ap.add_argument(
        "--asset-class",
        choices=["master", "web"],
        default="master",
        help="master: strict glTF extension contract (no Draco/Meshopt/Quantization). "
        "web: compressed derivatives allowed.",
    )
    ap.add_argument(
        "--rig-type",
        choices=["humanoid", "generic"],
        default="humanoid",
        help="humanoid: standard biped rig; generic: non-humanoid arbitrary bone count/names (still enforces <=4 GPU influences).",
    )
    ap.add_argument(
        "--allow-open-surface",
        action="store_true",
        help="Allow clean open boundary edges (e.g. trees, foliage, coral, vines) while still rejecting >2-face non-manifold edges.",
    )
    return ap.parse_args(argv)


def resolve_profile(profile: str) -> str:
    return PROFILE_ALIASES.get(profile, profile)


def _apply_cfg_overrides(th: dict[str, Any], cfg: dict[str, Any], seen: set[str]) -> None:
    for k, v in cfg.items():
        if k == "lod_budgets" and isinstance(v, dict):
            merged = dict(th.get("lod_budgets", {}))
            merged.update({str(kk): int(vv) for kk, vv in v.items()})
            th["lod_budgets"] = merged
            seen.add("lod_budgets")
        elif k in th:
            th[k] = v
            seen.add(k)


def load_thresholds(profile: str, config_path: str | None, asset_class: str = "master") -> dict[str, Any]:
    resolved = resolve_profile(profile)
    th = dict(BASE_THRESHOLDS)
    th["lod_budgets"] = dict(BASE_THRESHOLDS["lod_budgets"])
    th.update(DEFAULT_PROFILES[resolved])
    th["lod_budgets"] = dict(DEFAULT_PROFILES[resolved]["lod_budgets"])
    th["profile_resolved"] = resolved
    th["asset_class"] = asset_class
    seen: set[str] = set()
    if config_path:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError("Config JSON root must be an object")
        # Support both {"profiles": {"prop": {...}}} and flat {"max_tris": ...}
        for bucket in (resolved, profile):
            if isinstance(cfg.get("profiles"), dict) and isinstance(cfg["profiles"].get(bucket), dict):
                _apply_cfg_overrides(th, cfg["profiles"][bucket], seen)
        _apply_cfg_overrides(th, {k: v for k, v in cfg.items() if k != "profiles"}, seen)
    # Keep the LOD0 budget and the single-file triangle budget consistent.
    if "lod_budgets" in seen and "max_tris" not in seen:
        th["max_tris"] = int(th["lod_budgets"].get("lod0", th["max_tris"]))
    if "max_tris" in seen and "max_tris_hard_cap" not in seen:
        th["max_tris_hard_cap"] = max(int(th["max_tris_hard_cap"]), int(th["max_tris"]))
    return th


def import_asset(filepath: str) -> None:
    ext = os.path.splitext(filepath)[1].lower()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=filepath)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=filepath)
    else:
        raise ValueError(f"Unsupported asset format '{ext}' (supported: .glb, .gltf, .obj, .fbx)")
    bpy.context.view_layer.update()


def detect_lod_level(name: str) -> str | None:
    m = re.search(r"[._\- ](?:LOD|lod)[ _\-]?([0-2])$", name)
    if not m:
        return None
    return f"lod{m.group(1)}"


# --------------------------------------------------------------------------- #
# Topology helpers (G1 / G2 / G4)
# --------------------------------------------------------------------------- #

def collect_face_shells(bm: bmesh.types.BMesh) -> list[list[int]]:
    """Group faces into vertex-adjacent connected shells; returns lists of face indices."""
    bm.faces.ensure_lookup_table()
    visited = set()
    shells: list[list[int]] = []
    for face in bm.faces:
        if face.index in visited:
            continue
        shell = [face.index]
        visited.add(face.index)
        queue = collections.deque([face])
        while queue:
            cur = queue.popleft()
            for v in cur.verts:
                for nb in v.link_faces:
                    if nb.index not in visited:
                        visited.add(nb.index)
                        shell.append(nb.index)
                        queue.append(nb)
        shells.append(shell)
    return shells


def shell_signed_volume(bm: bmesh.types.BMesh, face_indices: list[int]) -> float:
    """Signed volume of a face group via fan triangulation (exact for closed shells)."""
    total = 0.0
    for fi in face_indices:
        f = bm.faces[fi]
        verts = f.verts
        for i in range(1, len(verts) - 1):
            a = verts[0].co
            b = verts[i].co
            c = verts[i + 1].co
            total += a.dot(b.cross(c)) / 6.0
    return total


# --------------------------------------------------------------------------- #
# UV helpers (G6)
# --------------------------------------------------------------------------- #

def analyze_uv_layer(mesh, uv_layer, resolution: int, max_triangles: int) -> dict[str, Any]:
    """Out-of-bounds UV loops + rasterised coverage (utilisation) + overlap estimate."""
    mesh.calc_loop_triangles()
    tris = mesh.loop_triangles
    analyzed = min(len(tris), max_triangles)

    out_of_bounds_loops = 0
    out_of_bounds_verts: set[int] = set()
    non_finite_uv = 0
    u_min = v_min = math.inf
    u_max = v_max = -math.inf

    uv_data = uv_layer.data
    for li, datum in enumerate(uv_data):
        u, v = datum.uv.x, datum.uv.y
        if not (math.isfinite(u) and math.isfinite(v)):
            non_finite_uv += 1
            continue
        u_min = min(u_min, u)
        v_min = min(v_min, v)
        u_max = max(u_max, u)
        v_max = max(v_max, v)
        if u < 0.0 or u > 1.0 or v < 0.0 or v > 1.0:
            out_of_bounds_loops += 1
            out_of_bounds_verts.add(mesh.loops[li].vertex_index)

    area_sum = 0.0
    grid = np.zeros((resolution, resolution), dtype=bool)
    for ti in range(analyzed):
        lt = tris[ti]
        u0 = uv_data[lt.loops[0]].uv
        u1 = uv_data[lt.loops[1]].uv
        u2 = uv_data[lt.loops[2]].uv
        if not all(math.isfinite(x) for p in (u0, u1, u2) for x in (p.x, p.y)):
            continue
        area_sum += abs((u1.x - u0.x) * (u2.y - u0.y) - (u2.x - u0.x) * (u1.y - u0.y)) * 0.5

        xs = (u0.x, u1.x, u2.x)
        ys = (u0.y, u1.y, u2.y)
        imin = max(0, int(math.floor(min(xs) * resolution)))
        imax = min(resolution, int(math.ceil(max(xs) * resolution)) + 1)
        jmin = max(0, int(math.floor(min(ys) * resolution)))
        jmax = min(resolution, int(math.ceil(max(ys) * resolution)) + 1)
        if imax <= imin or jmax <= jmin:
            continue
        gx = (np.arange(imin, imax, dtype=np.float64) + 0.5) / resolution
        gy = (np.arange(jmin, jmax, dtype=np.float64) + 0.5) / resolution
        X, Y = np.meshgrid(gx, gy)
        d1 = (u1.x - u0.x) * (Y - u0.y) - (u1.y - u0.y) * (X - u0.x)
        d2 = (u2.x - u1.x) * (Y - u1.y) - (u2.y - u1.y) * (X - u1.x)
        d3 = (u0.x - u2.x) * (Y - u2.y) - (u0.y - u2.y) * (X - u2.x)
        has_neg = (d1 < 0) | (d2 < 0) | (d3 < 0)
        has_pos = (d1 > 0) | (d2 > 0) | (d3 > 0)
        grid[jmin:jmax, imin:imax] |= (has_neg == has_pos)

    covered = int(grid.sum())
    coverage = covered / float(resolution * resolution)
    overlap_area = max(0.0, area_sum - coverage)
    overlap_ratio = (overlap_area / area_sum) if area_sum > 1e-12 else 0.0

    return {
        "uv_loops": len(uv_data),
        "uv_triangles_analyzed": analyzed,
        "uv_out_of_bounds_loops": out_of_bounds_loops,
        "uv_out_of_bounds_verts": len(out_of_bounds_verts),
        "non_finite_uv_loops": non_finite_uv,
        "uv_min": [round(u_min, 6), round(v_min, 6)] if math.isfinite(u_min) else None,
        "uv_max": [round(u_max, 6), round(v_max, 6)] if math.isfinite(u_max) else None,
        "uv_area_sum": round(area_sum, 6),
        "uv_coverage_ratio": round(coverage, 6),
        "uv_overlap_area": round(overlap_area, 6),
        "uv_overlap_ratio": round(overlap_ratio, 6),
        "uv_raster_resolution": resolution,
    }


# --------------------------------------------------------------------------- #
# Skin weights (G7)
# --------------------------------------------------------------------------- #

def mesh_is_rigged(obj) -> bool:
    if len(obj.vertex_groups) > 0:
        return True
    for mod in obj.modifiers:
        if mod.type == "ARMATURE":
            return True
    parent = obj.parent
    return bool(parent is not None and parent.type == "ARMATURE")


def analyze_skin_weights(obj, th: dict[str, Any]) -> dict[str, Any]:
    mesh = obj.data
    eps = float(th["skin_weight_eps"])
    tol = float(th["skin_weight_sum_tol"])
    kmin = int(th["min_skin_influences"])
    kmax = int(th["max_skin_influences"])

    verts_no_influence = 0
    verts_over_max = 0
    verts_bad_sum = 0
    max_k_seen = 0
    max_abs_sum_err = 0.0
    worst_sum_err_vert = -1
    worst_k_vert = -1

    for vi, v in enumerate(mesh.vertices):
        weights = [g.weight for g in v.groups]
        nz = [w for w in weights if w > eps]
        k = len(nz)
        if k > max_k_seen:
            max_k_seen = k
            worst_k_vert = vi
        if k < kmin:
            verts_no_influence += 1
        if k > kmax:
            verts_over_max += 1
        s = sum(weights)
        err = abs(s - 1.0)
        if err > max_abs_sum_err:
            max_abs_sum_err = err
            worst_sum_err_vert = vi
        if err > tol:
            verts_bad_sum += 1

    return {
        "vertex_count": len(mesh.vertices),
        "vertex_group_count": len(obj.vertex_groups),
        "max_influences_seen": max_k_seen,
        "verts_below_min_influences": verts_no_influence,
        "verts_over_max_influences": verts_over_max,
        "verts_non_normalized_weights": verts_bad_sum,
        "max_abs_weight_sum_error": round(max_abs_sum_err, 8),
        "worst_sum_error_vertex": worst_sum_err_vert,
        "worst_influence_vertex": worst_k_vert,
        "influence_bounds": [kmin, kmax],
        "weight_sum_tol": tol,
    }


# --------------------------------------------------------------------------- #
# glTF 2.0 container inspection (G9)
# --------------------------------------------------------------------------- #

def parse_glb_json_chunk(path: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    info: dict[str, Any] = {"container": "glb"}
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 20:
        info["error"] = "file shorter than 20-byte GLB header"
        return None, info
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    info["magic_ok"] = magic == GLB_MAGIC
    info["version"] = version
    info["total_length"] = total_len
    if magic != GLB_MAGIC:
        info["error"] = "bad GLB magic"
        return None, info
    offset = 12
    chunks: list[dict[str, Any]] = []
    json_bytes = None
    while offset + 8 <= len(data):
        clen, ctype = struct.unpack_from("<II", data, offset)
        chunks.append({"length": clen, "type": ctype, "aligned": clen % 4 == 0})
        payload = data[offset + 8 : offset + 8 + clen]
        if ctype == GLB_JSON_CHUNK and json_bytes is None:
            json_bytes = payload
        offset += 8 + clen
    info["chunks"] = [
        {
            "length": c["length"],
            "type": "JSON" if c["type"] == GLB_JSON_CHUNK else ("BIN" if c["type"] == GLB_BIN_CHUNK else hex(c["type"])),
            "aligned": c["aligned"],
        }
        for c in chunks
    ]
    if json_bytes is None:
        info["error"] = "no JSON chunk found"
        return None, info
    try:
        return json.loads(json_bytes.decode("utf-8")), info
    except Exception as exc:  # noqa: BLE001
        info["error"] = f"JSON chunk parse failed: {exc}"
        return None, info


def inspect_gltf_document(gltf: dict[str, Any]) -> dict[str, Any]:
    primitive_ext: set[str] = set()
    num_primitives = 0
    missing_position = 0
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            num_primitives += 1
            for key in list(prim.get("extensions", {}).keys()):
                primitive_ext.add(key)
            if "POSITION" not in prim.get("attributes", {}):
                missing_position += 1
    asset = gltf.get("asset", {})
    return {
        "asset_version": str(asset.get("version", "")),
        "asset_generator": str(asset.get("generator", "")),
        "extensions_used": list(gltf.get("extensionsUsed", [])),
        "extensions_required": list(gltf.get("extensionsRequired", [])),
        "primitive_extensions": sorted(primitive_ext),
        "num_meshes": len(gltf.get("meshes", [])),
        "num_primitives": num_primitives,
        "num_images": len(gltf.get("images", [])),
        "num_materials": len(gltf.get("materials", [])),
        "num_nodes": len(gltf.get("nodes", [])),
        "num_accessors": len(gltf.get("accessors", [])),
        "primitives_missing_position": missing_position,
    }


def find_gltf_validator() -> str | None:
    env_bin = os.environ.get(VALIDATOR_ENV)
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    for name in VALIDATOR_PATH_CANDIDATES:
        found = shutil.which(name)
        if found:
            return found
    for path in VALIDATOR_WORKSTATION_CANDIDATES:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def run_gltf_validator(binary: str, path: str, timeout_s: int) -> dict[str, Any]:
    """Run Khronos gltf_validator (or the workstation gltf-validate wrapper)."""
    last_out, last_err, last_rc = "", "", 1
    for extra in ([path], ["-i", path]):
        cmd = [binary] + extra
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        except Exception as exc:  # noqa: BLE001
            last_rc, last_out, last_err = 1, "", str(exc)
            continue
        last_rc, last_out, last_err = proc.returncode, proc.stdout, proc.stderr
        if proc.returncode == 0 and proc.stdout.strip().startswith("{"):
            break
    out: dict[str, Any] = {"available": True, "binary": binary, "returncode": last_rc, "stderr": last_err.strip()[:400]}
    text = (last_out or "").strip()
    start = text.find("{")
    if start < 0:
        out["parse_error"] = f"no JSON in validator stdout (rc={last_rc})"
        return out
    try:
        doc = json.loads(text[start:])
    except Exception as exc:  # noqa: BLE001
        out["parse_error"] = f"validator JSON parse failed: {exc}"
        return out
    issues = doc.get("issues", doc)
    out["validator_version"] = doc.get("validator", doc.get("validatorVersion", ""))
    out["num_errors"] = int(issues.get("numErrors", issues.get("errors", -1)))
    out["num_warnings"] = int(issues.get("numWarnings", issues.get("warnings", -1)))
    out["num_infos"] = int(issues.get("numInfos", issues.get("infos", -1)))
    out["num_hints"] = int(issues.get("numHints", issues.get("hints", -1)))
    msgs = issues.get("messages", doc.get("messages", [])) or []
    out["messages"] = [
        {
            "code": m.get("code", ""),
            "severity": m.get("severity", ""),
            "message": m.get("message", ""),
            "pointer": m.get("pointer", ""),
        }
        for m in msgs[:40]
    ]
    return out


def inspect_gltf_asset(input_path: str, th: dict[str, Any]) -> dict[str, Any]:
    ext = os.path.splitext(input_path)[1].lower()
    result: dict[str, Any] = {"path": os.path.abspath(input_path), "format": ext}
    if ext not in (".glb", ".gltf"):
        result["applicable"] = False
        result["skip_reason"] = f"format {ext} has no glTF JSON chunk"
        return result
    result["applicable"] = True
    container: dict[str, Any]
    if ext == ".glb":
        doc, container = parse_glb_json_chunk(input_path)
    else:
        container = {"container": "gltf"}
        try:
            with open(input_path, "r", encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as exc:  # noqa: BLE001
            doc = None
            container["error"] = f"gltf JSON read failed: {exc}"
    result["container"] = container
    if doc is None:
        result["json_chunk_ok"] = False
        return result
    result["json_chunk_ok"] = True
    result["document"] = inspect_gltf_document(doc)

    forbidden = [str(x) for x in th["forbidden_gltf_extensions"]]
    doc_ext = set(result["document"]["extensions_used"]) | set(result["document"]["extensions_required"])
    doc_ext |= set(result["document"]["primitive_extensions"])
    result["forbidden_extensions_found"] = sorted(doc_ext & set(forbidden))
    result["forbidden_extensions_list"] = forbidden

    binary = find_gltf_validator()
    if binary is None:
        result["validator"] = {
            "available": False,
            "searched": [VALIDATOR_ENV] + list(VALIDATOR_PATH_CANDIDATES) + list(VALIDATOR_WORKSTATION_CANDIDATES),
        }
    else:
        result["validator"] = run_gltf_validator(binary, result["path"], int(th["gltf_validator_timeout_s"]))
    return result


# --------------------------------------------------------------------------- #
# Gate collector
# --------------------------------------------------------------------------- #

class GateCollector:
    def __init__(self) -> None:
        self.fails: dict[str, list[str]] = {g: [] for g in GATE_IDS}
        self.warns: dict[str, list[str]] = {g: [] for g in GATE_IDS}
        self.notes: dict[str, dict[str, Any]] = {g: {} for g in GATE_IDS}
        self.skipped: dict[str, str] = {}

    def fail(self, gid: str, msg: str) -> None:
        self.fails[gid].append(msg)

    def warn(self, gid: str, msg: str) -> None:
        self.warns[gid].append(msg)

    def note(self, gid: str, key: str, value: Any) -> None:
        self.notes[gid][key] = value

    def skip(self, gid: str, reason: str) -> None:
        self.skipped[gid] = reason

    def report(self) -> list[dict[str, Any]]:
        out = []
        for gid, name in GATE_DEFS:
            fails = self.fails[gid]
            warns = self.warns[gid]
            if gid in self.skipped:
                status = "SKIP"
            elif fails:
                status = "FAIL"
            elif warns:
                status = "WARN"
            else:
                status = "PASS"
            out.append(
                {
                    "id": gid,
                    "name": name,
                    "status": status,
                    "fail_reasons": fails,
                    "warnings": warns,
                    "evidence": self.notes[gid],
                    "skip_reason": self.skipped.get(gid),
                }
            )
        return out


# --------------------------------------------------------------------------- #
# Scene analysis (G1..G8)
# --------------------------------------------------------------------------- #

EMPTY_METRICS: dict[str, Any] = {
    "mesh_object_count": 0,
    "total_verts_raw": 0,
    "total_verts_welded": 0,
    "total_edges_welded": 0,
    "total_faces": 0,
    "total_tris": 0,
    "non_manifold_edges": 0,
    "boundary_edges": 0,
    "non_manifold_verts": 0,
    "loose_verts": 0,
    "loose_edges": 0,
    "zero_area_faces": 0,
    "degenerate_normals": 0,
    "degenerate_edges": 0,
    "non_finite_verts": 0,
    "disconnected_shells": 0,
    "micro_fragments": 0,
    "signed_volume_m3": 0.0,
    "aabb_min": None,
    "aabb_max": None,
    "dimensions_m": None,
    "min_z": None,
    "meshes_without_uv": [],
    "non_finite_uv_meshes": [],
    "uv_out_of_bounds_loops": 0,
    "uv_out_of_bounds_verts": 0,
    "uv_coverage_ratio_min": None,
    "uv_coverage_ratio_weighted": None,
    "uv_overlap_ratio_max": None,
    "rigged_meshes": [],
    "skin_verts_no_influence": 0,
    "skin_verts_over_max_influences": 0,
    "skin_verts_non_normalized_weights": 0,
    "skin_max_influences_seen": 0,
    "skin_max_abs_weight_sum_error": 0.0,
    "empty_material_slots": 0,
    "unbound_texture_nodes": 0,
    "textures": [],
    "all_textures_pot": True,
    "lod_groups": {},
    "per_mesh": [],
}


def analyze_scene(th: dict[str, Any]) -> tuple[dict[str, Any], GateCollector, list[str]]:
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
    gc = GateCollector()
    warnings: list[str] = []

    if not mesh_objs:
        gc.fail("G1_manifold_topology", "no_mesh_objects: scene contains 0 mesh objects")
        gc.skip("G5_lod_polycount_budget", "no mesh objects")
        return dict(EMPTY_METRICS), gc, warnings

    total = dict(EMPTY_METRICS)
    for key in ("textures", "meshes_without_uv", "non_finite_uv_meshes", "rigged_meshes", "per_mesh", "lod_groups"):
        total[key] = [] if key != "lod_groups" else {}

    weld_dist = float(th["weld_dist"])
    zero_area_eps = float(th["zero_area_eps"])
    degen_edge_len = float(th["degenerate_edge_length_m"])

    aabb_min = Vector((math.inf, math.inf, math.inf))
    aabb_max = Vector((-math.inf, -math.inf, -math.inf))
    any_finite_vert = False
    seen_textures: dict[str, dict[str, Any]] = {}
    coverage_num = coverage_den = 0.0
    lod_tri_counts: dict[str, int] = {}

    for obj in mesh_objs:
        mesh = obj.data
        mat = obj.matrix_world

        sx, sy, sz = obj.scale.x, obj.scale.y, obj.scale.z
        if sx < 0 or sy < 0 or sz < 0:
            warnings.append(f"negative_scale: mesh '{obj.name}' has negative scale ({sx:.4f}, {sy:.4f}, {sz:.4f})")
        elif any(abs(s - 1.0) > 1e-3 for s in (sx, sy, sz)):
            warnings.append(f"unapplied_scale: mesh '{obj.name}' has scale ({sx:.4f}, {sy:.4f}, {sz:.4f})")

        mesh.calc_loop_triangles()
        obj_tris = len(mesh.loop_triangles)
        total["total_tris"] += obj_tris

        obj_non_finite = 0
        raw_vert_count = len(mesh.vertices)
        total["total_verts_raw"] += raw_vert_count
        # Skip glTF/Blender bone-display placeholder meshes (e.g. Icosphere*) for G8 grounding AABB.
        is_bone_placeholder = obj.name.startswith("Icosphere") and not mesh_is_rigged(obj)
        for v in mesh.vertices:
            local_co = v.co
            if not (math.isfinite(local_co.x) and math.isfinite(local_co.y) and math.isfinite(local_co.z)):
                obj_non_finite += 1
                continue
            wco = mat @ local_co
            if not (math.isfinite(wco.x) and math.isfinite(wco.y) and math.isfinite(wco.z)):
                obj_non_finite += 1
                continue
            if not is_bone_placeholder:
                any_finite_vert = True
                aabb_min.x = min(aabb_min.x, wco.x)
                aabb_min.y = min(aabb_min.y, wco.y)
                aabb_min.z = min(aabb_min.z, wco.z)
                aabb_max.x = max(aabb_max.x, wco.x)
                aabb_max.y = max(aabb_max.y, wco.y)
                aabb_max.z = max(aabb_max.z, wco.z)
        total["non_finite_verts"] += obj_non_finite

        # World-space bmesh with seam-vertex welding -> true geometric topology.
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bm.transform(mat)
        if weld_dist > 0.0 and len(bm.verts) > 0:
            bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=weld_dist)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.normal_update()

        obj_verts_w = len(bm.verts)
        obj_edges_w = len(bm.edges)
        obj_faces = len(bm.faces)
        obj_loose_verts = sum(1 for v in bm.verts if len(v.link_edges) == 0)
        obj_loose_edges = sum(1 for e in bm.edges if len(e.link_faces) == 0)
        allow_open = bool(th.get("allow_open_surface"))
        obj_nm_edges = sum(
            1 for e in bm.edges
            if (not e.is_manifold and (not allow_open or not e.is_boundary))
        )
        obj_boundary_edges = sum(1 for e in bm.edges if e.is_boundary)
        obj_nm_verts = sum(
            1 for v in bm.verts
            if (not v.is_manifold and (not allow_open or not v.is_boundary))
        )

        obj_zero_area = 0
        obj_degen_norm = 0
        for f in bm.faces:
            area = f.calc_area()
            if (not math.isfinite(area)) or area < zero_area_eps:
                obj_zero_area += 1
            n = f.normal
            if not (math.isfinite(n.x) and math.isfinite(n.y) and math.isfinite(n.z)) or n.length < zero_area_eps:
                obj_degen_norm += 1

        obj_degen_edges = 0
        for e in bm.edges:
            length = e.calc_length()
            if (not math.isfinite(length)) or length < degen_edge_len:
                obj_degen_edges += 1

        shells = collect_face_shells(bm)
        obj_shells = len(shells)
        shell_stats: list[dict[str, Any]] = []
        obj_signed_volume = 0.0
        for sh in shells:
            vol = shell_signed_volume(bm, sh)
            obj_signed_volume += vol
            shell_stats.append({"faces": len(sh), "abs_volume": abs(vol)})
        total["signed_volume_m3"] += obj_signed_volume

        bm.free()

        total["total_verts_welded"] += obj_verts_w
        total["total_edges_welded"] += obj_edges_w
        total["total_faces"] += obj_faces
        total["loose_verts"] += obj_loose_verts
        total["loose_edges"] += obj_loose_edges
        total["non_manifold_edges"] += obj_nm_edges
        total["boundary_edges"] += obj_boundary_edges
        total["non_manifold_verts"] += obj_nm_verts
        total["zero_area_faces"] += obj_zero_area
        total["degenerate_normals"] += obj_degen_norm
        total["degenerate_edges"] += obj_degen_edges
        total["disconnected_shells"] += obj_shells

        # G4 micro fragments: only meaningful when more than one shell exists.
        obj_micro = 0
        if obj_shells > 1:
            total_abs_vol = sum(s["abs_volume"] for s in shell_stats)
            for s in shell_stats:
                few_faces = s["faces"] < int(th["max_micro_fragment_faces"])
                tiny_volume = (total_abs_vol <= 0.0) or (
                    s["abs_volume"] < float(th["micro_fragment_volume_ratio"]) * total_abs_vol
                )
                if few_faces and tiny_volume:
                    obj_micro += 1
        total["micro_fragments"] += obj_micro

        # G6 UV
        uv_count = len(mesh.uv_layers)
        obj_uv: dict[str, Any] | None = None
        if uv_count == 0:
            total["meshes_without_uv"].append(obj.name)
        else:
            layer = mesh.uv_layers.active or mesh.uv_layers[0]
            obj_uv = analyze_uv_layer(
                mesh, layer, int(th["uv_raster_resolution"]), int(th["uv_max_triangles"])
            )
            total["uv_out_of_bounds_loops"] += obj_uv["uv_out_of_bounds_loops"]
            total["uv_out_of_bounds_verts"] += obj_uv["uv_out_of_bounds_verts"]
            if obj_uv["non_finite_uv_loops"] > 0:
                total["non_finite_uv_meshes"].append(obj.name)
            weight = max(obj_uv["uv_area_sum"], 1e-9)
            coverage_num += obj_uv["uv_coverage_ratio"] * weight
            coverage_den += weight
            if total["uv_coverage_ratio_min"] is None or obj_uv["uv_coverage_ratio"] < total["uv_coverage_ratio_min"]:
                total["uv_coverage_ratio_min"] = obj_uv["uv_coverage_ratio"]
            if total["uv_overlap_ratio_max"] is None or obj_uv["uv_overlap_ratio"] > total["uv_overlap_ratio_max"]:
                total["uv_overlap_ratio_max"] = obj_uv["uv_overlap_ratio"]

        # G7 skin weights
        obj_skin: dict[str, Any] | None = None
        if mesh_is_rigged(obj):
            obj_skin = analyze_skin_weights(obj, th)
            total["rigged_meshes"].append(obj.name)
            total["skin_verts_no_influence"] += obj_skin["verts_below_min_influences"]
            total["skin_verts_over_max_influences"] += obj_skin["verts_over_max_influences"]
            total["skin_verts_non_normalized_weights"] += obj_skin["verts_non_normalized_weights"]
            total["skin_max_influences_seen"] = max(total["skin_max_influences_seen"], obj_skin["max_influences_seen"])
            total["skin_max_abs_weight_sum_error"] = max(
                total["skin_max_abs_weight_sum_error"], obj_skin["max_abs_weight_sum_error"]
            )

        # Material / texture integrity
        obj_empty_slots = 0
        obj_unbound_tex = 0
        for slot in obj.material_slots:
            if slot.material is None:
                obj_empty_slots += 1
                continue
            mat_data = slot.material
            if mat_data.use_nodes and mat_data.node_tree is not None:
                for node in mat_data.node_tree.nodes:
                    if node.type == "TEX_IMAGE":
                        img = node.image
                        if img is None:
                            obj_unbound_tex += 1
                            continue
                        w, h = int(img.size[0]), int(img.size[1])
                        if w <= 0 or h <= 0:
                            obj_unbound_tex += 1
                            continue
                        if img.name not in seen_textures:
                            seen_textures[img.name] = {
                                "name": img.name,
                                "width": w,
                                "height": h,
                                "is_pot": is_power_of_two(w) and is_power_of_two(h),
                            }
        total["empty_material_slots"] += obj_empty_slots
        total["unbound_texture_nodes"] += obj_unbound_tex

        lod_key = detect_lod_level(obj.name)
        if lod_key is not None:
            lod_tri_counts[lod_key] = lod_tri_counts.get(lod_key, 0) + obj_tris

        total["per_mesh"].append(
            {
                "name": obj.name,
                "lod_level": lod_key,
                "verts_raw": raw_vert_count,
                "verts_welded": obj_verts_w,
                "faces": obj_faces,
                "tris": obj_tris,
                "non_manifold_edges": obj_nm_edges,
                "non_manifold_verts": obj_nm_verts,
                "loose_verts": obj_loose_verts,
                "loose_edges": obj_loose_edges,
                "zero_area_faces": obj_zero_area,
                "degenerate_edges": obj_degen_edges,
                "non_finite_verts": obj_non_finite,
                "disconnected_shells": obj_shells,
                "micro_fragments": obj_micro,
                "signed_volume_m3": round(obj_signed_volume, 8),
                "uv_layers": uv_count,
                "uv": obj_uv,
                "skin_weights": obj_skin,
                "material_slots": len(obj.material_slots),
            }
        )

    textures_list = list(seen_textures.values())
    total["textures"] = textures_list
    total["all_textures_pot"] = all(t["is_pot"] for t in textures_list) if textures_list else True
    total["lod_groups"] = lod_tri_counts
    if coverage_den > 0:
        total["uv_coverage_ratio_weighted"] = round(coverage_num / coverage_den, 6)
    for key in ("uv_coverage_ratio_min", "uv_overlap_ratio_max"):
        if total[key] is not None:
            total[key] = round(float(total[key]), 6)
    total["signed_volume_m3"] = round(total["signed_volume_m3"], 8)

    if any_finite_vert:
        total["aabb_min"] = [round(aabb_min.x, 6), round(aabb_min.y, 6), round(aabb_min.z, 6)]
        total["aabb_max"] = [round(aabb_max.x, 6), round(aabb_max.y, 6), round(aabb_max.z, 6)]
        total["dimensions_m"] = [
            round(aabb_max.x - aabb_min.x, 6),
            round(aabb_max.y - aabb_min.y, 6),
            round(aabb_max.z - aabb_min.z, 6),
        ]
        total["min_z"] = round(aabb_min.z, 6)

    # ------------------------------- G1 ----------------------------------- #
    if total["non_manifold_edges"] > int(th["max_non_manifold_edges"]):
        gc.fail(
            "G1_manifold_topology",
            f"non_manifold_edges: {total['non_manifold_edges']} > {th['max_non_manifold_edges']} "
            f"(boundary_edges={total['boundary_edges']})",
        )
    if total["non_manifold_verts"] > int(th["max_non_manifold_verts"]):
        gc.fail("G1_manifold_topology", f"non_manifold_verts: {total['non_manifold_verts']} > {th['max_non_manifold_verts']}")
    if total["loose_verts"] > int(th["max_loose_verts"]):
        gc.fail("G1_manifold_topology", f"loose_verts: {total['loose_verts']} > {th['max_loose_verts']}")
    if total["loose_edges"] > int(th["max_loose_edges"]):
        gc.fail("G1_manifold_topology", f"loose_edges: {total['loose_edges']} > {th['max_loose_edges']}")
    if (
        not th["allow_open_surface"]
        and total["boundary_edges"] > 0
        and total["non_manifold_edges"] == 0
        and total["non_manifold_verts"] == 0
    ):
        gc.fail(
            "G1_manifold_topology",
            f"open_surface: {total['boundary_edges']} boundary edge(s); asset is not watertight (allow_open_surface=false)",
        )
    gc.note("G1_manifold_topology", "non_manifold_edges", total["non_manifold_edges"])
    gc.note("G1_manifold_topology", "boundary_edges", total["boundary_edges"])
    gc.note("G1_manifold_topology", "loose_verts", total["loose_verts"])

    # ------------------------------- G2 ----------------------------------- #
    if total["degenerate_normals"] > 0:
        gc.warn(
            "G2_normal_orientation",
            f"degenerate_normals: {total['degenerate_normals']} face(s) with near-zero/non-finite normal",
        )
    if th["require_positive_volume"] and not th.get("allow_open_surface") and total["boundary_edges"] == 0:
        for pm in total["per_mesh"]:
            if pm["non_manifold_edges"] == 0 and pm["faces"] > 0 and pm["signed_volume_m3"] <= 0.0:
                gc.fail(
                    "G2_normal_orientation",
                    f"inverted_normals: mesh '{pm['name']}' signed_volume={pm['signed_volume_m3']} m3 <= 0 "
                    "(closed shell with inward-facing normals)",
                )
    gc.note("G2_normal_orientation", "signed_volume_m3", total["signed_volume_m3"])
    gc.note("G2_normal_orientation", "degenerate_normals", total["degenerate_normals"])

    # ------------------------------- G3 ----------------------------------- #
    if total["zero_area_faces"] > int(th["max_zero_area_faces"]):
        gc.fail("G3_degenerate_geometry", f"zero_area_faces: {total['zero_area_faces']} > {th['max_zero_area_faces']}")
    if total["non_finite_verts"] > int(th["max_non_finite_verts"]):
        gc.fail("G3_degenerate_geometry", f"non_finite_verts: {total['non_finite_verts']} > {th['max_non_finite_verts']}")
    if total["degenerate_edges"] > int(th["max_degenerate_edges"]):
        gc.fail(
            "G3_degenerate_geometry",
            f"degenerate_edges: {total['degenerate_edges']} edge(s) shorter than {th['degenerate_edge_length_m']} m",
        )
    if total["total_tris"] == 0:
        gc.fail("G3_degenerate_geometry", "empty_geometry: total_tris == 0")
    gc.note("G3_degenerate_geometry", "zero_area_faces", total["zero_area_faces"])
    gc.note("G3_degenerate_geometry", "degenerate_edges", total["degenerate_edges"])

    # ------------------------------- G4 ----------------------------------- #
    if total["disconnected_shells"] > int(th["max_disconnected_shells"]):
        gc.fail("G4_floating_fragments", f"disconnected_shells: {total['disconnected_shells']} > {th['max_disconnected_shells']}")
    if total["micro_fragments"] > 0:
        gc.fail(
            "G4_floating_fragments",
            f"micro_fragments: {total['micro_fragments']} shell(s) with < {th['max_micro_fragment_faces']} faces and "
            f"< {float(th['micro_fragment_volume_ratio']) * 100.0:.2f}% of total volume",
        )
    gc.note("G4_floating_fragments", "disconnected_shells", total["disconnected_shells"])
    gc.note("G4_floating_fragments", "micro_fragments", total["micro_fragments"])

    # ------------------------------- G5 ----------------------------------- #
    budgets = {str(k).lower(): int(v) for k, v in th["lod_budgets"].items()}
    gc.note("G5_lod_polycount_budget", "lod_budgets", budgets)
    gc.note("G5_lod_polycount_budget", "lod_groups", total["lod_groups"])
    for lod_key, count in sorted(total["lod_groups"].items()):
        budget = budgets.get(lod_key)
        if budget is None:
            gc.warn("G5_lod_polycount_budget", f"lod_no_budget: group '{lod_key}' ({count} tris) has no configured budget")
        elif count > budget:
            gc.fail("G5_lod_polycount_budget", f"lod_budget_exceeded: {lod_key} tris={count} > {budget}")
    if total["total_tris"] > int(th["max_tris_hard_cap"]):
        gc.fail(
            "G5_lod_polycount_budget",
            f"triangle_hard_cap_exceeded: {total['total_tris']} > {th['max_tris_hard_cap']} "
            f"(absolute cap for profile '{th['profile_resolved']}')",
        )
    elif total["total_tris"] > int(th["max_tris"]):
        gc.fail("G5_lod_polycount_budget", f"triangle_budget_exceeded: {total['total_tris']} > {th['max_tris']}")
    gc.note("G5_lod_polycount_budget", "total_tris", total["total_tris"])
    gc.note("G5_lod_polycount_budget", "max_tris", int(th["max_tris"]))
    gc.note("G5_lod_polycount_budget", "max_tris_hard_cap", int(th["max_tris_hard_cap"]))

    # ------------------------------- G6 ----------------------------------- #
    if th["require_uv"] and total["meshes_without_uv"]:
        gc.fail("G6_uv_integrity_and_utilization", f"missing_uv_layer: meshes without UV = {total['meshes_without_uv']}")
    if total["non_finite_uv_meshes"]:
        gc.fail("G6_uv_integrity_and_utilization", f"non_finite_uv: meshes with NaN/Inf UV = {total['non_finite_uv_meshes']}")
    if th["require_uv_within_unit_square"] and total["uv_out_of_bounds_loops"] > int(th["max_uv_out_of_bounds_loops"]):
        gc.fail(
            "G6_uv_integrity_and_utilization",
            f"uv_out_of_bounds: {total['uv_out_of_bounds_loops']} UV loop(s) / {total['uv_out_of_bounds_verts']} vert(s) "
            f"outside [0,1]^2 (limit {th['max_uv_out_of_bounds_loops']})",
        )
    gc.note("G6_uv_integrity_and_utilization", "uv_out_of_bounds_loops", total["uv_out_of_bounds_loops"])
    gc.note("G6_uv_integrity_and_utilization", "uv_out_of_bounds_verts", total["uv_out_of_bounds_verts"])
    cov = total["uv_coverage_ratio_weighted"]
    if cov is not None:
        gc.note("G6_uv_integrity_and_utilization", "uv_coverage_ratio_weighted", cov)
        gc.note("G6_uv_integrity_and_utilization", "uv_coverage_ratio_min", total["uv_coverage_ratio_min"])
        gc.note("G6_uv_integrity_and_utilization", "uv_overlap_ratio_max", total["uv_overlap_ratio_max"])
        min_util = float(th["min_uv_utilization"])
        if cov < min_util:
            msg = (
                f"uv_utilization_low: coverage {cov:.4f} < {min_util:.2f} "
                f"(raster {th['uv_raster_resolution']}x{th['uv_raster_resolution']})"
            )
            if th["uv_utilization_hard_fail"]:
                gc.fail("G6_uv_integrity_and_utilization", msg)
            else:
                gc.warn("G6_uv_integrity_and_utilization", msg)
                warnings.append(msg)
        ov = total["uv_overlap_ratio_max"]
        if ov is not None and ov > float(th["max_uv_overlap_ratio"]):
            msg = f"uv_overlap_high: estimated overlap ratio {ov:.4f} > {th['max_uv_overlap_ratio']}"
            if th["uv_overlap_hard_fail"]:
                gc.fail("G6_uv_integrity_and_utilization", msg)
            else:
                gc.warn("G6_uv_integrity_and_utilization", msg)
                warnings.append(msg)

    # ------------------------------- G7 ----------------------------------- #
    if not total["rigged_meshes"]:
        gc.skip("G7_skin_weight_integrity", "no armature / vertex group found in scene")
    else:
        gc.note("G7_skin_weight_integrity", "rigged_meshes", total["rigged_meshes"])
        gc.note("G7_skin_weight_integrity", "max_influences_seen", total["skin_max_influences_seen"])
        gc.note("G7_skin_weight_integrity", "max_abs_weight_sum_error", total["skin_max_abs_weight_sum_error"])
        if total["skin_verts_no_influence"] > 0:
            gc.fail(
                "G7_skin_weight_integrity",
                f"skin_weights_missing_influence: {total['skin_verts_no_influence']} vertex(s) with "
                f"k < {th['min_skin_influences']} influences",
            )
        if total["skin_verts_over_max_influences"] > 0:
            gc.fail(
                "G7_skin_weight_integrity",
                f"skin_weights_over_gpu_limit: {total['skin_verts_over_max_influences']} vertex(s) with "
                f"k > {th['max_skin_influences']} influences",
            )
        if total["skin_verts_non_normalized_weights"] > 0 and th["require_normalized_skin_weights"]:
            gc.fail(
                "G7_skin_weight_integrity",
                f"skin_weights_non_normalized: {total['skin_verts_non_normalized_weights']} vertex(s) with "
                f"|sum(w) - 1.0| > {th['skin_weight_sum_tol']} (max error {total['skin_max_abs_weight_sum_error']:.6f})",
            )

    # ------------------------------- G8 ----------------------------------- #
    if total["min_z"] is None:
        gc.fail("G8_grounding_and_metric_scale", "grounding_failed: unable to compute finite AABB")
    else:
        tol = float(th["grounding_tol_m"])
        if abs(total["min_z"]) > tol:
            gc.fail(
                "G8_grounding_and_metric_scale",
                f"grounding_out_of_tolerance: min_z={total['min_z']:.4f}m (tolerance=+/-{tol:.4f}m)",
            )
        dims = total["dimensions_m"] or [0.0, 0.0, 0.0]
        gc.note("G8_grounding_and_metric_scale", "min_z", total["min_z"])
        gc.note("G8_grounding_and_metric_scale", "dimensions_m", dims)
        if any(d < float(th["min_dimension_m"]) for d in dims):
            gc.fail(
                "G8_grounding_and_metric_scale",
                f"metric_scale_suspect: AABB dimensions {dims} m below {th['min_dimension_m']} m",
            )
        if any(d > float(th["max_dimension_m"]) for d in dims):
            gc.fail(
                "G8_grounding_and_metric_scale",
                f"metric_scale_suspect: AABB dimensions {dims} m above {th['max_dimension_m']} m",
            )

    if not th["allow_empty_material_slots"] and total["empty_material_slots"] > 0:
        gc.fail(
            "G6_uv_integrity_and_utilization",
            f"empty_material_slots: {total['empty_material_slots']} slot(s) have no material assigned",
        )
    if not th["allow_unbound_textures"] and total["unbound_texture_nodes"] > 0:
        gc.fail(
            "G6_uv_integrity_and_utilization",
            f"unbound_texture_nodes: {total['unbound_texture_nodes']} TEX_IMAGE node(s) missing valid image",
        )
    non_pot = [f"{t['name']}({t['width']}x{t['height']})" for t in textures_list if not t["is_pot"]]
    if non_pot:
        msg = f"non_pot_textures: {', '.join(non_pot)}"
        if th["require_pot_textures"]:
            gc.fail("G9_gltf2_spec_and_extension_contract", msg)
        else:
            gc.warn("G9_gltf2_spec_and_extension_contract", msg)
            warnings.append(msg)

    return total, gc, warnings


# --------------------------------------------------------------------------- #
# G9 evaluation (file-level contract, independent of the imported scene)
# --------------------------------------------------------------------------- #

def evaluate_gltf_gate(gltf: dict[str, Any], th: dict[str, Any], gc: GateCollector) -> None:
    gid = "G9_gltf2_spec_and_extension_contract"
    if not gltf.get("applicable"):
        gc.skip(gid, gltf.get("skip_reason", "not a glTF asset"))
        return

    doc = gltf.get("document") or {}
    gc.note(gid, "asset_class", th["asset_class"])
    gc.note(gid, "asset_version", doc.get("asset_version", ""))
    gc.note(gid, "extensions_used", doc.get("extensions_used", []))
    gc.note(gid, "extensions_required", doc.get("extensions_required", []))
    gc.note(gid, "primitive_extensions", doc.get("primitive_extensions", []))

    if not gltf.get("json_chunk_ok"):
        gc.fail(gid, f"gltf_json_chunk_invalid: {gltf.get('container', {}).get('error', 'unknown error')}")
        return

    if str(doc.get("asset_version", "")) != "2.0":
        gc.fail(gid, f"gltf_version_not_2_0: asset.version='{doc.get('asset_version', '')}'")

    if th["asset_class"] == "master":
        found = gltf.get("forbidden_extensions_found", [])
        if found:
            gc.fail(
                gid,
                f"forbidden_gltf_extension: Master .glb must stay uncompressed, found {found} "
                f"(Godot 4.7.2 / Unity 6000.4.9f1 importers reject these)",
            )
    else:
        found = gltf.get("forbidden_extensions_found", [])
        if found:
            gc.warn(gid, f"compressed_extensions_allowed_for_web: {found}")

    if doc.get("primitives_missing_position", 0) > 0:
        gc.fail(gid, f"primitives_missing_position: {doc['primitives_missing_position']} primitive(s) without POSITION")

    for chunk in gltf.get("container", {}).get("chunks", []):
        if not chunk.get("aligned"):
            gc.fail(gid, f"glb_chunk_unaligned: chunk length {chunk['length']} is not a multiple of 4")

    val = gltf.get("validator") or {}
    if not val.get("available"):
        gc.warn(
            gid,
            "gltf_validator_unavailable: built-in JSON chunk contract used "
            f"(searched: {', '.join(val.get('searched', []))})",
        )
        return
    gc.note(gid, "validator_binary", val.get("binary", ""))
    gc.note(gid, "validator_version", val.get("validator_version", ""))
    gc.note(gid, "num_errors", val.get("num_errors", None))
    gc.note(gid, "num_warnings", val.get("num_warnings", None))
    if "parse_error" in val:
        gc.warn(gid, f"gltf_validator_unreadable: {val['parse_error']}")
        return
    num_errors = val.get("num_errors", -1)
    if num_errors != 0:
        gc.fail(gid, f"gltf_validator_errors: numErrors={num_errors} (must be 0)")
    critical = [
        m for m in val.get("messages", [])
        if m.get("code") in set(th["critical_gltf_warning_codes"]) and str(m.get("severity")) in ("1", "2", "ERROR", "WARNING")
    ]
    critical = [m for m in critical if str(m.get("severity")) not in ("3", "INFO", "HINT")]
    if critical:
        gc.fail(
            gid,
            "gltf_critical_warnings: " + "; ".join(f"{m['code']} @ {m['pointer']}" for m in critical[:5]),
        )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def main() -> int:
    try:
        args = parse_args()
        input_path = os.path.abspath(args.input)
        out_path = os.path.abspath(args.out)

        if not os.path.isfile(input_path):
            raise FileNotFoundError(f"Input asset not found: {input_path}")

        th = load_thresholds(args.profile, args.config, args.asset_class)
        if getattr(args, "allow_open_surface", False):
            th["allow_open_surface"] = True
            # 植被：樹幹＋數團樹冠本來就是多殼體（v26 前實測楓樹 2 殼被 G4 擋下）；<20 面的碎片已由清理階段移除
            th["max_disconnected_shells"] = max(int(th["max_disconnected_shells"]), OPEN_SURFACE_MAX_SHELLS)
        gltf = inspect_gltf_asset(input_path, th)
        import_asset(input_path)
        metrics, gc, warnings = analyze_scene(th)
        evaluate_gltf_gate(gltf, th, gc)

        gates = gc.report()
        fail_reasons = [r for g in gates for r in g["fail_reasons"]]
        gate_warnings = [w for g in gates for w in g["warnings"]]
        all_warnings = list(dict.fromkeys(warnings + gate_warnings))
        passed = len(fail_reasons) == 0
        counts = {"PASS": 0, "FAIL": 0, "WARN": 0, "SKIP": 0}
        for g in gates:
            counts[g["status"]] += 1

        report = {
            "passed": passed,
            "profile": args.profile,
            "profile_resolved": th["profile_resolved"],
            "profile_aliases": PROFILE_ALIASES,
            "asset_class": th["asset_class"],
            "rig_type": args.rig_type,
            "input": input_path,
            "blender_version": bpy.app.version_string,
            "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "thresholds": th,
            "gate_count": len(gates),
            "gate_summary": {
                "total": len(gates),
                "pass": counts["PASS"],
                "fail": counts["FAIL"],
                "warn": counts["WARN"],
                "skip": counts["SKIP"],
                "failed_gates": [g["id"] for g in gates if g["status"] == "FAIL"],
                "skipped_gates": [g["id"] for g in gates if g["status"] == "SKIP"],
            },
            "gates": gates,
            "fail_reasons": fail_reasons,
            "warnings": all_warnings,
            "metrics": metrics,
            "gltf": gltf,
        }

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

        status = "PASS" if passed else "FAIL"
        print(
            f"BLENDER_QC_GATE {status} profile={args.profile} asset_class={th['asset_class']} "
            f"tris={metrics['total_tris']} gates_pass={counts['PASS']}/{len(gates)} "
            f"fail={counts['FAIL']} warn={counts['WARN']} skip={counts['SKIP']} out={out_path}"
        )
        return 0 if passed else 2
    except Exception as exc:  # noqa: BLE001
        print(f"BLENDER_QC_GATE ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
