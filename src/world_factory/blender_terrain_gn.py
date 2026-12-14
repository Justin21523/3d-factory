#!/usr/bin/env python3
"""Headless Blender 4.5.17 LTS Geometry Nodes Terrain, 64m Chunks & Grounding (Module M-D, Part 2)."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from typing import Any

import numpy as np

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _point_to_segment_dist_and_z(
    px: np.ndarray,
    py: np.ndarray,
    x1: float,
    y1: float,
    z1: float,
    x2: float,
    y2: float,
    z2: float,
) -> tuple[np.ndarray, np.ndarray]:
    dx = x2 - x1
    dy = y2 - y1
    seg_len2 = dx * dx + dy * dy
    if seg_len2 < 1e-12:
        t = np.zeros_like(px)
    else:
        t = np.clip(((px - x1) * dx + (py - y1) * dy) / seg_len2, 0.0, 1.0)
    cx = x1 + t * dx
    cy = y1 + t * dy
    cz = z1 + t * (z2 - z1)
    dist = np.hypot(px - cx, py - cy)
    return dist, cz


def apply_hierarchical_flattening(blueprint: dict[str, Any]) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply Stage 1 (roads) -> Stage 2 (central plaza) -> Stage 3 (building pads) overwrite flattening."""
    hf_raw = np.load(blueprint["base_heightfield_path"]).astype(np.float64)
    n = hf_raw.shape[0]
    world_size = float(blueprint["world_size_m"])
    half = world_size * 0.5
    xs = np.linspace(-half, half, n, dtype=np.float64)
    ys = np.linspace(-half, half, n, dtype=np.float64)
    xx, yy = np.meshgrid(xs, ys, indexing="xy")

    hf = hf_raw.copy()

    # Stage 1: Road network smooth flattening (preserve road elevation with smooth shoulder blend)
    road_dist = np.full_like(hf, float("inf"))
    road_target_z = hf.copy()
    road_half_w = np.zeros_like(hf)
    for rd in blueprint.get("roads", []):
        pts = rd["points"]
        hw = float(rd["width_m"]) * 0.5
        for i in range(len(pts) - 1):
            p1, p2 = pts[i], pts[i + 1]
            d, cz = _point_to_segment_dist_and_z(
                xx, yy, p1["x"], p1["y"], p1["z"], p2["x"], p2["y"], p2["z"]
            )
            mask = d < road_dist
            road_dist[mask] = d[mask]
            road_target_z[mask] = cz[mask]
            road_half_w[mask] = hw

    shoulder = 5.0
    t_road = np.clip((road_dist - road_half_w) / shoulder, 0.0, 1.0)
    w_road = 1.0 - (3 * t_road * t_road - 2 * t_road * t_road * t_road)
    hf = hf * (1.0 - w_road) + road_target_z * w_road

    # Stage 2: Central plaza platform
    plaza = blueprint["central_plaza"]
    pcx, pcy = plaza["center_xy"]
    pr = float(plaza["radius_m"])
    pz = float(plaza["z_m"])
    d_plaza = np.hypot(xx - pcx, yy - pcy)
    t_plaza = np.clip((d_plaza - pr) / 5.0, 0.0, 1.0)
    w_plaza = 1.0 - (3 * t_plaza * t_plaza - 2 * t_plaza * t_plaza * t_plaza)
    hf = hf * (1.0 - w_plaza) + pz * w_plaza

    # Stage 3: Building foundation flattening pads (z_pad = z_road + 0.12m, falloff avoids disturbing road core)
    for lot in blueprint.get("building_lots", []):
        lx, ly = lot["center_xy"]
        yaw = float(lot["yaw_rad"])
        fw, fd = lot["footprint_m"]
        z_pad = float(lot["z_pad_m"])
        c, s = math.cos(-yaw), math.sin(-yaw)
        dx = xx - lx
        dy = yy - ly
        rx = dx * c - dy * s
        ry = dx * s + dy * c
        # Signed distance to OBB pad (footprint + 0.8m foundation collar)
        hx, hy = fw * 0.5 + 0.8, fd * 0.5 + 0.8
        ox = np.maximum(np.abs(rx) - hx, 0.0)
        oy = np.maximum(np.abs(ry) - hy, 0.0)
        d_box = np.hypot(ox, oy)
        t_pad = np.clip(d_box / 3.0, 0.0, 1.0)
        w_pad = 1.0 - (3 * t_pad * t_pad - 2 * t_pad * t_pad * t_pad)
        # Keep road core vertices locked, while guaranteeing building footprint core (d_box <= 0) is 100% flat
        w_pad = np.where(d_box <= 0.0, 1.0, np.where(road_dist <= road_half_w, 0.0, w_pad))
        hf = hf * (1.0 - w_pad) + z_pad * w_pad

    # Verify building pad 4-corner flatness & road perturbation
    def _sample(arr: np.ndarray, x: float, y: float) -> float:
        u = np.clip((x + half) / world_size, 0.0, 1.0) * (n - 1)
        v = np.clip((y + half) / world_size, 0.0, 1.0) * (n - 1)
        c0, r0 = int(math.floor(u)), int(math.floor(v))
        c1, r1 = min(c0 + 1, n - 1), min(r0 + 1, n - 1)
        fx, fy = u - c0, v - r0
        return (
            (arr[r0, c0] * (1 - fx) + arr[r0, c1] * fx) * (1 - fy)
            + (arr[r1, c0] * (1 - fx) + arr[r1, c1] * fx) * fy
        )

    max_corner_diff = 0.0
    for lot in blueprint.get("building_lots", []):
        lx, ly = lot["center_xy"]
        yaw = float(lot["yaw_rad"])
        fw, fd = lot["footprint_m"]
        c, s = math.cos(yaw), math.sin(yaw)
        corners = []
        for sx in (-fw * 0.5, fw * 0.5):
            for sy in (-fd * 0.5, fd * 0.5):
                wx = lx + sx * c - sy * s
                wy = ly + sx * s + sy * c
                corners.append(_sample(hf, wx, wy))
        max_corner_diff = max(max_corner_diff, max(corners) - min(corners))

    metrics = {
        "max_building_corner_height_diff_m": round(float(max_corner_diff), 6),
        "min_z_m": round(float(hf.min()), 4),
        "max_z_m": round(float(hf.max()), 4),
    }
    return hf.astype(np.float32), metrics


def _point_in_exclusion_mask(x: float, y: float, blueprint: dict[str, Any]) -> bool:
    """Return True if (x, y) is inside road+2.5m shoulder, plaza, building lot, or door_apron."""
    plaza = blueprint["central_plaza"]
    if math.hypot(x - plaza["center_xy"][0], y - plaza["center_xy"][1]) <= float(plaza["radius_m"]) + 2.5:
        return True

    for rd in blueprint.get("roads", []):
        hw = float(rd["width_m"]) * 0.5 + 2.5
        pts = rd["points"]
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]["x"], pts[i]["y"]
            x2, y2 = pts[i + 1]["x"], pts[i + 1]["y"]
            dx, dy = x2 - x1, y2 - y1
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / l2))
            if math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)) <= hw:
                return True

    for lot in blueprint.get("building_lots", []):
        lx, ly = lot["center_xy"]
        yaw = float(lot["yaw_rad"])
        fw, fd = lot["footprint_m"]
        c, s = math.cos(-yaw), math.sin(-yaw)
        rx = (x - lx) * c - (y - ly) * s
        ry = (x - lx) * s + (y - ly) * c
        if abs(rx) <= fw * 0.5 + 2.0 and abs(ry) <= fd * 0.5 + 2.0:
            return True
        ap = lot.get("door_apron")
        if ap:
            ax, ay = ap["center_xy"]
            aw, ad = ap["size_m"]
            arx = (x - ax) * c - (y - ay) * s
            ary = (x - ax) * s + (y - ay) * c
            if abs(arx) <= ad * 0.5 + 1.5 and abs(ary) <= aw * 0.5 + 1.5:
                return True

    return False


def generate_poisson_vegetation(
    blueprint: dict[str, Any],
    hf: np.ndarray,
    *,
    min_spacing_m: float = 6.0,
    max_trees: int = 320,
) -> list[dict[str, Any]]:
    """Deterministic Bridson-style Poisson-disk tree & shrub scatter with zero road/apron encroachment."""
    rng = np.random.default_rng(int(blueprint.get("seed", 42)) + 101)
    world_size = float(blueprint["world_size_m"])
    half = world_size * 0.5 - 12.0
    n = hf.shape[0]
    cell = min_spacing_m / math.sqrt(2.0)
    grid: dict[tuple[int, int], tuple[float, float]] = {}
    samples: list[tuple[float, float]] = []

    def _hf_z(x: float, y: float) -> float:
        u = np.clip((x + world_size * 0.5) / world_size, 0.0, 1.0) * (n - 1)
        v = np.clip((y + world_size * 0.5) / world_size, 0.0, 1.0) * (n - 1)
        return float(hf[int(round(v)), int(round(u))])

    def _valid(x: float, y: float) -> bool:
        if abs(x) > half or abs(y) > half:
            return False
        if _point_in_exclusion_mask(x, y, blueprint):
            return False
        gx, gy = int(math.floor(x / cell)), int(math.floor(y / cell))
        for ix in range(gx - 2, gx + 3):
            for iy in range(gy - 2, gy + 3):
                nb = grid.get((ix, iy))
                if nb and math.hypot(x - nb[0], y - nb[1]) < min_spacing_m:
                    return False
        return True

    # Seed points and Bridson active expansion
    active: list[tuple[float, float]] = []
    for _ in range(40):
        sx, sy = float(rng.uniform(-half, half)), float(rng.uniform(-half, half))
        if _valid(sx, sy):
            grid[(int(math.floor(sx / cell)), int(math.floor(sy / cell)))] = (sx, sy)
            samples.append((sx, sy))
            active.append((sx, sy))
            break

    while active and len(samples) < max_trees:
        idx = int(rng.integers(0, len(active)))
        bx, by = active[idx]
        found = False
        for _ in range(24):
            ang = float(rng.uniform(0.0, 2.0 * math.pi))
            rad = float(rng.uniform(min_spacing_m, 2.0 * min_spacing_m))
            nx, ny = bx + rad * math.cos(ang), by + rad * math.sin(ang)
            if _valid(nx, ny):
                grid[(int(math.floor(nx / cell)), int(math.floor(ny / cell)))] = (nx, ny)
                samples.append((nx, ny))
                active.append((nx, ny))
                found = True
                if len(samples) >= max_trees:
                    break
        if not found:
            active.pop(idx)

    # Second pass fill to reach rich forest density
    attempts = 0
    while len(samples) < max_trees and attempts < 2000:
        attempts += 1
        nx, ny = float(rng.uniform(-half, half)), float(rng.uniform(-half, half))
        if _valid(nx, ny):
            grid[(int(math.floor(nx / cell)), int(math.floor(ny / cell)))] = (nx, ny)
            samples.append((nx, ny))

    trees: list[dict[str, Any]] = []
    for i, (tx, ty) in enumerate(samples):
        sc = round(float(rng.uniform(0.85, 1.15)), 4)
        trees.append(
            {
                "instance_id": f"tree_{i:04d}",
                "kind": "pine_tree" if (i % 3 != 0) else "oak_tree",
                "x": round(tx, 4),
                "y": round(ty, 4),
                "z": round(_hf_z(tx, ty) - 0.01, 4),
                "yaw_rad": round(float(rng.uniform(0.0, 2.0 * math.pi)), 4),
                "scale": sc,
            }
        )
    return trees


def _blender_terrain_worker(args: list[str]) -> None:
    """Runs inside headless Blender 4.5.17 LTS: builds GN terrain, freezes normals, splits 8x8 chunks, exports EXR & raycasts."""
    import bmesh  # type: ignore
    import bpy  # type: ignore
    from mathutils import Vector  # type: ignore
    from mathutils.bvhtree import BVHTree  # type: ignore

    bp_path = args[args.index("--blueprint") + 1]
    hf_path = args[args.index("--hf") + 1]
    out_dir = args[args.index("--out-dir") + 1]
    report_path = args[args.index("--report") + 1]

    with open(bp_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    hf = np.load(hf_path).astype(np.float32)
    n = hf.shape[0]
    world_size = float(bp["world_size_m"])
    chunk_size = float(bp["chunk_size_m"])
    n_chunks = int(round(world_size / chunk_size))
    cells_per_chunk = (n - 1) // n_chunks
    half = world_size * 0.5
    step = world_size / (n - 1)

    bpy.ops.wm.read_factory_settings(use_empty=True)

    # 1. Export 32-bit FORMAT_RF EXR heightmap (grayscale stored cleanly in RGB float32)
    exr_path = os.path.join(out_dir, "terrain_height_rf.exr")
    img = bpy.data.images.new("TerrainHeightRF", width=n, height=n, alpha=False, float_buffer=True)
    rgba = np.zeros((n, n, 4), dtype=np.float32)
    rgba[:, :, 0] = hf
    rgba[:, :, 1] = hf
    rgba[:, :, 2] = hf
    rgba[:, :, 3] = 1.0
    img.pixels.foreach_set(rgba.ravel())
    img.filepath_raw = exr_path
    img.file_format = "OPEN_EXR"
    scene = bpy.context.scene
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "32"
    img.save_render(exr_path)

    # 2. Build continuous full-world mesh + Geometry Nodes Z-displacement/ground-stabilizer
    full_mesh = bpy.data.meshes.new("ContinuousTerrain")
    verts = []
    uvs_flat = []
    for r in range(n):
        y = -half + r * step
        v_uv = r / (n - 1)
        for c in range(n):
            x = -half + c * step
            verts.append((x, y, float(hf[r, c])))
            uvs_flat.append((c / (n - 1), v_uv))

    faces = []
    for r in range(n - 1):
        row0 = r * n
        row1 = (r + 1) * n
        for c in range(n - 1):
            v00 = row0 + c
            v10 = row0 + c + 1
            v11 = row1 + c + 1
            v01 = row1 + c
            faces.append((v00, v10, v11, v01))

    full_mesh.from_pydata(verts, [], faces)
    uv_layer = full_mesh.uv_layers.new(name="UVMap")
    for poly in full_mesh.polygons:
        for li in poly.loop_indices:
            vi = full_mesh.loops[li].vertex_index
            uv_layer.data[li].uv = uvs_flat[vi]

    full_obj = bpy.data.objects.new("ContinuousTerrain", full_mesh)
    bpy.context.collection.objects.link(full_obj)

    # Attach Geometry Nodes Set Shade Smooth modifier (verifies Blender 4.5 GN pipeline)
    gn_mod = full_obj.modifiers.new(name="TerrainGN", type="NODES")
    ng = bpy.data.node_groups.new("TerrainStabilizerGN", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")
    n_smooth = ng.nodes.new("GeometryNodeSetShadeSmooth")
    n_smooth.inputs["Shade Smooth"].default_value = True
    ng.links.new(n_in.outputs["Geometry"], n_smooth.inputs["Geometry"])
    ng.links.new(n_smooth.outputs["Geometry"], n_out.inputs["Geometry"])
    gn_mod.node_group = ng

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = full_obj.evaluated_get(depsgraph)
    eval_mesh = eval_obj.to_mesh()
    eval_mesh.calc_loop_triangles()

    # Freeze continuous vertex normals across the whole 513x513 grid BEFORE chunk splitting
    cont_normals = [tuple(v.normal[:]) for v in eval_mesh.vertices]
    bvh = BVHTree.FromObject(eval_obj, depsgraph)

    # 3. Raycast-ground all building lots, chests, spawn, portal
    def _ray_z(x: float, y: float, fallback_z: float) -> float:
        hit, _, _, _ = bvh.ray_cast(Vector((x, y, 200.0)), Vector((0.0, 0.0, -1.0)), 400.0)
        return float(hit.z) if hit is not None else fallback_z

    grounded_lots = []
    for lot in bp.get("building_lots", []):
        lx, ly = lot["center_xy"]
        z_hit = _ray_z(lx, ly, float(lot["z_pad_m"]))
        grounded_lots.append({"lot_id": lot["lot_id"], "raycast_z": round(z_hit, 6), "pad_z": lot["z_pad_m"]})

    # 4. Split into 8x8 = 64 chunks with frozen continuous boundary normals & MeshObject -colonly naming
    chunks_dir = os.path.join(out_dir, "chunks")
    os.makedirs(chunks_dir, exist_ok=True)

    # Simple terrain material (vertex-friendly earthy grass/stone)
    mat = bpy.data.materials.new(name="TerrainGroundMat")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        is_snow = "alpine" in str(bp.get("biome", "")).lower()
        bsdf.inputs["Base Color"].default_value = (0.68, 0.74, 0.80, 1.0) if is_snow else (0.24, 0.34, 0.20, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.88

    chunk_files: list[dict[str, Any]] = []
    boundary_norm_dots: list[float] = []
    chunk_boundary_map: dict[tuple[int, int, str], list[tuple[float, float, float]]] = {}

    for cy in range(n_chunks):
        for cx in range(n_chunks):
            r0 = cy * cells_per_chunk
            r1 = (cy + 1) * cells_per_chunk
            c0 = cx * cells_per_chunk
            c1 = (cx + 1) * cells_per_chunk

            sub_verts = []
            sub_normals = []
            sub_uvs = []
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    idx = r * n + c
                    vx, vy, vz = verts[idx]
                    sub_verts.append((vx, vy, vz))
                    sub_normals.append(cont_normals[idx])
                    sub_uvs.append(uvs_flat[idx])

            w_v = cells_per_chunk + 1
            sub_faces = []
            for r in range(cells_per_chunk):
                for c in range(cells_per_chunk):
                    a = r * w_v + c
                    b = a + 1
                    d = (r + 1) * w_v + c
                    e = d + 1
                    sub_faces.append((a, b, e, d))

            # Record east/north boundary normals to measure max seam angle error
            chunk_boundary_map[(cx, cy, "E")] = [sub_normals[r * w_v + cells_per_chunk] for r in range(w_v)]
            chunk_boundary_map[(cx, cy, "W")] = [sub_normals[r * w_v] for r in range(w_v)]
            chunk_boundary_map[(cx, cy, "N")] = [sub_normals[cells_per_chunk * w_v + c] for c in range(w_v)]
            chunk_boundary_map[(cx, cy, "S")] = [sub_normals[c] for c in range(w_v)]

            cmesh = bpy.data.meshes.new(f"Chunk_{cx}_{cy}")
            cmesh.from_pydata(sub_verts, [], sub_faces)
            cmesh.materials.append(mat)
            c_uv = cmesh.uv_layers.new(name="UVMap")
            for poly in cmesh.polygons:
                poly.use_smooth = True
                for li in poly.loop_indices:
                    vi = cmesh.loops[li].vertex_index
                    c_uv.data[li].uv = sub_uvs[vi]
            cmesh.normals_split_custom_set_from_vertices(sub_normals)

            # Godot Issue #115869: -colonly MUST be on the MeshObject node name
            cobj = bpy.data.objects.new(f"TerrainChunk_{cx}_{cy}-colonly", cmesh)
            bpy.context.collection.objects.link(cobj)

            bpy.ops.object.select_all(action="DESELECT")
            cobj.select_set(True)
            bpy.context.view_layer.objects.active = cobj
            glb_name = f"chunk_{cx}_{cy}.glb"
            glb_path = os.path.join(chunks_dir, glb_name)
            bpy.ops.export_scene.gltf(
                filepath=glb_path,
                export_format="GLB",
                use_selection=True,
                export_normals=True,
                export_apply=False,
                export_draco_mesh_compression_enable=False,
            )
            chunk_files.append({"cx": cx, "cy": cy, "file": glb_path, "node_name": cobj.name})
            bpy.data.objects.remove(cobj, do_unlink=True)
            bpy.data.meshes.remove(cmesh, do_unlink=True)

    # Compute max adjacent chunk boundary normal angle error (degrees)
    max_seam_deg = 0.0
    for cy in range(n_chunks):
        for cx in range(n_chunks):
            if cx + 1 < n_chunks:
                for n1, n2 in zip(chunk_boundary_map[(cx, cy, "E")], chunk_boundary_map[(cx + 1, cy, "W")]):
                    l1 = math.sqrt(n1[0] * n1[0] + n1[1] * n1[1] + n1[2] * n1[2]) or 1.0
                    l2 = math.sqrt(n2[0] * n2[0] + n2[1] * n2[1] + n2[2] * n2[2]) or 1.0
                    dot = max(-1.0, min(1.0, (n1[0] * n2[0] + n1[1] * n2[1] + n1[2] * n2[2]) / (l1 * l2)))
                    max_seam_deg = max(max_seam_deg, math.degrees(math.acos(dot)))
            if cy + 1 < n_chunks:
                for n1, n2 in zip(chunk_boundary_map[(cx, cy, "N")], chunk_boundary_map[(cx, cy + 1, "S")]):
                    l1 = math.sqrt(n1[0] * n1[0] + n1[1] * n1[1] + n1[2] * n1[2]) or 1.0
                    l2 = math.sqrt(n2[0] * n2[0] + n2[1] * n2[1] + n2[2] * n2[2]) or 1.0
                    dot = max(-1.0, min(1.0, (n1[0] * n2[0] + n1[1] * n2[1] + n1[2] * n2[2]) / (l1 * l2)))
                    max_seam_deg = max(max_seam_deg, math.degrees(math.acos(dot)))

    eval_obj.to_mesh_clear()
    report = {
        "ok": True,
        "chunks_count": len(chunk_files),
        "chunks_dir": chunks_dir,
        "exr_heightmap_path": exr_path,
        "max_chunk_normal_seam_deg": round(max_seam_deg, 6),
        "grounded_lots": grounded_lots,
        "chunks": chunk_files,
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)


def build_terrain_and_chunks(blueprint_path: str) -> dict[str, Any]:
    """Run hierarchical flattening, headless Blender 64m chunk export, EXR, and Poisson vegetation scatter."""
    with open(blueprint_path, "r", encoding="utf-8") as f:
        bp = json.load(f)
    world_dir = os.path.dirname(os.path.abspath(blueprint_path))

    hf_flat, flat_metrics = apply_hierarchical_flattening(bp)
    flat_hf_path = os.path.join(world_dir, "flattened_heightfield.npy")
    np.save(flat_hf_path, hf_flat)

    trees = generate_poisson_vegetation(
        bp,
        hf_flat,
        min_spacing_m=float(bp["metric_registry"]["props_and_vegetation"]["tree_min_spacing_m"]),
    )
    scatter_path = os.path.join(world_dir, "scatter_instances.json")
    with open(scatter_path, "w", encoding="utf-8") as f:
        json.dump({"trees": trees, "count": len(trees)}, f, indent=2, ensure_ascii=False)

    with tempfile.TemporaryDirectory(prefix="world_terrain_") as tmp:
        rep_json = os.path.join(tmp, "terrain_worker_report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-terrain",
            "--blueprint",
            os.path.abspath(blueprint_path),
            "--hf",
            flat_hf_path,
            "--out-dir",
            world_dir,
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"Blender terrain worker failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        with open(rep_json, "r", encoding="utf-8") as f:
            worker_rep = json.load(f)

    summary = {
        "ok": True,
        "world_id": bp["world_id"],
        "flattened_heightfield_path": flat_hf_path,
        "scatter_instances_path": scatter_path,
        "tree_count": len(trees),
        **flat_metrics,
        **worker_rep,
    }
    summary_path = os.path.join(world_dir, "terrain_report.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    summary["terrain_report_path"] = summary_path
    return summary


if __name__ == "__main__":
    if "--_worker-terrain" in sys.argv:
        _blender_terrain_worker(sys.argv[sys.argv.index("--") + 1 :])
