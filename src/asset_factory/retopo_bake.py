#!/usr/bin/env python3
"""Blender 4.5.17 LTS headless retopology, UV unwrap, Cycles PBR bake & dual-track GLB export.

Invoked via Blender:
  blender --background --factory-startup --python src/asset_factory/retopo_bake.py -- \
    --input high.glb --out-dir /path/out --profile prop --target-tris 4000 \
    --tex-size 1024 [--cpu-fallback] [--web-derivative] [--report bake_report.json]

Key contracts (DR-B1):
  - hero: bmesh clean -> Voxel Remesh (bbox_diag / 300) -> QuadriFlow (use_mesh_symmetry=True),
          graceful fallback to Decimate on failure.
  - prop / modular: NEVER Voxel Remesh; edge-preserving simplification (PyMeshLab QSLIM if
          installed, else Blender Decimate/Planar), dihedral > 35 deg sharp marking, WeightedNormal.
  - UV: xatlas if installed, else Blender smart_project + pack_islands, strictly clamped to [0, 1]^2,
        reporting texel density (px/m).
  - Bake: Cycles OPTIX -> CUDA probe (or --cpu-fallback), use_denoising=False, high-poly channel
          emission EMIT bake (Base Color, Roughness, Metallic), TANGENT Normal, AO -> packed ORM
          (R=AO, G=Roughness, B=Metallic).
  - Export: uncompressed asset_master.glb (Draco off, tangents on, grounded min_z=0). Optional
            .web.glb via @gltf-transform/cli if available (warning only if missing).
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import math
import os
import shutil
import subprocess
import sys
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Vector

DEFAULT_TARGET_TRIS: dict[str, int] = {
    # TRELLIS 輸出約 12–20 萬面；2000/5000 面會把建築與細枝砍成破面，觸發修補鏈與體素兜底
    "hero": 30000,
    "prop": 14000,
    "modular": 20000,
}

# Hard caps aligned with P3-5A-Fix blender_qc_gate.py G5
PROFILE_MAX_TRIS: dict[str, int] = {
    "hero": 35000,
    "prop": 18000,
    "modular": 25000,
}

SHARP_ANGLE_RAD = math.radians(35.0)
UV_ISLAND_MARGIN = 0.0


# --------------------------------------------------------------------------- #
# Import / geometry utilities
# --------------------------------------------------------------------------- #

def import_asset(filepath: str) -> None:
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=filepath)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=filepath)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=filepath)
    else:
        raise ValueError(f"Unsupported input format: {ext}")
    bpy.context.view_layer.update()


def join_mesh_objects(objs: list[bpy.types.Object], name: str = "AssetHigh") -> bpy.types.Object:
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        if o.data and o.data.users > 1:
            o.data = o.data.copy()
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if len(objs) > 1:
        bpy.ops.object.join()
    joined = bpy.context.view_layer.objects.active
    joined.name = name
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    bpy.context.view_layer.update()
    return joined


def get_bbox_stats(obj: bpy.types.Object) -> tuple[Vector, Vector, float]:
    mat = obj.matrix_world
    mn = Vector((math.inf, math.inf, math.inf))
    mx = Vector((-math.inf, -math.inf, -math.inf))
    for v in obj.data.vertices:
        w = mat @ v.co
        mn.x, mn.y, mn.z = min(mn.x, w.x), min(mn.y, w.y), min(mn.z, w.z)
        mx.x, mx.y, mx.z = max(mx.x, w.x), max(mx.y, w.y), max(mx.z, w.z)
    diag = (mx - mn).length if math.isfinite(mn.x) else 1.0
    return mn, mx, max(diag, 1e-4)


def count_tris(obj: bpy.types.Object) -> int:
    obj.data.calc_loop_triangles()
    return len(obj.data.loop_triangles)


def cleanup_bmesh(obj: bpy.types.Object, remove_micro_fragments: bool = True, weld_dist: float = 1e-6) -> dict[str, int]:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    verts_before = len(bm.verts)

    if len(bm.verts) > 0:
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=weld_dist)

    # Remove loose vertices & edges
    loose_edges = [e for e in bm.edges if len(e.link_faces) == 0]
    if loose_edges:
        bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
    loose_verts = [v for v in bm.verts if len(v.link_edges) == 0]
    if loose_verts:
        bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")

    # Step 2: Delete < 1% isolated inner shells & micro-fragments when a dominant shell exists
    removed_frags = 0
    if remove_micro_fragments and len(bm.faces) > 0:
        bm.faces.ensure_lookup_table()
        total_faces = len(bm.faces)
        visited = set()
        components: list[list[bmesh.types.BMFace]] = []
        for f in bm.faces:
            if f.index in visited:
                continue
            comp = []
            q = collections.deque([f])
            visited.add(f.index)
            while q:
                cur = q.popleft()
                comp.append(cur)
                for v in cur.verts:
                    for nb in v.link_faces:
                        if nb.index not in visited:
                            visited.add(nb.index)
                            q.append(nb)
            components.append(comp)
        if len(components) > 1:
            components.sort(key=len, reverse=True)
            cutoff = max(20, int(total_faces * 0.01))
            drop_faces = []
            for comp in components[1:]:
                if len(comp) < cutoff:
                    drop_faces.extend(comp)
                    removed_frags += 1
            if drop_faces and len(drop_faces) < total_faces * 0.45:
                bmesh.ops.delete(bm, geom=drop_faces, context="FACES")

    # Step 3: Remove non-manifold (>=3 faces on edge) and pinch fan faces
    if len(bm.faces) > 0:
        nm_faces = set()
        for e in bm.edges:
            if len(e.link_faces) >= 3:
                for f in e.link_faces[2:]:
                    nm_faces.add(f)
        for v in bm.verts:
            if not v.is_manifold and len(v.link_faces) > 0:
                for f in v.link_faces:
                    if any(e.is_boundary for e in f.edges):
                        nm_faces.add(f)
        if nm_faces and len(nm_faces) < len(bm.faces) * 0.25:
            bmesh.ops.delete(bm, geom=list(nm_faces), context="FACES")

    # Step 4: Fill small boundary holes and clean loose geometry
    b_edges = [e for e in bm.edges if e.is_boundary]
    if b_edges:
        try:
            bmesh.ops.holes_fill(bm, edges=b_edges, sides=8)
        except Exception:
            pass
    loose_edges2 = [e for e in bm.edges if len(e.link_faces) == 0]
    if loose_edges2:
        bmesh.ops.delete(bm, geom=loose_edges2, context="EDGES")
    loose_verts2 = [v for v in bm.verts if len(v.link_edges) == 0]
    if loose_verts2:
        bmesh.ops.delete(bm, geom=loose_verts2, context="VERTS")

    if len(bm.faces) > 0:
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        try:
            if bm.calc_volume(signed=True) < 0:
                bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
        except Exception:
            pass

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return {
        "verts_before": verts_before,
        "verts_after": len(obj.data.vertices),
        "removed_micro_fragments": removed_frags,
    }


def split_bowtie_vertex(bm: Any, v: Any, nudge_m: float = 2e-4) -> int:
    """把只在頂點 v 相接的多個面扇拆開：第 2 個起的面扇改用新頂點重建（在 UV 展開前執行）。"""
    faces = list(v.link_faces)
    parent = {f: f for f in faces}

    def find(f):
        while parent[f] is not f:
            parent[f] = parent[parent[f]]
            f = parent[f]
        return f

    for e in v.link_edges:
        lf = [f for f in e.link_faces if f in parent]
        if len(lf) == 2:
            parent[find(lf[0])] = find(lf[1])
    fans: dict[Any, list[Any]] = {}
    for f in faces:
        fans.setdefault(find(f), []).append(f)
    groups = sorted(fans.values(), key=len, reverse=True)
    if len(groups) < 2:
        return 0
    for fan in groups[1:]:
        c = sum((f.calc_center_median() for f in fan), Vector()) / len(fan)
        d = c - v.co
        nv = bm.verts.new(v.co + (d.normalized() * min(nudge_m, d.length * 0.25) if d.length > 1e-9 else Vector()))
        specs = [([nv if x == v else x for x in f.verts], f.material_index, f.smooth) for f in fan]
        for f in fan:
            bm.faces.remove(f)
        for verts, mat, smooth in specs:
            try:
                nf = bm.faces.new(verts)
                nf.material_index, nf.smooth = mat, smooth
            except ValueError:
                pass
    return len(groups) - 1


def enforce_manifold(obj: bpy.types.Object, max_rounds: int = 10) -> dict[str, int]:
    """減面後收尾：去掉非流形邊／蝴蝶結頂點周圍的面，再補洞，直到封閉流形。

    只動壞掉的局部（通常 <0.5% 面），不做體素重建，保留原始造型。
    """
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    removed = filled = 0
    rounds = 0
    diag = 0.0
    if bm.verts:
        xs = [v.co for v in bm.verts]
        lo = Vector((min(c.x for c in xs), min(c.y for c in xs), min(c.z for c in xs)))
        hi = Vector((max(c.x for c in xs), max(c.y for c in xs), max(c.z for c in xs)))
        diag = (hi - lo).length
    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)
    for rounds in range(1, max_rounds + 1):
        if rounds > 1:
            # 補不起來的小縫：只合併邊界頂點（距離隨輪數放大）
            bverts = list({v for e in bm.edges if e.is_boundary for v in e.verts})
            if bverts and diag > 0:
                bmesh.ops.remove_doubles(bm, verts=bverts, dist=diag * 0.0015 * rounds)
        # 蝴蝶結頂點：多個面扇只在一點相接 → 拆成各自的頂點，並往各自面扇內移 0.2 mm
        # （QC 以 1e-6 m 焊接，若不移開會被重新合併）。只刪面的話茂密樹冠會刪掉近 18% 的面。
        bowties = [v for v in bm.verts if v.link_faces and not v.is_manifold and not v.is_boundary
                   and all(len(e.link_faces) <= 2 for e in v.link_edges)]
        for v in bowties:
            if not v.is_valid:
                continue
            split_bowtie_vertex(bm, v)
        loose_e = [e for e in bm.edges if not e.link_faces]
        if loose_e:
            bmesh.ops.delete(bm, geom=loose_e, context="EDGES")
        bad = {f for e in bm.edges if len(e.link_faces) >= 3 for f in e.link_faces}
        bad |= {f for v in bm.verts if v.link_faces and not v.is_manifold and not v.is_boundary for f in v.link_faces}
        if bad:
            if len(bad) > len(bm.faces) * 0.15:
                break
            removed += len(bad)
            bmesh.ops.delete(bm, geom=list(bad), context="FACES")
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context="VERTS")
        # 刪掉 <20 面的碎殼（刪面後常留下的小島）
        seen: set[int] = set()
        bm.faces.ensure_lookup_table()
        small: list[Any] = []
        for f in bm.faces:
            if f.index in seen:
                continue
            comp, stack = [], [f]
            seen.add(f.index)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for e in cur.edges:
                    for nb in e.link_faces:
                        if nb.index not in seen:
                            seen.add(nb.index)
                            stack.append(nb)
            if len(comp) < 20:
                small.extend(comp)
        if small and len(small) < len(bm.faces) * 0.02:
            bmesh.ops.delete(bm, geom=small, context="FACES")
            loose = [v for v in bm.verts if not v.link_faces]
            if loose:
                bmesh.ops.delete(bm, geom=loose, context="VERTS")
        b_edges = [e for e in bm.edges if e.is_boundary]
        if b_edges:
            res = bmesh.ops.holes_fill(bm, edges=b_edges, sides=0)
            new_faces = res.get("faces", [])
            filled += len(new_faces)
            if new_faces:
                bmesh.ops.triangulate(bm, faces=new_faces)
        bmesh.ops.dissolve_degenerate(bm, dist=1e-6, edges=list(bm.edges))
        # 匯出 glTF 時會三角化；先自己三角化，確保檢查到的拓撲就是匯出的拓撲
        bmesh.ops.triangulate(bm, faces=list(bm.faces))
        nm_e = sum(1 for e in bm.edges if not e.is_manifold)
        nm_v = sum(1 for v in bm.verts if not v.is_manifold)
        if nm_e == 0 and nm_v == 0:
            break
    if bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        try:
            if bm.calc_volume(signed=True) < 0:
                bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
        except Exception:
            pass
    nm_e = sum(1 for e in bm.edges if not e.is_manifold)
    nm_v = sum(1 for v in bm.verts if not v.is_manifold)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return {"rounds": rounds, "faces_removed": removed, "faces_filled": filled,
            "non_manifold_edges_left": nm_e, "non_manifold_verts_left": nm_v}


def ground_to_zero(obj: bpy.types.Object) -> float:
    mn, _mx, _diag = get_bbox_stats(obj)
    if not math.isfinite(mn.z) or abs(mn.z) <= 1e-7:
        return 0.0
    shift_z = -mn.z
    obj.location.z += shift_z
    bpy.context.view_layer.update()
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    return float(shift_z)


def mark_sharp_by_dihedral(obj: bpy.types.Object, angle_rad: float = SHARP_ANGLE_RAD) -> int:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    marked = 0
    for e in bm.edges:
        if len(e.link_faces) == 2:
            n0 = e.link_faces[0].normal
            n1 = e.link_faces[1].normal
            if n0.length > 1e-8 and n1.length > 1e-8:
                ang = n0.angle(n1)
                if ang > angle_rad:
                    e.smooth = False
                    marked += 1
                else:
                    e.smooth = True
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return marked


def ensure_clean_decimate(obj: bpy.types.Object, target_tris: int, planar_first: bool = False) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    cur_tris = count_tris(obj)
    if planar_first and cur_tris > target_tris:
        pm = obj.modifiers.new(name="PlanarDecimate", type="DECIMATE")
        pm.decimate_type = "DISSOLVE"
        pm.angle_limit = math.radians(5.0)
        bpy.ops.object.modifier_apply(modifier=pm.name)
        cur_tris = count_tris(obj)

    if cur_tris > target_tris and cur_tris > 0:
        ratio = max(0.01, min(1.0, target_tris / float(cur_tris)))
        dm = obj.modifiers.new(name="CollapseDecimate", type="DECIMATE")
        dm.decimate_type = "COLLAPSE"
        dm.ratio = ratio
        dm.use_collapse_triangulate = False
        bpy.ops.object.modifier_apply(modifier=dm.name)

    cleanup_bmesh(obj, remove_micro_fragments=False)


# --------------------------------------------------------------------------- #
# Retopology (profile-specific)
# --------------------------------------------------------------------------- #

def retopologize_low_poly(
    low_obj: bpy.types.Object,
    profile: str,
    target_tris: int,
    warnings: list[str],
) -> dict[str, Any]:
    cleanup_info = cleanup_bmesh(low_obj, remove_micro_fragments=True)
    tris_before = count_tris(low_obj)
    _mn, _mx, bbox_diag = get_bbox_stats(low_obj)

    bpy.ops.object.select_all(action="DESELECT")
    low_obj.select_set(True)
    bpy.context.view_layer.objects.active = low_obj

    method = "none"
    sharp_edges = 0

    if profile == "hero":
        voxel_size = max(1e-4, bbox_diag / 300.0)
        try:
            rem = low_obj.modifiers.new(name="HeroVoxelRemesh", type="REMESH")
            rem.mode = "VOXEL"
            rem.voxel_size = voxel_size
            rem.use_smooth_shade = True
            bpy.ops.object.modifier_apply(modifier=rem.name)
            qf_faces = max(100, target_tris // 2)
            res = bpy.ops.object.quadriflow_remesh(
                use_mesh_symmetry=True,
                target_faces=qf_faces,
                use_preserve_sharp=False,
                use_preserve_boundary=False,
            )
            if "FINISHED" in res and count_tris(low_obj) > 0:
                method = "voxel_remesh+quadriflow"
            else:
                raise RuntimeError(f"quadriflow_remesh returned {res}")
        except Exception as exc:
            warnings.append(f"quadriflow_fallback_to_decimate: {exc}")
            ensure_clean_decimate(low_obj, target_tris, planar_first=False)
            method = "decimate_fallback"

        if count_tris(low_obj) > target_tris:
            ensure_clean_decimate(low_obj, target_tris, planar_first=False)
            method += "+decimate_cap"
    else:
        # prop / modular: STRICTLY NO Voxel Remesh
        used_pymeshlab = False
        try:
            import pymeshlab  # type: ignore

            ms = pymeshlab.MeshSet()
            mesh = low_obj.data
            mesh.calc_loop_triangles()
            verts = np.array([[v.co.x, v.co.y, v.co.z] for v in mesh.vertices], dtype=np.float64)
            faces = np.array([list(t.vertices) for t in mesh.loop_triangles], dtype=np.int32)
            ms.add_mesh(pymeshlab.Mesh(verts, faces))
            ms.meshing_decimation_quadric_edge_collapse(
                targetfacenum=max(12, target_tris),
                preserveboundary=True,
                preservenormal=True,
                preservetopology=True,
                planarquadric=True,
            )
            cm = ms.current_mesh()
            new_verts = cm.vertex_matrix().tolist()
            new_faces = cm.face_matrix().tolist()
            new_mesh = bpy.data.meshes.new(low_obj.data.name + "_qslim")
            new_mesh.from_pydata(new_verts, [], new_faces)
            new_mesh.update()
            low_obj.data = new_mesh
            used_pymeshlab = True
            method = "pymeshlab_qslim"
        except ImportError:
            warnings.append("pymeshlab_unavailable_using_blender_decimate")
        except Exception as exc:
            warnings.append(f"pymeshlab_qslim_failed_fallback_decimate: {exc}")

        if not used_pymeshlab:
            ensure_clean_decimate(low_obj, target_tris, planar_first=(profile == "modular"))
            method = "blender_decimate_edge_preserving"

        sharp_edges = mark_sharp_by_dihedral(low_obj, SHARP_ANGLE_RAD)
        # Apply WeightedNormal modifier (keep_sharp=True) for crisp hard-surface shading
        try:
            wn = low_obj.modifiers.new(name="WeightedNormal", type="WEIGHTED_NORMAL")
            wn.keep_sharp = True
            bpy.ops.object.modifier_apply(modifier=wn.name)
        except Exception as exc:
            warnings.append(f"weighted_normal_skipped: {exc}")

    # Final safety cleanup (no inverted/degenerate geometry)
    cleanup_bmesh(low_obj, remove_micro_fragments=False)
    manifold_info = enforce_manifold(low_obj)
    tris_after = count_tris(low_obj)
    return {
        "method": method,
        "tris_before": tris_before,
        "tris_after": tris_after,
        "target_tris": target_tris,
        "sharp_edges_marked": sharp_edges,
        "cleanup": cleanup_info,
        "manifold": manifold_info,
    }


# --------------------------------------------------------------------------- #
# UV unwrap & packing + Texel Density
# --------------------------------------------------------------------------- #

def unwrap_and_pack_uv(obj: bpy.types.Object, tex_size: int, warnings: list[str]) -> dict[str, Any]:
    mesh = obj.data
    if len(mesh.uv_layers) == 0:
        mesh.uv_layers.new(name="UVMap")
    uv_layer = mesh.uv_layers[0]
    mesh.uv_layers.active = uv_layer

    method = "blender_smart_project+pack"
    used_xatlas = False
    try:
        import xatlas  # type: ignore

        mesh.calc_loop_triangles()
        verts = np.array([[v.co.x, v.co.y, v.co.z] for v in mesh.vertices], dtype=np.float32)
        faces = np.array([list(t.vertices) for t in mesh.loop_triangles], dtype=np.uint32)
        vmapping, indices, uvs = xatlas.parametrize(verts, faces)
        new_verts = verts[vmapping].tolist()
        new_faces = indices.reshape((-1, 3)).tolist()
        new_mesh = bpy.data.meshes.new(mesh.name + "_xatlas")
        new_mesh.from_pydata(new_verts, [], new_faces)
        uv_l = new_mesh.uv_layers.new(name="UVMap")
        uv_arr = np.asarray(uvs, dtype=np.float32)
        for poly in new_mesh.polygons:
            for li in poly.loop_indices:
                vi = new_mesh.loops[li].vertex_index
                uv_l.data[li].uv = (float(uv_arr[vi, 0]), float(uv_arr[vi, 1]))
        new_mesh.update()
        obj.data = new_mesh
        used_xatlas = True
        method = "xatlas"
    except ImportError:
        warnings.append("xatlas_unavailable_using_blender_smart_project")
    except Exception as exc:
        warnings.append(f"xatlas_failed_fallback_smart_project: {exc}")

    if not used_xatlas:
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(
            angle_limit=math.radians(66.0),
            # 減面後常有數千個 UV 島；每島 0.02 邊距會把總面積壓到 <1%（貼圖糊），
            # 背景模式的 pack_islands 也會把 0.43 縮成 0.06。實測 margin=0 且不 repack 最佳。
            island_margin=UV_ISLAND_MARGIN,
            area_weight=0.0,
            correct_aspect=True,
            scale_to_bounds=False,
        )
        bpy.ops.object.mode_set(mode="OBJECT")

    # Guarantee strictly inside [0, 1]^2 (G6 hard gate compliance)
    uv_data = obj.data.uv_layers[0].data
    if len(uv_data) > 0:
        coords = np.empty(len(uv_data) * 2, dtype=np.float64)
        uv_data.foreach_get("uv", coords)
        uv2 = coords.reshape((-1, 2))
        umin = uv2.min(axis=0)
        umax = uv2.max(axis=0)
        span = np.maximum(umax - umin, 1e-8)
        if np.any(umin < 0.0) or np.any(umax > 1.0):
            # Fit cleanly into [0.005, 0.995]^2
            uv2 = 0.005 + (uv2 - umin) / span * 0.99
            uv_data.foreach_set("uv", uv2.reshape(-1))
        obj.data.update()

    # Compute world area & UV area for texel density (px/m)
    mesh = obj.data
    uv_l = mesh.uv_layers[0].data
    world_area = 0.0
    uv_area = 0.0
    for poly in mesh.polygons:
        world_area += poly.area
        lis = list(poly.loop_indices)
        if len(lis) >= 3:
            p0 = uv_l[lis[0]].uv
            for k in range(1, len(lis) - 1):
                p1 = uv_l[lis[k]].uv
                p2 = uv_l[lis[k + 1]].uv
                uv_area += 0.5 * abs((p1.x - p0.x) * (p2.y - p0.y) - (p2.x - p0.x) * (p1.y - p0.y))

    texel_density = (math.sqrt(max(uv_area, 0.0)) * tex_size) / math.sqrt(max(world_area, 1e-8))
    return {
        "method": method,
        "uv_area": round(float(uv_area), 6),
        "world_area_m2": round(float(world_area), 6),
        "texel_density_px_per_m": round(float(texel_density), 2),
        "tex_size": tex_size,
    }


# --------------------------------------------------------------------------- #
# Cycles PBR Baking (OPTIX -> CUDA probe, --cpu-fallback, no denoising)
# --------------------------------------------------------------------------- #

def configure_cycles_device(scene: bpy.types.Scene, cpu_fallback: bool) -> dict[str, Any]:
    scene.render.engine = "CYCLES"
    scene.cycles.use_denoising = False
    scene.cycles.samples = 16 if not cpu_fallback else 4

    if cpu_fallback:
        scene.cycles.device = "CPU"
        return {"device": "CPU", "backend": "CPU"}

    prefs = bpy.context.preferences.addons.get("cycles")
    if prefs is not None:
        cprefs = prefs.preferences
        for backend in ("OPTIX", "CUDA"):
            try:
                cprefs.compute_device_type = backend
                cprefs.get_devices()
                gpus = [d for d in cprefs.devices if d.type == backend]
                if gpus:
                    for d in cprefs.devices:
                        d.use = (d.type == backend)
                    scene.cycles.device = "GPU"
                    return {"device": "GPU", "backend": backend, "gpu_count": len(gpus)}
            except Exception:
                continue

    scene.cycles.device = "CPU"
    return {"device": "CPU", "backend": "CPU_AUTO_FALLBACK"}


def _ensure_high_poly_material(high_obj: bpy.types.Object) -> bpy.types.Material:
    if high_obj.data.materials and high_obj.data.materials[0] is not None:
        mat = high_obj.data.materials[0]
        if not mat.use_nodes:
            mat.use_nodes = True
        return mat
    mat = bpy.data.materials.new(name="HighPolyDefaultMat")
    mat.use_nodes = True
    high_obj.data.materials.append(mat)
    return mat


def _find_principled(nt: bpy.types.NodeTree) -> bpy.types.Node | None:
    for n in nt.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    return None


def _bake_channel_emit(
    scene: bpy.types.Scene,
    high_obj: bpy.types.Object,
    low_obj: bpy.types.Object,
    low_img: bpy.types.Image,
    channel_name: str,
    default_value: tuple[float, ...],
    cage_extrusion: float,
    max_ray_distance: float,
) -> None:
    mat_hi = _ensure_high_poly_material(high_obj)
    nt = mat_hi.node_tree
    bsdf = _find_principled(nt)
    out_node = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out_node is None:
        out_node = nt.nodes.new("ShaderNodeOutputMaterial")

    prev_surface_link = out_node.inputs["Surface"].links[0].from_socket if out_node.inputs["Surface"].links else None

    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.0
    if bsdf is not None and channel_name in bsdf.inputs:
        sock = bsdf.inputs[channel_name]
        if sock.is_linked:
            nt.links.new(sock.links[0].from_socket, emit.inputs["Color"])
        else:
            dv = sock.default_value
            if isinstance(dv, (float, int)):
                emit.inputs["Color"].default_value = (float(dv), float(dv), float(dv), 1.0)
            else:
                rgba = list(dv)
                while len(rgba) < 4:
                    rgba.append(1.0)
                emit.inputs["Color"].default_value = tuple(rgba[:4])
    else:
        emit.inputs["Color"].default_value = default_value

    nt.links.new(emit.outputs["Emission"], out_node.inputs["Surface"])

    # Prepare active target image node on low-poly material
    low_mat = low_obj.data.materials[0]
    low_nt = low_mat.node_tree
    target_node = low_nt.nodes.new("ShaderNodeTexImage")
    target_node.image = low_img
    for n in low_nt.nodes:
        n.select = False
    target_node.select = True
    low_nt.nodes.active = target_node

    bpy.ops.object.select_all(action="DESELECT")
    high_obj.select_set(True)
    low_obj.select_set(True)
    bpy.context.view_layer.objects.active = low_obj

    bpy.ops.object.bake(
        type="EMIT",
        use_selected_to_active=True,
        cage_extrusion=cage_extrusion,
        max_ray_distance=max_ray_distance,
        margin=4,
        use_clear=True,
    )

    # Restore high-poly output & cleanup temp nodes
    if prev_surface_link is not None:
        nt.links.new(prev_surface_link, out_node.inputs["Surface"])
    nt.nodes.remove(emit)
    low_nt.nodes.remove(target_node)


def bake_pbr_maps(
    high_obj: bpy.types.Object,
    low_obj: bpy.types.Object,
    out_dir: str,
    tex_size: int,
    cpu_fallback: bool,
) -> dict[str, Any]:
    scene = bpy.context.scene
    dev_info = configure_cycles_device(scene, cpu_fallback=cpu_fallback)

    _mn, _mx, bbox_diag = get_bbox_stats(low_obj)
    cage_extrusion = max(0.005, bbox_diag * 0.015)
    max_ray_distance = max(0.02, bbox_diag * 0.04)

    # Fresh target material on low-poly
    low_mat = bpy.data.materials.new(name="BakedPBRMat")
    low_mat.use_nodes = True
    low_obj.data.materials.clear()
    low_obj.data.materials.append(low_mat)
    low_nt = low_mat.node_tree
    low_bsdf = _find_principled(low_nt)

    def new_img(name: str, is_data: bool) -> bpy.types.Image:
        img = bpy.data.images.new(name=name, width=tex_size, height=tex_size, alpha=False, float_buffer=False)
        img.colorspace_settings.name = "Non-Color" if is_data else "sRGB"
        return img

    img_base = new_img("base_color", is_data=False)
    img_rough = new_img("roughness_tmp", is_data=True)
    img_metal = new_img("metallic_tmp", is_data=True)
    img_ao = new_img("ao_tmp", is_data=True)
    img_norm = new_img("normal", is_data=True)

    # 1. Isolated EMIT bakes (Base Color, Roughness, Metallic)
    _bake_channel_emit(scene, high_obj, low_obj, img_base, "Base Color", (0.7, 0.7, 0.7, 1.0), cage_extrusion, max_ray_distance)
    _bake_channel_emit(scene, high_obj, low_obj, img_rough, "Roughness", (0.5, 0.5, 0.5, 1.0), cage_extrusion, max_ray_distance)
    _bake_channel_emit(scene, high_obj, low_obj, img_metal, "Metallic", (0.0, 0.0, 0.0, 1.0), cage_extrusion, max_ray_distance)

    # 2. AO & Tangent-space Normal
    for bake_type, target_img in (("AO", img_ao), ("NORMAL", img_norm)):
        target_node = low_nt.nodes.new("ShaderNodeTexImage")
        target_node.image = target_img
        for n in low_nt.nodes:
            n.select = False
        target_node.select = True
        low_nt.nodes.active = target_node
        bpy.ops.object.select_all(action="DESELECT")
        high_obj.select_set(True)
        low_obj.select_set(True)
        bpy.context.view_layer.objects.active = low_obj

        if bake_type == "NORMAL":
            bpy.ops.object.bake(
                type="NORMAL",
                normal_space="TANGENT",
                use_selected_to_active=True,
                cage_extrusion=cage_extrusion,
                max_ray_distance=max_ray_distance,
                margin=4,
                use_clear=True,
            )
        else:
            bpy.ops.object.bake(
                type="AO",
                use_selected_to_active=True,
                cage_extrusion=cage_extrusion,
                max_ray_distance=max_ray_distance,
                margin=4,
                use_clear=True,
            )
        low_nt.nodes.remove(target_node)

    # 3. Pack ORM (R=AO, G=Roughness, B=Metallic, A=1.0)
    def read_pixels_r(img: bpy.types.Image) -> np.ndarray:
        arr = np.empty(tex_size * tex_size * 4, dtype=np.float32)
        img.pixels.foreach_get(arr)
        return arr.reshape((tex_size * tex_size, 4))[:, 0]

    ao_r = read_pixels_r(img_ao)
    rough_r = read_pixels_r(img_rough)
    metal_r = read_pixels_r(img_metal)

    orm_arr = np.ones((tex_size * tex_size, 4), dtype=np.float32)
    orm_arr[:, 0] = np.clip(ao_r, 0.0, 1.0)
    orm_arr[:, 1] = np.clip(rough_r, 0.0, 1.0)
    orm_arr[:, 2] = np.clip(metal_r, 0.0, 1.0)

    img_orm = new_img("orm", is_data=True)
    img_orm.pixels.foreach_set(orm_arr.reshape(-1))

    # Save PNGs to out_dir and pack into .blend / .glb
    os.makedirs(out_dir, exist_ok=True)
    base_path = os.path.join(out_dir, "base_color.png")
    norm_path = os.path.join(out_dir, "normal.png")
    orm_path = os.path.join(out_dir, "orm.png")
    for img, path in ((img_base, base_path), (img_norm, norm_path), (img_orm, orm_path)):
        img.filepath_raw = path
        img.file_format = "PNG"
        img.save()
        img.pack()

    # Wire final Principled BSDF material cleanly
    if low_bsdf is not None:
        n_base = low_nt.nodes.new("ShaderNodeTexImage")
        n_base.image = img_base
        low_nt.links.new(n_base.outputs["Color"], low_bsdf.inputs["Base Color"])

        n_orm = low_nt.nodes.new("ShaderNodeTexImage")
        n_orm.image = img_orm
        n_sep = low_nt.nodes.new("ShaderNodeSeparateColor")
        low_nt.links.new(n_orm.outputs["Color"], n_sep.inputs["Color"])
        low_nt.links.new(n_sep.outputs["Green"], low_bsdf.inputs["Roughness"])
        low_nt.links.new(n_sep.outputs["Blue"], low_bsdf.inputs["Metallic"])

        n_norm_tex = low_nt.nodes.new("ShaderNodeTexImage")
        n_norm_tex.image = img_norm
        n_norm_map = low_nt.nodes.new("ShaderNodeNormalMap")
        n_norm_map.space = "TANGENT"
        low_nt.links.new(n_norm_tex.outputs["Color"], n_norm_map.inputs["Color"])
        low_nt.links.new(n_norm_map.outputs["Normal"], low_bsdf.inputs["Normal"])

    # Drop temporary unlinked images
    for tmp in (img_rough, img_metal, img_ao):
        bpy.data.images.remove(tmp)

    return {
        "device": dev_info,
        "use_denoising": False,
        "normal_space": "TANGENT",
        "cage_extrusion_m": round(cage_extrusion, 6),
        "max_ray_distance_m": round(max_ray_distance, 6),
        "maps": {
            "base_color": base_path,
            "normal": norm_path,
            "orm": orm_path,
        },
        "orm_channel_means": {
            "ao_R": round(float(ao_r.mean()), 4),
            "roughness_G": round(float(rough_r.mean()), 4),
            "metallic_B": round(float(metal_r.mean()), 4),
        },
    }


# --------------------------------------------------------------------------- #
# Export (master GLB + optional web derivative)
# --------------------------------------------------------------------------- #

def export_master_and_optional_web(
    low_obj: bpy.types.Object,
    out_dir: str,
    web_derivative: bool,
    warnings: list[str],
) -> dict[str, Any]:
    os.makedirs(out_dir, exist_ok=True)
    master_glb = os.path.join(out_dir, "asset_master.glb")

    bpy.ops.object.select_all(action="DESELECT")
    low_obj.select_set(True)
    bpy.context.view_layer.objects.active = low_obj

    bpy.ops.export_scene.gltf(
        filepath=master_glb,
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_tangents=True,
        export_extras=True,
        export_draco_mesh_compression_enable=False,
    )

    web_glb = None
    if web_derivative:
        cli = shutil.which("gltf-transform")
        if cli:
            candidate = os.path.join(out_dir, "asset.web.glb")
            proc = subprocess.run([cli, "optimize", master_glb, candidate], capture_output=True, text=True, timeout=180)
            if proc.returncode == 0 and os.path.isfile(candidate):
                web_glb = candidate
            else:
                warnings.append(f"gltf_transform_failed: rc={proc.returncode} {proc.stderr[-300:]}")
        else:
            warnings.append("gltf_transform_cli_missing: skipped .web.glb derivative")

    return {"master_glb": master_glb, "web_glb": web_glb}


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Blender 4.5 headless retopo, UV, Cycles PBR bake & dual-track export")
    ap.add_argument("--input", required=True, help="High-poly input asset (.blend/.glb/.gltf/.obj/.fbx)")
    ap.add_argument("--out-dir", required=True, help="Output directory for asset_master.glb & baked PBR maps")
    ap.add_argument("--profile", choices=["hero", "prop", "modular"], default="prop")
    ap.add_argument("--target-tris", type=int, default=0, help="Target triangle count (0 = profile default)")
    ap.add_argument("--tex-size", type=int, default=1024, help="Baked texture resolution (default: 1024)")
    ap.add_argument("--cpu-fallback", action="store_true", help="Force Cycles CPU bake (skip GPU)")
    ap.add_argument("--web-derivative", action="store_true", help="Attempt .web.glb via @gltf-transform/cli")
    ap.add_argument("--report", default="", help="Optional JSON report path")
    return ap.parse_args(argv)


def main() -> int:
    try:
        args = parse_args()
        input_path = os.path.abspath(args.input)
        out_dir = os.path.abspath(args.out_dir)
        os.makedirs(out_dir, exist_ok=True)
        if not os.path.isfile(input_path):
            raise FileNotFoundError(f"Input asset not found: {input_path}")

        target_tris = args.target_tris if args.target_tris > 0 else DEFAULT_TARGET_TRIS[args.profile]
        max_cap = PROFILE_MAX_TRIS[args.profile]
        target_tris = min(target_tris, max_cap)

        warnings: list[str] = []
        import_asset(input_path)
        mesh_objs = [o for o in bpy.data.objects if o.type == "MESH"]
        if not mesh_objs:
            raise RuntimeError("No MESH objects found in input asset")

        high_obj = join_mesh_objects(mesh_objs, name="AssetHigh")
        ground_to_zero(high_obj)

        # Duplicate high-poly -> low-poly target
        low_obj = high_obj.copy()
        low_obj.data = high_obj.data.copy()
        low_obj.name = "AssetLow"
        bpy.context.collection.objects.link(low_obj)

        retopo_info = retopologize_low_poly(low_obj, args.profile, target_tris, warnings)
        shift_z = ground_to_zero(low_obj)
        uv_info = unwrap_and_pack_uv(low_obj, args.tex_size, warnings)
        bake_info = bake_pbr_maps(high_obj, low_obj, out_dir, args.tex_size, cpu_fallback=args.cpu_fallback)
        export_info = export_master_and_optional_web(low_obj, out_dir, args.web_derivative, warnings)

        report = {
            "ok": True,
            "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "blender_version": bpy.app.version_string,
            "input": input_path,
            "profile": args.profile,
            "retopo": retopo_info,
            "ground_shift_z_m": round(shift_z, 6),
            "uv": uv_info,
            "bake": bake_info,
            "export": export_info,
            "warnings": warnings,
        }

        report_path = os.path.abspath(args.report) if args.report else os.path.join(out_dir, "retopo_bake_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

        print("RETOPO_BAKE_OK " + json.dumps({"master_glb": export_info["master_glb"], "report": report_path, "tris_before": retopo_info["tris_before"], "tris_after": retopo_info["tris_after"]}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"RETOPO_BAKE_ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
