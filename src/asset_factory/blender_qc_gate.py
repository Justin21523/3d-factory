#!/usr/bin/env python3
"""Blender 4.5 LTS headless Tier-1 deterministic 3D geometry QC gate (Zero-LLM).

Invoked by Blender:
  blender --background --factory-startup --python src/asset_factory/blender_qc_gate.py -- \
    --input model.glb --profile prop --out report.json [--config qc_config.json]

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
import sys
from typing import Any

import bmesh
import bpy
from mathutils import Vector

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "prop": {
        "max_tris": 15000,
        "max_non_manifold_edges": 0,
        "max_non_manifold_verts": 0,
        "max_loose_verts": 0,
        "max_loose_edges": 0,
        "max_zero_area_faces": 0,
        "max_non_finite_verts": 0,
        "grounding_tol_m": 0.02,
        "require_uv": True,
        "allow_empty_material_slots": False,
        "allow_unbound_textures": False,
        "require_pot_textures": False,
        "max_disconnected_shells": 1,
        "weld_dist": 1e-6,
        "zero_area_eps": 1e-8,
    },
    "hero": {
        "max_tris": 50000,
        "max_non_manifold_edges": 0,
        "max_non_manifold_verts": 0,
        "max_loose_verts": 0,
        "max_loose_edges": 0,
        "max_zero_area_faces": 0,
        "max_non_finite_verts": 0,
        "grounding_tol_m": 0.02,
        "require_uv": True,
        "allow_empty_material_slots": False,
        "allow_unbound_textures": False,
        "require_pot_textures": False,
        "max_disconnected_shells": 8,
        "weld_dist": 1e-6,
        "zero_area_eps": 1e-8,
    },
    "env": {
        "max_tris": 30000,
        "max_non_manifold_edges": 0,
        "max_non_manifold_verts": 0,
        "max_loose_verts": 0,
        "max_loose_edges": 0,
        "max_zero_area_faces": 0,
        "max_non_finite_verts": 0,
        "grounding_tol_m": 0.02,
        "require_uv": True,
        "allow_empty_material_slots": False,
        "allow_unbound_textures": False,
        "require_pot_textures": False,
        "max_disconnected_shells": 64,
        "weld_dist": 1e-6,
        "zero_area_eps": 1e-8,
    },
}


def is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []

    ap = argparse.ArgumentParser(description="Blender headless Tier-1 deterministic 3D QC Gate")
    ap.add_argument("--input", required=True, help="Path to 3D asset (.glb, .gltf, .obj, .fbx)")
    ap.add_argument("--profile", choices=sorted(DEFAULT_PROFILES.keys()), default="prop")
    ap.add_argument("--out", required=True, help="Output JSON report path")
    ap.add_argument("--config", help="Optional JSON config overriding profile thresholds")
    return ap.parse_args(argv)


def load_thresholds(profile: str, config_path: str | None) -> dict[str, Any]:
    th = dict(DEFAULT_PROFILES[profile])
    if config_path:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError("Config JSON root must be an object")
        # Support both {"profiles": {"prop": {...}}} and flat {"max_tris": ...}
        if isinstance(cfg.get("profiles"), dict) and isinstance(cfg["profiles"].get(profile), dict):
            th.update(cfg["profiles"][profile])
        for k, v in cfg.items():
            if k != "profiles" and k in th:
                th[k] = v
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


def count_connected_face_shells(bm: bmesh.types.BMesh) -> int:
    """Count disconnected face shells via BFS over vertex-adjacent faces."""
    bm.faces.ensure_lookup_table()
    visited = set()
    shells = 0
    for face in bm.faces:
        if face.index in visited:
            continue
        shells += 1
        queue = collections.deque([face])
        visited.add(face.index)
        while queue:
            cur = queue.popleft()
            for v in cur.verts:
                for nb in v.link_faces:
                    if nb.index not in visited:
                        visited.add(nb.index)
                        queue.append(nb)
    return shells


def analyze_scene(th: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
    fail_reasons: list[str] = []
    warnings: list[str] = []

    if not mesh_objs:
        metrics = {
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
            "non_finite_verts": 0,
            "disconnected_shells": 0,
            "aabb_min": None,
            "aabb_max": None,
            "dimensions_m": None,
            "min_z": None,
            "meshes_without_uv": [],
            "non_finite_uv_meshes": [],
            "empty_material_slots": 0,
            "unbound_texture_nodes": 0,
            "textures": [],
            "all_textures_pot": True,
            "per_mesh": [],
        }
        fail_reasons.append("no_mesh_objects: scene contains 0 mesh objects")
        return metrics, fail_reasons, warnings

    total_verts_raw = 0
    total_verts_welded = 0
    total_edges_welded = 0
    total_faces = 0
    total_tris = 0
    total_nm_edges = 0
    total_boundary_edges = 0
    total_nm_verts = 0
    total_loose_verts = 0
    total_loose_edges = 0
    total_zero_area_faces = 0
    total_degenerate_normals = 0
    total_non_finite_verts = 0
    total_shells = 0

    aabb_min = Vector((math.inf, math.inf, math.inf))
    aabb_max = Vector((-math.inf, -math.inf, -math.inf))
    any_finite_vert = False

    meshes_without_uv: list[str] = []
    non_finite_uv_meshes: list[str] = []
    empty_material_slots = 0
    unbound_texture_nodes = 0
    seen_textures: dict[str, dict[str, Any]] = {}
    per_mesh: list[dict[str, Any]] = []

    weld_dist = float(th["weld_dist"])
    zero_area_eps = float(th["zero_area_eps"])

    for obj in mesh_objs:
        mesh = obj.data
        mat = obj.matrix_world

        # Scale sanity warnings
        sx, sy, sz = obj.scale.x, obj.scale.y, obj.scale.z
        if sx < 0 or sy < 0 or sz < 0:
            warnings.append(f"negative_scale: mesh '{obj.name}' has negative scale ({sx:.4f}, {sy:.4f}, {sz:.4f})")
        elif any(abs(s - 1.0) > 1e-3 for s in (sx, sy, sz)):
            warnings.append(f"unapplied_scale: mesh '{obj.name}' has scale ({sx:.4f}, {sy:.4f}, {sz:.4f})")

        # Exact triangle count
        mesh.calc_loop_triangles()
        obj_tris = len(mesh.loop_triangles)
        total_tris += obj_tris

        # Raw finite coordinate & world-space AABB check
        obj_non_finite = 0
        raw_vert_count = len(mesh.vertices)
        total_verts_raw += raw_vert_count
        for v in mesh.vertices:
            local_co = v.co
            if not (math.isfinite(local_co.x) and math.isfinite(local_co.y) and math.isfinite(local_co.z)):
                obj_non_finite += 1
                continue
            wco = mat @ local_co
            if not (math.isfinite(wco.x) and math.isfinite(wco.y) and math.isfinite(wco.z)):
                obj_non_finite += 1
                continue
            any_finite_vert = True
            aabb_min.x = min(aabb_min.x, wco.x)
            aabb_min.y = min(aabb_min.y, wco.y)
            aabb_min.z = min(aabb_min.z, wco.z)
            aabb_max.x = max(aabb_max.x, wco.x)
            aabb_max.y = max(aabb_max.y, wco.y)
            aabb_max.z = max(aabb_max.z, wco.z)
        total_non_finite_verts += obj_non_finite

        # Build bmesh in world space and weld glTF/OBJ split seams for true geometric topology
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
        obj_nm_edges = sum(1 for e in bm.edges if not e.is_manifold)
        obj_boundary_edges = sum(1 for e in bm.edges if e.is_boundary)
        obj_nm_verts = sum(1 for v in bm.verts if not v.is_manifold)

        obj_zero_area = 0
        obj_degen_norm = 0
        for f in bm.faces:
            area = f.calc_area()
            if (not math.isfinite(area)) or area < zero_area_eps:
                obj_zero_area += 1
            n = f.normal
            if not (math.isfinite(n.x) and math.isfinite(n.y) and math.isfinite(n.z)) or n.length < zero_area_eps:
                obj_degen_norm += 1

        obj_shells = count_connected_face_shells(bm)
        bm.free()

        total_verts_welded += obj_verts_w
        total_edges_welded += obj_edges_w
        total_faces += obj_faces
        total_loose_verts += obj_loose_verts
        total_loose_edges += obj_loose_edges
        total_nm_edges += obj_nm_edges
        total_boundary_edges += obj_boundary_edges
        total_nm_verts += obj_nm_verts
        total_zero_area_faces += obj_zero_area
        total_degenerate_normals += obj_degen_norm
        total_shells += obj_shells

        # UV checks
        uv_count = len(mesh.uv_layers)
        if uv_count == 0:
            meshes_without_uv.append(obj.name)
        else:
            uv_bad = False
            for uv_layer in mesh.uv_layers:
                for loop_uv in uv_layer.data:
                    if not (math.isfinite(loop_uv.uv.x) and math.isfinite(loop_uv.uv.y)):
                        uv_bad = True
                        break
                if uv_bad:
                    break
            if uv_bad:
                non_finite_uv_meshes.append(obj.name)

        # Material & texture checks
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

        empty_material_slots += obj_empty_slots
        unbound_texture_nodes += obj_unbound_tex

        per_mesh.append(
            {
                "name": obj.name,
                "verts_raw": raw_vert_count,
                "verts_welded": obj_verts_w,
                "faces": obj_faces,
                "tris": obj_tris,
                "non_manifold_edges": obj_nm_edges,
                "non_manifold_verts": obj_nm_verts,
                "loose_verts": obj_loose_verts,
                "loose_edges": obj_loose_edges,
                "zero_area_faces": obj_zero_area,
                "non_finite_verts": obj_non_finite,
                "disconnected_shells": obj_shells,
                "uv_layers": uv_count,
                "material_slots": len(obj.material_slots),
            }
        )

    textures_list = list(seen_textures.values())
    all_textures_pot = all(t["is_pot"] for t in textures_list) if textures_list else True

    if any_finite_vert:
        aabb_min_list = [round(aabb_min.x, 6), round(aabb_min.y, 6), round(aabb_min.z, 6)]
        aabb_max_list = [round(aabb_max.x, 6), round(aabb_max.y, 6), round(aabb_max.z, 6)]
        dims_list = [
            round(aabb_max.x - aabb_min.x, 6),
            round(aabb_max.y - aabb_min.y, 6),
            round(aabb_max.z - aabb_min.z, 6),
        ]
        min_z = round(aabb_min.z, 6)
    else:
        aabb_min_list = None
        aabb_max_list = None
        dims_list = None
        min_z = None

    metrics: dict[str, Any] = {
        "mesh_object_count": len(mesh_objs),
        "total_verts_raw": total_verts_raw,
        "total_verts_welded": total_verts_welded,
        "total_edges_welded": total_edges_welded,
        "total_faces": total_faces,
        "total_tris": total_tris,
        "non_manifold_edges": total_nm_edges,
        "boundary_edges": total_boundary_edges,
        "non_manifold_verts": total_nm_verts,
        "loose_verts": total_loose_verts,
        "loose_edges": total_loose_edges,
        "zero_area_faces": total_zero_area_faces,
        "degenerate_normals": total_degenerate_normals,
        "non_finite_verts": total_non_finite_verts,
        "disconnected_shells": total_shells,
        "aabb_min": aabb_min_list,
        "aabb_max": aabb_max_list,
        "dimensions_m": dims_list,
        "min_z": min_z,
        "meshes_without_uv": meshes_without_uv,
        "non_finite_uv_meshes": non_finite_uv_meshes,
        "empty_material_slots": empty_material_slots,
        "unbound_texture_nodes": unbound_texture_nodes,
        "textures": textures_list,
        "all_textures_pot": all_textures_pot,
        "per_mesh": per_mesh,
    }

    # --- Gate evaluation ---
    if total_nm_edges > int(th["max_non_manifold_edges"]):
        fail_reasons.append(
            f"non_manifold_edges: {total_nm_edges} > {th['max_non_manifold_edges']} (boundary_edges={total_boundary_edges})"
        )
    if total_nm_verts > int(th["max_non_manifold_verts"]):
        fail_reasons.append(f"non_manifold_verts: {total_nm_verts} > {th['max_non_manifold_verts']}")
    if total_loose_verts > int(th["max_loose_verts"]):
        fail_reasons.append(f"loose_verts: {total_loose_verts} > {th['max_loose_verts']}")
    if total_loose_edges > int(th["max_loose_edges"]):
        fail_reasons.append(f"loose_edges: {total_loose_edges} > {th['max_loose_edges']}")
    if total_zero_area_faces > int(th["max_zero_area_faces"]):
        fail_reasons.append(f"zero_area_faces: {total_zero_area_faces} > {th['max_zero_area_faces']}")
    if total_non_finite_verts > int(th["max_non_finite_verts"]):
        fail_reasons.append(f"non_finite_verts: {total_non_finite_verts} > {th['max_non_finite_verts']}")
    if total_tris > int(th["max_tris"]):
        fail_reasons.append(f"triangle_budget_exceeded: {total_tris} > {th['max_tris']}")
    if total_tris == 0:
        fail_reasons.append("empty_geometry: total_tris == 0")

    if min_z is None:
        fail_reasons.append("grounding_failed: unable to compute finite AABB")
    else:
        tol = float(th["grounding_tol_m"])
        if abs(min_z) > tol:
            fail_reasons.append(f"grounding_out_of_tolerance: min_z={min_z:.4f}m (tolerance=+/-{tol:.4f}m)")

    if th["require_uv"] and meshes_without_uv:
        fail_reasons.append(f"missing_uv_layer: meshes without UV = {meshes_without_uv}")
    if non_finite_uv_meshes:
        fail_reasons.append(f"non_finite_uv: meshes with NaN/Inf UV = {non_finite_uv_meshes}")

    if not th["allow_empty_material_slots"] and empty_material_slots > 0:
        fail_reasons.append(f"empty_material_slots: {empty_material_slots} slot(s) have no material assigned")
    if not th["allow_unbound_textures"] and unbound_texture_nodes > 0:
        fail_reasons.append(f"unbound_texture_nodes: {unbound_texture_nodes} TEX_IMAGE node(s) missing valid image")

    non_pot = [f"{t['name']}({t['width']}x{t['height']})" for t in textures_list if not t["is_pot"]]
    if non_pot:
        msg = f"non_pot_textures: {', '.join(non_pot)}"
        if th["require_pot_textures"]:
            fail_reasons.append(msg)
        else:
            warnings.append(msg)

    if total_shells > int(th["max_disconnected_shells"]):
        fail_reasons.append(
            f"disconnected_shells: {total_shells} > {th['max_disconnected_shells']}"
        )

    if total_degenerate_normals > 0:
        warnings.append(f"degenerate_normals: {total_degenerate_normals} face(s) with near-zero/non-finite normal")

    return metrics, fail_reasons, warnings


def main() -> int:
    try:
        args = parse_args()
        input_path = os.path.abspath(args.input)
        out_path = os.path.abspath(args.out)

        if not os.path.isfile(input_path):
            raise FileNotFoundError(f"Input asset not found: {input_path}")

        th = load_thresholds(args.profile, args.config)
        import_asset(input_path)
        metrics, fail_reasons, warnings = analyze_scene(th)
        passed = len(fail_reasons) == 0

        report = {
            "passed": passed,
            "profile": args.profile,
            "input": input_path,
            "blender_version": bpy.app.version_string,
            "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "thresholds": th,
            "fail_reasons": fail_reasons,
            "warnings": warnings,
            "metrics": metrics,
        }

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

        status = "PASS" if passed else "FAIL"
        print(f"BLENDER_QC_GATE {status} profile={args.profile} tris={metrics['total_tris']} out={out_path}")
        return 0 if passed else 2
    except Exception as exc:
        print(f"BLENDER_QC_GATE ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
