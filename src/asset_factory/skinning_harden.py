#!/usr/bin/env python3
"""Blender 4.5.17 LTS GPU skinning weight hardening post-processor (DR-B1).

Applies deterministic LBS alignment across Godot 4.7, Unity 6 & Three.js 0.187:
  1. Sets Armature Modifier `use_deform_preserve_volume = False` (pure LBS, no DQS)
  2. Smooths shoulder/hip vertex groups (`factor=0.30, repeat=2`)
  3. `vertex_group_clean(group_select_mode='ALL', limit=0.01)`
  4. `vertex_group_limit_total(group_select_mode='ALL', limit=4)`
  5. `vertex_group_normalize_all(group_select_mode='ALL', lock_active=False)`
  6. Assigns any zero-weight vertex cleanly to its nearest/first deform bone (1.0)
     so G7 (`1 <= k <= 4`, `|sum(w) - 1.0| < 1e-4`) is strictly guaranteed.

Can be invoked with `python3` (spawns headless Blender 4.5) or directly by Blender.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
SHOULDER_HIP_RE = re.compile(
    r"(shoulder|clavicle|upper_?arm|leftarm|rightarm|hip|pelvis|thigh|upper_?leg|upleg)",
    re.IGNORECASE,
)

try:
    import bpy  # type: ignore
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


def _measure_weights(mesh_obj: bpy.types.Object, eps: float = 1e-6) -> dict[str, Any]:
    max_inf = 0
    zero_verts = 0
    over_four = 0
    max_sum_err = 0.0
    vg_names = {vg.index: vg.name for vg in mesh_obj.vertex_groups}

    for v in mesh_obj.data.vertices:
        ws = [g.weight for g in v.groups if g.weight > eps and g.group in vg_names]
        k = len(ws)
        if k == 0:
            zero_verts += 1
        if k > max_inf:
            max_inf = k
        if k > 4:
            over_four += 1
        if k > 0:
            err = abs(sum(ws) - 1.0)
            if err > max_sum_err:
                max_sum_err = err

    return {
        "verts": len(mesh_obj.data.vertices),
        "vertex_groups": len(mesh_obj.vertex_groups),
        "max_influences": max_inf,
        "zero_weight_verts": zero_verts,
        "over_four_verts": over_four,
        "max_abs_sum_error": round(max_sum_err, 8),
    }


def _import_scene(filepath: str) -> None:
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=filepath)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=filepath)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=filepath)
    else:
        raise ValueError(f"Unsupported input format for skinning_harden: {ext}")
    bpy.context.view_layer.update()


def _export_scene(filepath: str) -> None:
    ext = os.path.splitext(filepath)[1].lower()
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    if ext == ".blend":
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(filepath))
    elif ext in (".glb", ".gltf"):
        fmt = "GLB" if ext == ".glb" else "GLTF_SEPARATE"
        bpy.ops.export_scene.gltf(
            filepath=os.path.abspath(filepath),
            export_format=fmt,
            export_apply=False,
            export_skins=True,
            export_all_influences=False,
            export_tangents=True,
            export_extras=True,
            export_draco_mesh_compression_enable=False,
        )
    elif ext == ".fbx":
        bpy.ops.export_scene.fbx(filepath=os.path.abspath(filepath))
    else:
        raise ValueError(f"Unsupported output format for skinning_harden: {ext}")


def _blender_harden(
    input_path: str,
    out_path: str,
    *,
    clean_limit: float = 0.01,
    max_influences: int = 4,
    smooth_factor: float = 0.30,
    smooth_repeat: int = 2,
    report_path: str = "",
) -> dict[str, Any]:
    _import_scene(input_path)
    mesh_objs = [o for o in bpy.data.objects if o.type == "MESH" and len(o.vertex_groups) > 0]
    if not mesh_objs:
        raise RuntimeError("No skinned mesh objects (with vertex groups) found")

    per_mesh: list[dict[str, Any]] = []
    for obj in mesh_objs:
        before = _measure_weights(obj)

        # Capture dominant bone per vertex as fallback in case vertex_group_clean zeroes a vertex
        fallback_bone: dict[int, int] = {}
        for v in obj.data.vertices:
            if v.groups:
                best_g = max(v.groups, key=lambda g: g.weight)
                fallback_bone[v.index] = best_g.group

        # 1. Force pure LBS on all Armature modifiers
        arm_mods = [m for m in obj.modifiers if m.type == "ARMATURE"]
        for m in arm_mods:
            m.use_deform_preserve_volume = False
        preserve_volume_after = [bool(m.use_deform_preserve_volume) for m in arm_mods]

        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        # 2. Smooth shoulder/hip vertex groups
        smoothed_groups: list[str] = []
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        for vg in obj.vertex_groups:
            if SHOULDER_HIP_RE.search(vg.name):
                obj.vertex_groups.active_index = vg.index
                try:
                    bpy.ops.object.vertex_group_smooth(
                        group_select_mode="ACTIVE",
                        factor=smooth_factor,
                        repeat=smooth_repeat,
                    )
                    smoothed_groups.append(vg.name)
                except Exception:
                    pass
        bpy.ops.object.mode_set(mode="OBJECT")

        # 3. Clean tiny weights (< 0.01)
        bpy.ops.object.vertex_group_clean(group_select_mode="ALL", limit=clean_limit)

        # 4. Limit total bone influences per vertex (<= 4)
        bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=max_influences)

        # 5. Rescue any zero-weight vertex before normalization
        default_vg_idx = obj.vertex_groups[0].index
        rescued = 0
        for v in obj.data.vertices:
            if not any(g.weight > 1e-6 for g in v.groups):
                target_idx = fallback_bone.get(v.index, default_vg_idx)
                obj.vertex_groups[target_idx].add([v.index], 1.0, "REPLACE")
                rescued += 1

        # 6. Normalize all vertex group weights strictly to sum == 1.0
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)

        # 7. Guarantee float32 precision after normalization (double-check)
        for v in obj.data.vertices:
            active_gs = [(g.group, float(g.weight)) for g in v.groups if g.weight > 1e-6]
            if not active_gs:
                continue
            s = sum(w for _, w in active_gs)
            if abs(s - 1.0) > 1e-6 and s > 0.0:
                for g_idx, w in active_gs:
                    obj.vertex_groups[g_idx].add([v.index], w / s, "REPLACE")

        after = _measure_weights(obj)
        per_mesh.append(
            {
                "name": obj.name,
                "armature_modifiers": len(arm_mods),
                "use_deform_preserve_volume_after": preserve_volume_after,
                "smoothed_groups": smoothed_groups,
                "rescued_zero_verts": rescued,
                "before": before,
                "after": after,
            }
        )

    _export_scene(out_path)

    report = {
        "ok": True,
        "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "blender_version": bpy.app.version_string,
        "input": os.path.abspath(input_path),
        "output": os.path.abspath(out_path),
        "params": {
            "clean_limit": clean_limit,
            "max_influences": max_influences,
            "smooth_factor": smooth_factor,
            "smooth_repeat": smooth_repeat,
        },
        "meshes": per_mesh,
    }
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        with open(os.path.abspath(report_path), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    return report


def harden_skinning(
    input_path: str,
    out_path: str,
    *,
    clean_limit: float = 0.01,
    max_influences: int = 4,
    smooth_factor: float = 0.30,
    smooth_repeat: int = 2,
    report_path: str = "",
    blender_bin: str = DEFAULT_BLENDER,
    timeout: int = 180,
) -> dict[str, Any]:
    if IN_BLENDER:
        return _blender_harden(
            input_path,
            out_path,
            clean_limit=clean_limit,
            max_influences=max_influences,
            smooth_factor=smooth_factor,
            smooth_repeat=smooth_repeat,
            report_path=report_path,
        )

    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input asset not found: {input_path}")
    if not os.path.isfile(blender_bin):
        raise FileNotFoundError(f"Blender binary not found: {blender_bin}")

    cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        os.path.realpath(__file__),
        "--",
        "--input",
        os.path.abspath(input_path),
        "--out",
        os.path.abspath(out_path),
        "--clean-limit",
        str(clean_limit),
        "--max-influences",
        str(max_influences),
        "--smooth-factor",
        str(smooth_factor),
        "--smooth-repeat",
        str(smooth_repeat),
    ]
    if report_path:
        cmd += ["--report", os.path.abspath(report_path)]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"skinning_harden failed rc={proc.returncode}:\n{proc.stdout}\n{proc.stderr}")

    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("SKINNING_HARDEN_OK "):
            return json.loads(line[len("SKINNING_HARDEN_OK ") :])
    return {"ok": True, "output": os.path.abspath(out_path)}


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if IN_BLENDER and "--" in sys.argv else sys.argv[1:]
    ap = argparse.ArgumentParser(description="Blender 4.5 GPU skinning weight hardening")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--clean-limit", type=float, default=0.01)
    ap.add_argument("--max-influences", type=int, default=4)
    ap.add_argument("--smooth-factor", type=float, default=0.30)
    ap.add_argument("--smooth-repeat", type=int, default=2)
    ap.add_argument("--report", default="")
    ap.add_argument("--blender", default=DEFAULT_BLENDER)
    args = ap.parse_args(argv)

    if IN_BLENDER:
        rep = _blender_harden(
            args.input,
            args.out,
            clean_limit=args.clean_limit,
            max_influences=args.max_influences,
            smooth_factor=args.smooth_factor,
            smooth_repeat=args.smooth_repeat,
            report_path=args.report,
        )
        print("SKINNING_HARDEN_OK " + json.dumps(rep, ensure_ascii=False))
        return 0

    rep = harden_skinning(
        args.input,
        args.out,
        clean_limit=args.clean_limit,
        max_influences=args.max_influences,
        smooth_factor=args.smooth_factor,
        smooth_repeat=args.smooth_repeat,
        report_path=args.report,
        blender_bin=args.blender,
    )
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
