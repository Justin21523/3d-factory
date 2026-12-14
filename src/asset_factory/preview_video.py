#!/usr/bin/env python3
"""Headless Turntable / Animation Preview Video Generator (P2-5E).

Renders a 3-second 720p/15fps turntable (or skeletal animation clip if present)
via Blender 4.5 offscreen on AMD iGPU (`renderD129`, 0 RTX 5080 usage), then
encodes H.264 `preview.mp4` via `ffmpeg`.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
DEFAULT_FFMPEG = os.environ.get("FFMPEG_BIN", "/usr/bin/ffmpeg")


def render_preview_video(
    input_glb: str,
    out_mp4: str,
    *,
    duration_s: float = 3.0,
    fps: int = 15,
    width: int = 1280,
    height: int = 720,
    igpu_node: str = "renderD129",
    blender_bin: str = DEFAULT_BLENDER,
    ffmpeg_bin: str = DEFAULT_FFMPEG,
    timeout: int = 300,
) -> dict[str, Any]:
    """Render an offscreen turntable / animation preview MP4 (zero RTX 5080 usage)."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")
    if not os.path.isfile(blender_bin):
        raise FileNotFoundError(f"Blender binary not found: {blender_bin}")
    if not os.path.isfile(ffmpeg_bin):
        raise FileNotFoundError(f"ffmpeg binary not found: {ffmpeg_bin}")

    frames_total = max(12, int(round(duration_s * fps)))
    tmp_dir = tempfile.mkdtemp(prefix="preview_vid_")
    frames_dir = os.path.join(tmp_dir, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)

    render_script = f"""
import bpy, math, os
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath={os.path.abspath(input_glb)!r})
scene = bpy.context.scene

# Exclude glTF bone Icosphere placeholders from bounds
meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
if not meshes:
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if not meshes:
    raise RuntimeError("No mesh objects to render")

if bpy.data.actions:
    scene.frame_set(1)
bpy.context.view_layer.update()

pts = []
for o in meshes:
    nv = len(o.data.vertices)
    if nv > 0:
        step = max(1, nv // 200)
        for idx in range(0, nv, step):
            pts.append(o.matrix_world @ o.data.vertices[idx].co)
    else:
        pts.extend(o.matrix_world @ Vector(c) for c in o.bound_box)
vmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
vmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
center = (vmin + vmax) * 0.5
size = vmax - vmin
radius = max(size.length * 0.5, 0.35)

# Pivot camera around target
pivot = bpy.data.objects.new("TurntablePivot", None)
pivot.location = center
scene.collection.objects.link(pivot)

cam_data = bpy.data.cameras.new("PreviewCam")
cam_data.lens = 45.0
cam = bpy.objects.new("PreviewCam", cam_data) if hasattr(bpy, "objects") else bpy.data.objects.new("PreviewCam", cam_data)
cam.location = (0.0, -radius * 2.4, radius * 0.35)
cam.parent = pivot
scene.collection.objects.link(cam)
scene.camera = cam

# Aim camera at pivot
con = cam.constraints.new("TRACK_TO")
con.target = pivot
con.track_axis = "TRACK_NEGATIVE_Z"
con.up_axis = "UP_Y"

# Even studio 3-point lighting
for name, loc, energy in [
    ("Key", (radius * 2.5, -radius * 2.5, radius * 3.0), 400.0),
    ("Fill", (-radius * 2.5, -radius * 1.5, radius * 1.5), 180.0),
    ("Rim", (0.0, radius * 3.0, radius * 2.0), 220.0),
]:
    ld = bpy.data.lights.new(name, "AREA")
    ld.energy = energy * max(1.0, radius)
    ld.size = radius * 1.5
    lo = bpy.data.objects.new(name, ld)
    lo.location = center + Vector(loc)
    lc = lo.constraints.new("TRACK_TO")
    lc.target = pivot
    lc.track_axis = "TRACK_NEGATIVE_Z"
    lc.up_axis = "UP_Y"
    scene.collection.objects.link(lo)

# Neutral studio background (#1f2430)
world = bpy.data.worlds.new("StudioWorld")
world.color = (0.12, 0.14, 0.19)
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs[0].default_value = (0.12, 0.14, 0.19, 1.0)
    bg.inputs[1].default_value = 1.0
scene.world = world

# Prefer Workbench/EEVEE Next on CPU/iGPU (0 RTX 5080 usage)
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE"
scene.render.resolution_x = {int(width)}
scene.render.resolution_y = {int(height)}
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.fps = {int(fps)}
scene.frame_start = 1
scene.frame_end = {int(frames_total)}

# Play skeletal action if present while rotating turntable
has_anim = bool(bpy.data.actions)
for i in range(1, {int(frames_total)} + 1):
    if has_anim:
        scene.frame_set(i)
    pivot.rotation_euler = (0.0, 0.0, 2.0 * math.pi * ((i - 1) / float({int(frames_total)})))
    scene.render.filepath = os.path.join({frames_dir!r}, f"frame_{{i:04d}}.png")
    bpy.ops.render.render(write_still=True)
print("PREVIEW_FRAMES_OK", {int(frames_total)})
"""
    env = dict(os.environ)
    env["__EGL_VENDOR_LIBRARY_FILENAMES"] = "/usr/share/glvnd/egl_vendor.d/50_mesa.json"
    env["MESA_VK_DEVICE_SELECT"] = "1002:*"
    env["DRI_PRIME"] = f"pci-0000:00:00.0"  # safe AMD iGPU hint when Mesa present
    env["CUDA_VISIBLE_DEVICES"] = ""  # strictly 0 RTX 5080 usage

    try:
        proc = subprocess.run(
            [blender_bin, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", render_script],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            return {"ok": False, "stage": "blender_render", "stderr": proc.stderr[-1200:], "stdout": proc.stdout[-1200:]}

        ff = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-framerate",
                str(int(fps)),
                "-i",
                os.path.join(frames_dir, "frame_%04d.png"),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                os.path.abspath(out_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if ff.returncode != 0 or not os.path.isfile(out_mp4):
            return {"ok": False, "stage": "ffmpeg_encode", "stderr": ff.stderr[-1200:]}

        # Verify middle rendered frame is non-black (pixel_std > 12.0)
        mid_frame = os.path.join(frames_dir, f"frame_{max(1, frames_total // 2):04d}.png")
        pixel_std = 0.0
        if os.path.isfile(mid_frame):
            from PIL import Image, ImageStat

            with Image.open(mid_frame) as im:
                pixel_std = float(ImageStat.Stat(im.convert("L")).stddev[0])
        if pixel_std <= 12.0:
            return {"ok": False, "stage": "black_frame_check", "pixel_std": round(pixel_std, 2)}

        return {
            "ok": True,
            "out_mp4": os.path.abspath(out_mp4),
            "bytes": os.path.getsize(out_mp4),
            "frames": frames_total,
            "fps": fps,
            "resolution": [width, height],
            "pixel_std": round(pixel_std, 2),
            "igpu_hint": igpu_node,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def render_rig_xray_and_filmstrip(
    input_glb: str,
    out_mp4: str,
    out_filmstrip_jpg: str,
    *,
    duration_s: float = 2.5,
    fps: int = 12,
    width: int = 960,
    height: int = 720,
    blender_bin: str = DEFAULT_BLENDER,
    ffmpeg_bin: str = DEFAULT_FFMPEG,
    timeout: int = 300,
) -> dict[str, Any]:
    """Render an X-Ray skeleton motion video + 6-frame motion_filmstrip.jpg (0 RTX 5080)."""
    if not os.path.isfile(input_glb):
        raise FileNotFoundError(f"Input GLB not found: {input_glb}")

    frames_total = max(12, int(round(duration_s * fps)))
    tmp_dir = tempfile.mkdtemp(prefix="rig_xray_")
    frames_dir = os.path.join(tmp_dir, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_filmstrip_jpg)), exist_ok=True)

    xray_script = f"""
import bpy, math, os
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath={os.path.abspath(input_glb)!r})
scene = bpy.context.scene

arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
if arm:
    arm.show_in_front = True
    arm.data.display_type = "STICK"

meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]
if not meshes:
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if not meshes:
    raise RuntimeError("No meshes found")

if bpy.data.actions:
    scene.frame_set(1)
bpy.context.view_layer.update()

pts = []
for o in meshes:
    nv = len(o.data.vertices)
    if nv > 0:
        step = max(1, nv // 200)
        for idx in range(0, nv, step):
            pts.append(o.matrix_world @ o.data.vertices[idx].co)
vmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
vmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
center = (vmin + vmax) * 0.5
radius = max((vmax - vmin).length * 0.5, 0.35)

for o in meshes:
    o.color = (0.45, 0.80, 1.0, 1.0)

bone_mesh_data = bpy.data.meshes.new("XRayBonesMesh")
bone_obj = bpy.data.objects.new("XRayBones", bone_mesh_data)
bone_obj.color = (1.0, 0.85, 0.2, 1.0)
bone_obj.show_in_front = True
scene.collection.objects.link(bone_obj)

def _update_bone_sticks():
    if not arm:
        return
    dg = bpy.context.evaluated_get_depsgraph() if hasattr(bpy.context, "evaluated_get_depsgraph") else bpy.context.evaluated_depsgraph_get()
    arm_eval = arm.evaluated_get(dg)
    mw = arm_eval.matrix_world
    import bmesh
    bm = bmesh.new()
    for pb in arm_eval.pose.bones:
        p0 = mw @ pb.head
        p1 = mw @ pb.tail
        vec = p1 - p0
        if vec.length < 1e-4:
            continue
        perp1 = vec.orthogonal().normalized() * 0.018
        perp2 = vec.cross(perp1).normalized() * 0.018
        v0 = bm.verts.new(p0 + perp1)
        v1 = bm.verts.new(p0 - perp1)
        v2 = bm.verts.new(p0 + perp2)
        v3 = bm.verts.new(p1)
        bm.faces.new((v0, v1, v3))
        bm.faces.new((v1, v2, v3))
        bm.faces.new((v2, v0, v3))
        bm.faces.new((v0, v2, v1))
    bm.to_mesh(bone_mesh_data)
    bm.free()
    bone_mesh_data.update()

cam_d = bpy.data.cameras.new("XRayCam")
cam_d.lens = 72.0
cam = bpy.data.objects.new("XRayCam", cam_d)
cam.location = center + Vector((radius * 1.15, -radius * 2.45, radius * 0.35))
cam.rotation_euler = (center - cam.location).normalized().to_track_quat("-Z", "Y").to_euler()
scene.collection.objects.link(cam)
scene.camera = cam

world = bpy.data.worlds.new("XRayWorld")
world.color = (0.08, 0.09, 0.12)
scene.world = world

scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "OBJECT"
scene.display.shading.background_type = "WORLD"
scene.display.shading.show_xray = True
scene.display.shading.xray_alpha = 0.65
scene.render.resolution_x = {int(width)}
scene.render.resolution_y = {int(height)}
scene.render.image_settings.file_format = "PNG"

# Map timeline across active NLA/Action range
f_start, f_end = 1, 60
if arm and arm.animation_data:
    if arm.animation_data.action:
        f_start, f_end = arm.animation_data.action.frame_range
    elif arm.animation_data.nla_tracks:
        for tr in arm.animation_data.nla_tracks:
            for st in tr.strips:
                f_start = min(f_start, st.frame_start)
                f_end = max(f_end, st.frame_end)

for i in range(1, {int(frames_total)} + 1):
    frac = (i - 1) / float(max(1, {int(frames_total)} - 1))
    fr = int(round(f_start + frac * max(1.0, (f_end - f_start))))
    scene.frame_set(fr)
    _update_bone_sticks()
    scene.render.filepath = os.path.join({frames_dir!r}, f"frame_{{i:04d}}.png")
    bpy.ops.render.render(write_still=True)
"""
    env = dict(os.environ)
    env["CUDA_VISIBLE_DEVICES"] = ""
    try:
        proc = subprocess.run(
            [blender_bin, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", xray_script],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            return {"ok": False, "stage": "blender_xray", "stderr": proc.stderr[-800:]}

        ff = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-framerate",
                str(int(fps)),
                "-i",
                os.path.join(frames_dir, "frame_%04d.png"),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                os.path.abspath(out_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if ff.returncode != 0 or not os.path.isfile(out_mp4):
            return {"ok": False, "stage": "ffmpeg_xray", "stderr": ff.stderr[-800:]}

        # Build 3x2 motion_filmstrip.jpg at 0%, 20%, 40%, 60%, 80%, 100%
        from PIL import Image, ImageDraw, ImageStat

        pcts = [0, 20, 40, 60, 80, 100]
        tw, th = 420, 315
        sheet = Image.new("RGB", (tw * 3, th * 2), (18, 21, 28))
        draw = ImageDraw.Draw(sheet)
        stds: list[float] = []
        for idx, pct in enumerate(pcts):
            fnum = max(1, min(frames_total, 1 + int(round((frames_total - 1) * (pct / 100.0)))))
            fp = os.path.join(frames_dir, f"frame_{fnum:04d}.png")
            r, c = divmod(idx, 3)
            with Image.open(fp) as im:
                rgb = im.convert("RGB").resize((tw, th))
                stds.append(float(ImageStat.Stat(rgb.convert("L")).stddev[0]))
                sheet.paste(rgb, (c * tw, r * th))
            draw.rectangle([c * tw + 6, r * th + 6, c * tw + 155, r * th + 28], fill=(15, 17, 22))
            draw.text((c * tw + 12, r * th + 10), f"{pct}% (f{fnum})", fill=(230, 234, 242))
        sheet.save(out_filmstrip_jpg, format="JPEG", quality=92)
        min_std = round(min(stds) if stds else 0.0, 2)
        return {
            "ok": min_std > 12.0,
            "out_mp4": os.path.abspath(out_mp4),
            "out_filmstrip_jpg": os.path.abspath(out_filmstrip_jpg),
            "pixel_std_min": min_std,
            "bytes": os.path.getsize(out_mp4),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render turntable/animation preview.mp4 (0 RTX 5080 usage)")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration", type=float, default=3.0)
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args(argv)
    res = render_preview_video(
        args.input,
        args.out,
        duration_s=args.duration,
        fps=args.fps,
        width=args.width,
        height=args.height,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
