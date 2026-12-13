#!/usr/bin/env python3
"""Blender 4.5 LTS headless 6-view diagnostic contact sheet for Tier-2 VLM QC audit.

Layout (2 rows x 3 cols, 1536x1024 JPEG, mid-grey #808080 studio background):
    row 0: FRONT ortho      BACK ortho       LEFT ortho
    row 1: RIGHT ortho      3/4 perspective  wireframe + rig diagnostic

Zero-X11 offscreen rendering. The wrapper (qc_sheet_cli.py) launches Blender with
DISPLAY/WAYLAND_DISPLAY unset and MESA_VK_DEVICE_SELECT=<iGPU render node> so the
AMD iGPU (renderD129 on this workstation) is used. All CUDA/OPTIX/HIP/ONEAPI compute
devices are explicitly disabled inside this script, so the RTX 5080 (gpu-lease owned)
and the AMD R9700 inference card are never touched.

Invoked by Blender:
  blender --background --factory-startup --python src/asset_factory/blender_qc_sheet.py -- \
    --input model.glb --out qc_sheet.jpg [--report qc_sheet_report.json] \
    [--cell 512] [--quality 90] [--no-diagnostic-pose] [--igpu-node renderD129]

Exit codes: 0 sheet written, 1 runtime error.
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import time
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

VIEW_DEFS: list[dict[str, Any]] = [
    {"key": "front", "label": "FRONT ORTHO", "kind": "ortho", "azimuth": 0.0},
    {"key": "back", "label": "BACK ORTHO", "kind": "ortho", "azimuth": 180.0},
    {"key": "left", "label": "LEFT ORTHO", "kind": "ortho", "azimuth": -90.0},
    {"key": "right", "label": "RIGHT ORTHO", "kind": "ortho", "azimuth": 90.0},
    {"key": "persp34", "label": "3/4 PERSPECTIVE", "kind": "persp", "azimuth": 45.0, "elevation": 35.0},
    {"key": "wire_rig", "label": "WIREFRAME + RIG DIAGNOSTIC", "kind": "persp", "azimuth": 45.0, "elevation": 35.0, "wireframe": True},
]

BACKGROUND_SRGB = 0.5019607843  # #808080
GRID_STEP_M = 0.25
MAJOR_GRID_STEP_M = 1.0
ENGINE_CANDIDATES = ("BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH", "CYCLES")
GPU_BACKENDS = ("OPTIX", "CUDA", "HIP", "ONEAPI")


def parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    ap = argparse.ArgumentParser(description="Blender headless 6-view QC diagnostic sheet (Tier-2)")
    ap.add_argument("--input", required=True, help="Path to 3D asset (.glb, .gltf, .obj, .fbx)")
    ap.add_argument("--out", required=True, help="Output contact sheet path (.jpg)")
    ap.add_argument("--report", help="Optional JSON report path")
    ap.add_argument("--cell", type=int, default=512, help="Cell edge in pixels (default 512 -> 1536x1024 sheet)")
    ap.add_argument("--quality", type=int, default=90, help="JPEG quality 1..100 (default 90)")
    ap.add_argument("--cols", type=int, default=3)
    ap.add_argument("--rows", type=int, default=2)
    ap.add_argument("--engine", default="auto", help="auto | BLENDER_EEVEE_NEXT | BLENDER_WORKBENCH | CYCLES")
    ap.add_argument("--no-diagnostic-pose", action="store_true", help="Do not apply the rig stress pose")
    ap.add_argument("--igpu-node", default=os.environ.get("MESA_VK_DEVICE_SELECT", "renderD129"))
    ap.add_argument("--margin", type=float, default=1.15, help="Framing margin factor (default 1.15)")
    return ap.parse_args(argv)


# --------------------------------------------------------------------------- #
# GPU safety: never touch the RTX 5080 (gpu-lease) or the R9700 inference card
# --------------------------------------------------------------------------- #

def read_sysfs(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:  # noqa: BLE001
        return None


def nvidia_snapshot() -> dict[str, Any]:
    """Best-effort evidence that the RTX 5080 stays idle (no gpu-lease needed)."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            return {"available": False, "reason": f"nvidia-smi rc={proc.returncode}"}
        line = proc.stdout.strip().splitlines()[0]
        util, mem = [p.strip() for p in line.split(",")]
        return {"available": True, "utilization_percent": int(util), "memory_used_mib": int(mem)}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}


def amd_gpu_busy(drm_node: str) -> int | None:
    """Read amdgpu busy %% for a DRM node name (renderD129 or card2)."""
    raw = read_sysfs(f"/sys/class/drm/{drm_node}/device/gpu_busy_percent")
    if raw is None and drm_node.startswith("renderD"):
        raw = read_sysfs(f"/sys/class/drm/{drm_node}/device/gpu_busy_percent")
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def disable_gpu_compute_devices() -> dict[str, Any]:
    """Force Cycles to CPU-only and switch every NVIDIA/AMD-dGPU backend off."""
    info: dict[str, Any] = {"disabled_backends": [], "devices": [], "cycles_device_type": None}
    addon = bpy.context.preferences.addons.get("cycles")
    if addon is None:
        info["note"] = "cycles addon preferences unavailable (CPU-only by default)"
        return info
    prefs = addon.preferences
    available = [item.identifier for item in prefs.bl_rna.properties["compute_device_type"].enum_items]
    for backend in GPU_BACKENDS:
        if backend in available:
            try:
                prefs.compute_device_type = backend
                prefs.get_devices_for_type(backend)
                for dev in prefs.devices:
                    if dev.type != "CPU":
                        dev.use = False
                        info["devices"].append({"name": dev.name, "type": dev.type, "use": False})
                info["disabled_backends"].append(backend)
            except Exception as exc:  # noqa: BLE001
                info.setdefault("backend_errors", {})[backend] = str(exc)
    try:
        prefs.compute_device_type = "NONE"
        info["cycles_device_type"] = prefs.compute_device_type
    except Exception as exc:  # noqa: BLE001
        info["cycles_device_type_error"] = str(exc)
    for dev in prefs.devices:
        dev.use = dev.type == "CPU"
    return info


# --------------------------------------------------------------------------- #
# Scene import + bounds
# --------------------------------------------------------------------------- #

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


def world_bounds(objects: list[Any] | None = None) -> tuple[Vector, Vector]:
    lo = Vector((math.inf, math.inf, math.inf))
    hi = Vector((-math.inf, -math.inf, -math.inf))
    found = False
    objs = objects if objects is not None else [o for o in bpy.data.objects if o.type == "MESH"]
    for obj in objs:
        if obj.type != "MESH":
            continue
        for corner in obj.bound_box:
            wco = obj.matrix_world @ Vector(corner)
            if not all(math.isfinite(c) for c in wco):
                continue
            found = True
            lo.x, lo.y, lo.z = min(lo.x, wco.x), min(lo.y, wco.y), min(lo.z, wco.z)
            hi.x, hi.y, hi.z = max(hi.x, wco.x), max(hi.y, wco.y), max(hi.z, wco.z)
    if not found:
        raise RuntimeError("no finite mesh bounds found in the imported asset")
    return lo, hi


# --------------------------------------------------------------------------- #
# Studio setup
# --------------------------------------------------------------------------- #

def srgb_to_linear(c: float) -> float:
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def setup_studio(min_z: float, lo: Vector, hi: Vector) -> dict[str, Any]:
    scene = bpy.context.scene
    # Deterministic colour pipeline: no AgX/Filmic reinterpretation of the sheet.
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0

    world = bpy.data.worlds.new("QCStudioWorld")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    gray = srgb_to_linear(BACKGROUND_SRGB)
    bg.inputs[0].default_value = (gray, gray, gray, 1.0)
    bg.inputs[1].default_value = 1.0
    scene.world = world

    diag = (hi - lo).length
    center = (lo + hi) * 0.5
    lights: list[dict[str, Any]] = []
    for name, direction, energy in (
        ("QC_Key", (0.55, -0.75, 0.95), 3.2),
        ("QC_Fill", (-0.85, 0.35, 0.55), 1.5),
        ("QC_Rim", (0.1, 0.9, 0.45), 1.4),
    ):
        data = bpy.data.lights.new(name, "SUN")
        data.energy = energy
        data.angle = math.radians(8.0)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        d = Vector(direction).normalized()
        obj.rotation_euler = (-d).to_track_quat("Z", "Y").to_euler()
        obj.location = center + d * max(diag * 3.0, 5.0)
        lights.append({"name": name, "energy": energy})

    # Ground plane at the asset's lowest point (Blender Z-up == glTF min_y after export).
    ground_mat = bpy.data.materials.new("QCGroundMat")
    ground_mat.use_nodes = True
    gbsdf = ground_mat.node_tree.nodes.get("Principled BSDF")
    if gbsdf:
        gbsdf.inputs["Base Color"].default_value = (0.15, 0.15, 0.15, 1.0)
        gbsdf.inputs["Roughness"].default_value = 0.9
    size = max(diag * 3.5, 1.5)
    bpy.ops.mesh.primitive_plane_add(size=size, location=(center.x, center.y, min_z))
    ground = bpy.context.active_object
    ground.name = "QCGroundPlane"
    ground.data.materials.append(ground_mat)

    # Metric ruler: minor ticks every 0.25 m, major every 1.0 m, along the two near edges.
    tick_mat = bpy.data.materials.new("QCTickMat")
    tick_mat.use_nodes = True
    nt = tick_mat.node_tree
    for node in list(nt.nodes):
        if node.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(node)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs[0].default_value = (0.9, 0.9, 0.9, 1.0)
    em.inputs[1].default_value = 1.0
    nt.links.new(em.outputs[0], nt.nodes["Material Output"].inputs[0])

    bm = bmesh.new()
    n_ticks = 0
    # Continuous ground line strips along the two near edges (visible in ortho side views).
    strip_h = max(diag * 0.012, 0.004)
    strip_t = max(diag * 0.004, 0.0015)
    span_x = hi.x - lo.x
    span_y = hi.y - lo.y
    for (cx, cy, sx, sy) in (
        (lo.x + span_x * 0.5, lo.y - strip_t, span_x + 4 * strip_t, strip_t),
        (lo.x - strip_t, lo.y + span_y * 0.5, strip_t, span_y + 4 * strip_t),
    ):
        res = bmesh.ops.create_cube(bm, size=1.0)
        for v in res["verts"]:
            v.co.x *= sx
            v.co.y *= sy
            v.co.z *= strip_h
            v.co += Vector((cx, cy, min_z + strip_h * 0.5))

    extent = max(hi.x - lo.x, hi.y - lo.y)
    steps = int(math.ceil(extent / GRID_STEP_M)) + 1
    for i in range(steps):
        t = i * GRID_STEP_M
        major = abs(t % MAJOR_GRID_STEP_M) < 1e-9
        half = (MAJOR_GRID_STEP_M if major else GRID_STEP_M) * 0.06
        thick = max(diag * 0.004, 0.002)
        height = max((0.05 if major else 0.02) * max(diag, 1.0), 0.004)
        # Ruler along X at the front (y = lo.y) edge
        res = bmesh.ops.create_cube(bm, size=1.0)
        verts = res["verts"]
        for v in verts:
            v.co.x *= half * 2.0
            v.co.y *= thick * 2.0
            v.co.z *= height * 2.0
        for v in verts:
            v.co += Vector((lo.x + t, lo.y - thick, min_z + height))
        n_ticks += 1
        # Ruler along Y at the left (x = lo.x) edge
        res = bmesh.ops.create_cube(bm, size=1.0)
        verts = res["verts"]
        for v in verts:
            v.co.x *= thick * 2.0
            v.co.y *= half * 2.0
            v.co.z *= height * 2.0
        for v in verts:
            v.co += Vector((lo.x - thick, lo.y + t, min_z + height))
        n_ticks += 1
    mesh = bpy.data.meshes.new("QCMetricRuler")
    bm.to_mesh(mesh)
    bm.free()
    ruler = bpy.data.objects.new("QCMetricRuler", mesh)
    scene.collection.objects.link(ruler)
    ruler.data.materials.append(tick_mat)

    return {
        "background_srgb": BACKGROUND_SRGB,
        "background_linear": round(gray, 6),
        "view_transform": "Standard",
        "lights": lights,
        "ground_z_m": round(min_z, 6),
        "ruler_ticks": n_ticks,
        "grid_step_m": GRID_STEP_M,
        "major_step_m": MAJOR_GRID_STEP_M,
    }


# --------------------------------------------------------------------------- #
# Cameras + labels
# --------------------------------------------------------------------------- #

def add_camera(key: str, kind: str, lo: Vector, hi: Vector, azimuth_deg: float, elevation_deg: float,
               margin: float, lens: float = 50.0) -> dict[str, Any]:
    scene = bpy.context.scene
    center = (lo + hi) * 0.5
    dims = hi - lo
    diag = max(dims.length, 1e-6)
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)

    cam_data = bpy.data.cameras.new(f"QC_{key}")
    cam_obj = bpy.data.objects.new(f"QC_{key}", cam_data)
    scene.collection.objects.link(cam_obj)

    if kind == "ortho":
        direction = Vector((math.sin(az), -math.cos(az), 0.0)).normalized()
        width = dims.y if abs(math.sin(az)) > 0.5 else dims.x
        height = dims.z
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = max(width, height) * margin
        distance = diag * 3.0 + 10.0
        cam_obj.location = center + direction * distance
        to_target = (-direction).to_track_quat("-Z", "Y")
        cam_obj.rotation_euler = to_target.to_euler()
        cam_data.clip_start = 0.01
        cam_data.clip_end = distance * 4.0 + 100.0
        info = {
            "key": key, "kind": "ortho", "azimuth_deg": azimuth_deg,
            "ortho_scale_m": round(cam_data.ortho_scale, 4),
            "position": [round(v, 4) for v in cam_obj.location],
        }
    else:
        direction = Vector(
            (math.cos(el) * math.sin(az), -math.cos(el) * math.cos(az), math.sin(el))
        ).normalized()
        cam_data.type = "PERSP"
        cam_data.lens = lens
        cam_data.sensor_width = 36.0
        cam_data.sensor_fit = "AUTO"
        half_vfov = math.atan((cam_data.sensor_width * 0.5) / lens)
        radius = (0.5 * diag * margin) / math.tan(half_vfov)
        cam_obj.location = center + direction * radius
        cam_obj.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
        cam_data.clip_start = max(radius * 0.01, 0.01)
        cam_data.clip_end = radius * 6.0 + 100.0
        info = {
            "key": key, "kind": "persp", "azimuth_deg": azimuth_deg, "elevation_deg": elevation_deg,
            "lens_mm": lens, "distance_m": round(radius, 4),
            "position": [round(v, 4) for v in cam_obj.location],
        }
    info["camera"] = cam_obj.name
    return {"object": cam_obj, "info": info, "center": center, "diag": diag}


def add_label(text: str, cam_obj, kind: str, ortho_scale: float, distance: float, lens: float) -> Any:
    """White emissive text placed in camera space (top-left of the cell).

    The transform is composed from the camera's own location/rotation instead of
    parenting, so it never depends on when the depsgraph happens to evaluate.
    """
    depth = -distance * 0.5
    if kind == "ortho":
        frame_h = ortho_scale
    else:
        half_vfov = math.atan(18.0 / lens)
        frame_h = 2.0 * abs(depth) * math.tan(half_vfov)
    size = frame_h * 0.055
    x = -frame_h * 0.46
    y = frame_h * 0.44

    curve = bpy.data.curves.new("QCLabelCurve", "FONT")
    curve.body = text
    curve.size = max(size, 1e-4)
    curve.align_x = "LEFT"
    curve.align_y = "TOP"
    curve.space_line = 1.15
    obj = bpy.data.objects.new("QCLabel", curve)
    bpy.context.scene.collection.objects.link(obj)

    mat = bpy.data.materials.new("QCLabelMat")
    mat.use_nodes = True
    nt = mat.node_tree
    for node in list(nt.nodes):
        if node.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(node)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs[0].default_value = (1.0, 1.0, 1.0, 1.0)
    em.inputs[1].default_value = 1.0
    nt.links.new(em.outputs[0], nt.nodes["Material Output"].inputs[0])
    mat.use_backface_culling = False
    curve.materials.append(mat)

    cam_mat = Matrix.Translation(cam_obj.location) @ cam_obj.rotation_euler.to_matrix().to_4x4()
    obj.matrix_world = cam_mat @ Matrix.Translation((x, y, depth))
    bpy.context.view_layer.update()
    return obj


# --------------------------------------------------------------------------- #
# Wireframe + rig diagnostic geometry
# --------------------------------------------------------------------------- #

def build_wireframe_duplicates(asset_objs: list[Any], diag_len: float) -> list[Any]:
    scene = bpy.context.scene
    out: list[Any] = []
    thickness = max(diag_len * 0.0025, 0.0015)
    for src in asset_objs:
        dup = src.copy()
        dup.data = src.data.copy()
        dup.name = f"WF_{src.name}"
        scene.collection.objects.link(dup)
        dup.data.materials.clear()
        mod = dup.modifiers.new("QCSheetWire", "WIREFRAME")
        mod.thickness = thickness
        mod.use_even_offset = True
        mod.use_replace = False
        out.append(dup)
    mat = bpy.data.materials.new("QCSheetWireMat")
    mat.use_nodes = True
    nt = mat.node_tree
    for node in list(nt.nodes):
        if node.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(node)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs[0].default_value = (0.02, 0.02, 0.02, 1.0)
    em.inputs[1].default_value = 1.0
    nt.links.new(em.outputs[0], nt.nodes["Material Output"].inputs[0])
    for dup in out:
        dup.data.materials.append(mat)
    return out


ARMATURE_PATTERNS = {
    "arm": r"(upper_?arm|shoulder|lower_?arm|forearm|hand|finger)",
    "leg": r"(upper_?leg|thigh|lower_?leg|shin|calf|foot|toe)",
    "spine": r"(spine|chest|torso|hips?|pelvis)",
}


def apply_diagnostic_pose(armatures: list[Any]) -> dict[str, Any]:
    """Raise limb bones and add a slight squat so shoulder/hip tearing becomes visible."""
    info: dict[str, Any] = {"applied": False, "bones": [], "errors": []}
    if not armatures:
        info["reason"] = "no armature in scene"
        return info
    arm = armatures[0]
    if len(arm.pose.bones) == 0:
        info["reason"] = "armature has no bones"
        return info
    import re

    bpy.context.view_layer.objects.active = arm
    arm.hide_set(False)
    bpy.ops.object.mode_set(mode="POSE")
    touched = 0
    for pb in arm.pose.bones:
        name = pb.name.lower()
        if re.search(ARMATURE_PATTERNS["arm"], name):
            angle = math.radians(55.0)
        elif re.search(ARMATURE_PATTERNS["leg"], name):
            angle = math.radians(-20.0)
        elif re.search(ARMATURE_PATTERNS["spine"], name):
            angle = math.radians(-8.0)
        else:
            continue
        try:
            pb.matrix = pb.matrix @ Matrix.Rotation(angle, 4, "Y")
            info["bones"].append({"bone": pb.name, "rotation_deg": round(math.degrees(angle), 2), "axis": "local Y"})
            touched += 1
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"{pb.name}: {exc}")
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.context.view_layer.update()
    info["applied"] = touched > 0
    info["bones_touched"] = touched
    return info


def build_bone_boxes(armatures: list[Any], diag_len: float) -> tuple[Any | None, dict[str, Any]]:
    info: dict[str, Any] = {"bones_drawn": 0}
    if not armatures:
        info["reason"] = "no armature in scene"
        return None, info
    arm = armatures[0]
    bm = bmesh.new()
    width = max(diag_len * 0.012, 0.004)
    for pb in arm.pose.bones:
        head = arm.matrix_world @ pb.head
        tail = arm.matrix_world @ pb.tail
        length = (tail - head).length
        if length <= 1e-9:
            continue
        res = bmesh.ops.create_cube(bm, size=1.0)
        verts = res["verts"]
        for v in verts:
            v.co.x *= width
            v.co.y *= width
            v.co.z *= length
        mid = (head + tail) * 0.5
        rot = (tail - head).to_track_quat("Z", "Y").to_matrix().to_4x4()
        for v in verts:
            v.co = rot @ v.co + mid
        info["bones_drawn"] += 1
    if not info["bones_drawn"]:
        bm.free()
        info["reason"] = "no drawable bones"
        return None, info
    mesh = bpy.data.meshes.new("QCBoneBoxes")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("QCBoneBoxes", mesh)
    bpy.context.scene.collection.objects.link(obj)
    mat = bpy.data.materials.new("QCBoneBoxMat")
    mat.use_nodes = True
    nt = mat.node_tree
    for node in list(nt.nodes):
        if node.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(node)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs[0].default_value = (0.0, 0.35, 0.30, 1.0)
    em.inputs[1].default_value = 1.0
    nt.links.new(em.outputs[0], nt.nodes["Material Output"].inputs[0])
    obj.data.materials.append(mat)
    return obj, info


# --------------------------------------------------------------------------- #
# Rendering + compositing
# --------------------------------------------------------------------------- #

def render_cell(scene, cam_obj, cell: int, out_png: str) -> None:
    scene.camera = cam_obj
    scene.render.resolution_x = cell
    scene.render.resolution_y = cell
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_depth = "8"
    scene.render.filepath = out_png
    bpy.ops.render.render(write_still=True)


def load_image_buffer(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size[0], img.size[1]
    ch = img.channels
    buf = np.empty(w * h * ch, dtype=np.float32)
    img.pixels.foreach_get(buf)
    arr = buf.reshape(h, w, ch)[:, :, :3]
    bpy.data.images.remove(img)
    return np.ascontiguousarray(arr)


def compose_sheet(cell_pngs: list[str], cols: int, rows: int, cell: int, out_path: str, quality: int) -> dict[str, Any]:
    width, height = cols * cell, rows * cell
    gray = BACKGROUND_SRGB
    target = np.empty((height, width, 4), dtype=np.float32)
    target[:, :, 0] = gray
    target[:, :, 1] = gray
    target[:, :, 2] = gray
    target[:, :, 3] = 1.0

    stats: list[dict[str, Any]] = []
    for idx, png in enumerate(cell_pngs):
        arr = load_image_buffer(png)
        h, w = arr.shape[0], arr.shape[1]
        r, c = divmod(idx, cols)
        rb = rows - 1 - r  # Blender pixel buffers are bottom-up
        y0, x0 = rb * cell, c * cell
        hh = min(h, cell)
        ww = min(w, cell)
        target[y0 : y0 + hh, x0 : x0 + ww, :3] = arr[:hh, :ww, :3]

        rgb = arr[:hh, :ww, :3]
        lum = rgb.mean(axis=2)
        dev = np.abs(rgb - gray).max(axis=2)
        stats.append(
            {
                "cell_index": idx,
                "mean": round(float(lum.mean()), 5),
                "std": round(float(lum.std()), 5),
                "variance": round(float(lum.var()), 6),
                "min": round(float(lum.min()), 5),
                "max": round(float(lum.max()), 5),
                "non_background_pixels": int((dev > 0.05).sum()),
                "non_background_ratio": round(float((dev > 0.05).mean()), 5),
            }
        )

    sheet = bpy.data.images.new("QCSheet", width, height, alpha=False, float_buffer=False)
    sheet.colorspace_settings.name = "sRGB"
    sheet.pixels.foreach_set(target.reshape(-1))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    scene = bpy.context.scene
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = max(1, min(int(quality), 100))
    sheet.filepath_raw = os.path.abspath(out_path)
    sheet.file_format = "JPEG"
    sheet.save()
    saved_via = "Image.save"
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        sheet.save_render(filepath=os.path.abspath(out_path), scene=scene)
        saved_via = "Image.save_render"

    full = target[:, :, :3]
    full_lum = full.mean(axis=2)
    overall = {
        "mean": round(float(full_lum.mean()), 5),
        "std": round(float(full_lum.std()), 5),
        "variance": round(float(full_lum.var()), 6),
        "min": round(float(full_lum.min()), 5),
        "max": round(float(full_lum.max()), 5),
        "non_background_ratio": round(float((np.abs(full - gray).max(axis=2) > 0.05).mean()), 5),
    }
    bpy.data.images.remove(sheet)
    return {"saved_via": saved_via, "pixels": [width, height], "overall": overall, "cells": stats}


def main() -> int:
    try:
        args = parse_args()
        input_path = os.path.abspath(args.input)
        out_path = os.path.abspath(args.out)
        if not os.path.isfile(input_path):
            raise FileNotFoundError(f"Input asset not found: {input_path}")

        started = time.time()
        device_info = disable_gpu_compute_devices()
        device_before = {
            "igpu_node": args.igpu_node,
            "igpu_busy_percent": amd_gpu_busy(args.igpu_node),
            "nvidia": nvidia_snapshot(),
        }

        import_asset(input_path)
        asset_objs = [o for o in bpy.data.objects if o.type == "MESH"]
        if not asset_objs:
            raise RuntimeError("imported asset contains no mesh objects")
        for o in asset_objs:
            o.hide_render = False
        armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]

        lo, hi = world_bounds(asset_objs)
        studio = setup_studio(lo.z, lo, hi)
        diag_len = max((hi - lo).length, 1e-6)

        pose_info = {"applied": False, "reason": "disabled by --no-diagnostic-pose"}
        if not args.no_diagnostic_pose:
            pose_info = apply_diagnostic_pose(armatures)
        lo, hi = world_bounds(asset_objs)

        wire_dups = build_wireframe_duplicates(asset_objs, diag_len)
        bone_obj, bone_info = build_bone_boxes(armatures, diag_len)

        cameras = []
        for view in VIEW_DEFS:
            cam = add_camera(
                view["key"], view["kind"], lo, hi,
                view["azimuth"], view.get("elevation", 0.0), args.margin,
            )
            cameras.append((view, cam))

        scene = bpy.context.scene
        scene.render.engine = ENGINE_CANDIDATES[0]
        engine_used = ENGINE_CANDIDATES[0]
        engine_attempts: list[dict[str, Any]] = []
        if args.engine != "auto":
            scene.render.engine = args.engine
            engine_used = args.engine

        cell = int(args.cell)
        tmp_dir = os.path.join(os.path.dirname(out_path) or ".", "_qc_sheet_cells")
        os.makedirs(tmp_dir, exist_ok=True)
        cell_pngs: list[str] = []
        view_reports: list[dict[str, Any]] = []
        timings: list[float] = []

        for idx, (view, cam) in enumerate(cameras):
            wire = bool(view.get("wireframe"))
            for o in asset_objs:
                o.hide_render = wire          # shaded cells: original meshes; wireframe cell: hidden
            for d in wire_dups:
                d.hide_render = not wire
            if bone_obj is not None:
                bone_obj.hide_render = not wire
            for o in armatures:
                o.hide_render = True

            scale_note = (
                f"ORTHO {cam['object'].data.ortho_scale:.2f} m"
                if cam["object"].data.type == "ORTHO"
                else f"PERSP {cam['info'].get('distance_m', 0.0):.2f} m"
            )
            label = add_label(
                f"{view['label']}\n{scale_note} | GRID {GRID_STEP_M:.2f} m",
                cam["object"], cam["info"]["kind"],
                cam["object"].data.ortho_scale if cam["object"].data.type == "ORTHO" else 0.0,
                cam["info"].get("distance_m", diag_len * 3.0),
                cam["object"].data.lens,
            )

            png_path = os.path.join(tmp_dir, f"cell_{idx}_{view['key']}.png")
            t0 = time.time()
            rendered = False
            engines = [engine_used] if args.engine != "auto" else list(ENGINE_CANDIDATES)
            for eng in engines:
                try:
                    scene.render.engine = eng
                    if eng == "BLENDER_EEVEE_NEXT":
                        scene.eevee.taa_render_samples = 16
                    elif eng == "CYCLES":
                        scene.cycles.samples = 24
                        scene.cycles.device = "CPU"
                    render_cell(scene, cam["object"], cell, png_path)
                    engine_used = eng
                    rendered = True
                    engine_attempts.append({"cell": idx, "engine": eng, "ok": True})
                    break
                except Exception as exc:  # noqa: BLE001
                    engine_attempts.append({"cell": idx, "engine": eng, "ok": False, "error": str(exc)})
            if not rendered:
                raise RuntimeError(f"all render engines failed for cell {idx} ({view['key']})")
            dt = time.time() - t0
            timings.append(round(dt, 3))
            cell_pngs.append(png_path)
            info = dict(cam["info"])
            info.update({"row": idx // args.cols, "col": idx % args.cols, "render_seconds": round(dt, 3),
                         "wireframe_view": wire, "label": view["label"]})
            view_reports.append(info)
            if label and label.name in bpy.data.objects:
                bpy.data.objects.remove(label, do_unlink=True)

        sheet_stats = compose_sheet(cell_pngs, args.cols, args.rows, cell, out_path, args.quality)

        device_after = {
            "igpu_busy_percent": amd_gpu_busy(args.igpu_node),
            "nvidia": nvidia_snapshot(),
        }
        report = {
            "ok": True,
            "input": input_path,
            "sheet": out_path,
            "blender_version": bpy.app.version_string,
            "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "layout": {"rows": args.rows, "cols": args.cols, "cell_px": cell,
                       "sheet_px": [args.cols * cell, args.rows * cell]},
            "background_srgb": BACKGROUND_SRGB,
            "studio": studio,
            "views": view_reports,
            "rig": {"armatures": [a.name for a in armatures], "diagnostic_pose": pose_info, "bone_boxes": bone_info},
            "render": {
                "engine": engine_used,
                "engine_attempts": engine_attempts,
                "cell_seconds": timings,
                "total_seconds": round(time.time() - started, 3),
                "jpeg_quality": args.quality,
                "saved_via": sheet_stats["saved_via"],
            },
            "device_policy": {
                "goal": "AMD iGPU offscreen only; RTX 5080 (gpu-lease) and R9700 inference GPU untouched",
                "env": {
                    "MESA_VK_DEVICE_SELECT": os.environ.get("MESA_VK_DEVICE_SELECT"),
                    "DISPLAY": os.environ.get("DISPLAY"),
                    "WAYLAND_DISPLAY": os.environ.get("WAYLAND_DISPLAY"),
                },
                "cycles": device_info,
                "before": device_before,
                "after": device_after,
            },
            "sheet_stats": sheet_stats,
            "aabb_min": [round(v, 6) for v in lo],
            "aabb_max": [round(v, 6) for v in hi],
            "dimensions_m": [round(hi.x - lo.x, 6), round(hi.y - lo.y, 6), round(hi.z - lo.z, 6)],
            "min_z_m": round(lo.z, 6),
        }
        if args.report:
            rep_path = os.path.abspath(args.report)
            os.makedirs(os.path.dirname(rep_path) or ".", exist_ok=True)
            with open(rep_path, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)

        print(
            f"QC_SHEET OK views={len(cell_pngs)} sheet={out_path} "
            f"{sheet_stats['pixels'][0]}x{sheet_stats['pixels'][1]} "
            f"variance={sheet_stats['overall']['variance']} engine={engine_used} "
            f"time={report['render']['total_seconds']}s"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"QC_SHEET ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
