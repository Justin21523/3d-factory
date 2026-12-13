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

bpy.context.view_layer.update()
pts = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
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
cam_data.lens = 50.0
cam = bpy.data.objects.new("PreviewCam", cam_data)
cam.location = (0.0, -radius * 2.9, radius * 0.55)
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

# Dark neutral studio world
world = bpy.data.worlds.new("StudioWorld")
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs[0].default_value = (0.06, 0.07, 0.10, 1.0)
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

        return {
            "ok": True,
            "out_mp4": os.path.abspath(out_mp4),
            "bytes": os.path.getsize(out_mp4),
            "frames": frames_total,
            "fps": fps,
            "resolution": [width, height],
            "igpu_hint": igpu_node,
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
