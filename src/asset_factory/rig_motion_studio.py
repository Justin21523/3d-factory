#!/usr/bin/env python3
"""Part 2: Iterative Rig & Motion Evaluation Studio (P3-4A-Plus).

Provides:
  - inspect_rig_and_motions(glb_path) -> bone hierarchy, Humanoid coverage, G7 summary,
    NLA clips + per-clip Motion QA Scorecard (slide_m, min_foot_z_m, loop_delta, grade)
  - edit_or_add_motion(...) -> procedural speed_scale, arm_spread_deg, mirror_lr,
    clean_foot_sliding, loop_blend_frames, NLA clip addition, preview.mp4 + before/after QA
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Any

_REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")

HUMANOID_CORE_BONES: tuple[str, ...] = (
    "Hips",
    "Spine",
    "Chest",
    "UpperChest",
    "Neck",
    "Head",
    "LeftShoulder",
    "LeftUpperArm",
    "LeftLowerArm",
    "LeftHand",
    "RightShoulder",
    "RightUpperArm",
    "RightLowerArm",
    "RightHand",
    "LeftUpperLeg",
    "LeftLowerLeg",
    "LeftFoot",
    "LeftToes",
    "RightUpperLeg",
    "RightLowerLeg",
    "RightFoot",
    "RightToes",
)


def _blender_inspect_worker(glb_path: str, report_json: str) -> None:
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb_path)

    arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.name.startswith("Icosphere")]

    bones: list[str] = [b.name for b in arm.data.bones] if arm else []
    bone_lows = {b.lower() for b in bones}
    matched_humanoid = [hb for hb in HUMANOID_CORE_BONES if hb.lower() in bone_lows]
    coverage_pct = round(100.0 * len(matched_humanoid) / len(HUMANOID_CORE_BONES), 1) if bones else 0.0

    # G7 summary
    max_inf = 0
    non_norm = 0
    for m in meshes:
        if not m.vertex_groups:
            continue
        for v in m.data.vertices:
            nz = [g.weight for g in v.groups if g.weight > 1e-6]
            if len(nz) > max_inf:
                max_inf = len(nz)
            if nz and abs(sum(nz) - 1.0) > 1e-4:
                non_norm += 1

    # Collect actions (from NLA strips or active action)
    actions: list[tuple[str, Any]] = []
    seen_act = set()
    if arm and arm.animation_data:
        for tr in arm.animation_data.nla_tracks:
            for st in tr.strips:
                if st.action and st.action.name not in seen_act:
                    actions.append((tr.name or st.action.name, st.action))
                    seen_act.add(st.action.name)
        if arm.animation_data.action and arm.animation_data.action.name not in seen_act:
            act = arm.animation_data.action
            actions.append((act.name, act))
            seen_act.add(act.name)
    for act in bpy.data.actions:
        if act.name not in seen_act:
            actions.append((act.name, act))
            seen_act.add(act.name)

    fps = float(bpy.context.scene.render.fps or 24.0)
    foot_names = [b for b in bones if any(k in b.lower() for k in ("foot", "toe"))]
    scorecards: list[dict[str, Any]] = []

    if arm and actions:
        if not arm.animation_data:
            arm.animation_data_create()
        # Mute NLA tracks temporarily to evaluate each action cleanly
        orig_mute = [(tr, tr.mute) for tr in arm.animation_data.nla_tracks]
        for tr in arm.animation_data.nla_tracks:
            tr.mute = True

        for clip_label, act in actions:
            f0, f1 = act.frame_range
            f_start = int(round(f0))
            f_end = max(f_start + 1, int(round(f1)))
            n_frames = f_end - f_start + 1
            dur_s = round(n_frames / fps, 3)

            arm.animation_data.action = act
            min_foot_z = None
            foot_xy_history: dict[str, list[tuple[float, float, float]]] = {fn: [] for fn in foot_names[:2]}
            pose_first: list[tuple[float, float, float]] = []
            pose_last: list[tuple[float, float, float]] = []

            sample_frames = list(range(f_start, f_end + 1, max(1, n_frames // 24)))
            if sample_frames[-1] != f_end:
                sample_frames.append(f_end)

            for idx, fr in enumerate(sample_frames):
                bpy.context.scene.frame_set(fr)
                bpy.context.view_layer.update()
                for fn in foot_names[:2]:
                    pb = arm.pose.bones.get(fn)
                    if pb:
                        wp = arm.matrix_world @ pb.head
                        min_foot_z = wp.z if min_foot_z is None else min(min_foot_z, wp.z)
                        foot_xy_history[fn].append((wp.x, wp.y, wp.z))
                if idx == 0:
                    pose_first = [(pb.rotation_euler.x, pb.rotation_euler.y, pb.rotation_euler.z) for pb in arm.pose.bones]
                if idx == len(sample_frames) - 1:
                    pose_last = [(pb.rotation_euler.x, pb.rotation_euler.y, pb.rotation_euler.z) for pb in arm.pose.bones]

            slide_m = 0.0
            skate_frames = 0
            total_stance = 0
            contact_zs: list[float] = []
            for fn, pts in foot_xy_history.items():
                if len(pts) < 2:
                    continue
                z_floor = min(p[2] for p in pts) + 0.025
                for i in range(1, len(pts)):
                    if pts[i][2] <= z_floor and pts[i - 1][2] <= z_floor:
                        total_stance += 1
                        contact_zs.append(pts[i][2])
                        dxy = math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
                        if dxy > 0.015:
                            skate_frames += 1
                        if dxy > slide_m:
                            slide_m = dxy

            # Mean jerk (m/s^3) from sampled foot trajectories
            dt_s = max(1e-3, dur_s / max(1, len(sample_frames) - 1))
            jerks: list[float] = []
            for pts in foot_xy_history.values():
                if len(pts) >= 4:
                    for i in range(3, len(pts)):
                        a1 = ((pts[i-1][0]-2*pts[i-2][0]+pts[i-3][0])/(dt_s**2), (pts[i-1][1]-2*pts[i-2][1]+pts[i-3][1])/(dt_s**2), (pts[i-1][2]-2*pts[i-2][2]+pts[i-3][2])/(dt_s**2))
                        a2 = ((pts[i][0]-2*pts[i-1][0]+pts[i-2][0])/(dt_s**2), (pts[i][1]-2*pts[i-1][1]+pts[i-2][1])/(dt_s**2), (pts[i][2]-2*pts[i-1][2]+pts[i-2][2])/(dt_s**2))
                        jerks.append(math.sqrt((a2[0]-a1[0])**2 + (a2[1]-a1[1])**2 + (a2[2]-a1[2])**2) / dt_s)

            joint_limit_violations = 0
            for pb in arm.pose.bones:
                if any(k in pb.name.lower() for k in ("knee", "lowerleg", "elbow", "lowerarm")):
                    ang_deg = math.degrees(pb.rotation_euler.to_quaternion().angle)
                    if ang_deg > 165.0:
                        joint_limit_violations += 1

            loop_delta = 0.0
            if pose_first and pose_last and len(pose_first) == len(pose_last):
                loop_delta = max(
                    math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)
                    for a, b in zip(pose_first, pose_last)
                )

            min_fz = round(min_foot_z, 4) if min_foot_z is not None else 0.0
            slide_m = round(slide_m, 4)
            loop_delta = round(loop_delta, 4)
            loop_delta_deg = round(math.degrees(loop_delta), 2)
            skate_ratio = round(skate_frames / max(1, total_stance), 4)
            foot_sliding_score = round(max(0.0, min(100.0, 100.0 * (1.0 - slide_m / 0.25))), 1)
            max_penetration_mm = round(max(0.0, -min_fz) * 1000.0, 2)
            mean_floating_mm = round(max(0.0, sum(contact_zs) / len(contact_zs)) * 1000.0, 2) if contact_zs else 0.0
            mean_jerk_m_s3 = round(sum(jerks) / len(jerks), 3) if jerks else 0.0

            suggestions: list[str] = []
            if min_fz < -0.02:
                suggestions.append("Run clean_foot_sliding to clamp foot penetration >= 0.0m")
            if slide_m > 0.08:
                suggestions.append("Enable clean_foot_sliding to lock stance foot XY")
            if loop_delta > 0.15:
                suggestions.append("Increase loop_blend_frames for smoother cycle transition")

            if min_fz < -0.04 or slide_m > 0.22:
                grade = "NEEDS_FIX"
            elif suggestions:
                grade = "WARN"
            else:
                grade = "PASS"

            scorecards.append(
                {
                    "clip_name": clip_label,
                    "duration_s": dur_s,
                    "frames": n_frames,
                    "slide_m": slide_m,
                    "min_foot_z_m": min_fz,
                    "loop_delta": loop_delta,
                    "foot_sliding_score": foot_sliding_score,
                    "skate_ratio": skate_ratio,
                    "max_penetration_mm": max_penetration_mm,
                    "mean_floating_mm": mean_floating_mm,
                    "mean_jerk_m_s3": mean_jerk_m_s3,
                    "joint_limit_violations": joint_limit_violations,
                    "loop_delta_deg": loop_delta_deg,
                    "grade": grade,
                    "suggestions": suggestions,
                }
            )

        for tr, m in orig_mute:
            tr.mute = m

    with open(report_json, "w", encoding="utf-8") as f:
        json.dump(
            {
                "ok": True,
                "glb_path": os.path.abspath(glb_path),
                "has_armature": arm is not None,
                "bone_count": len(bones),
                "bones": bones,
                "humanoid_matched_count": len(matched_humanoid),
                "humanoid_coverage_pct": coverage_pct,
                "g7_max_influences": max_inf,
                "g7_non_normalized_verts": non_norm,
                "clip_count": len(scorecards),
                "clips": scorecards,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def inspect_rig_and_motions(glb_path: str) -> dict[str, Any]:
    """Return full skeleton hierarchy, Humanoid coverage, G7 stats & per-clip Motion QA Scorecards."""
    if not os.path.isfile(glb_path):
        raise FileNotFoundError(f"GLB not found: {glb_path}")
    if not os.path.isfile(DEFAULT_BLENDER):
        raise FileNotFoundError(f"Blender binary not found: {DEFAULT_BLENDER}")

    with tempfile.TemporaryDirectory(prefix="rig_qa_") as tmp:
        rep_json = os.path.join(tmp, "report.json")
        cmd = [
            DEFAULT_BLENDER,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            os.path.realpath(__file__),
            "--",
            "--_worker-inspect",
            "--input",
            os.path.abspath(glb_path),
            "--report",
            rep_json,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not os.path.isfile(rep_json):
            raise RuntimeError(f"Rig/Motion inspect failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
        with open(rep_json, "r", encoding="utf-8") as f:
            return json.load(f)


def _blender_edit_motion_worker(
    glb_path: str,
    out_glb: str,
    clip_name: str,
    speed_scale: float,
    arm_spread_deg: float,
    mirror_lr: bool,
) -> None:
    import bpy  # type: ignore

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb_path)

    arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    if arm is None:
        raise RuntimeError(f"No Armature found in {glb_path}")

    spread_rad = math.radians(float(arm_spread_deg))
    scale_x = 1.0 / max(0.1, float(speed_scale))

    for act in bpy.data.actions:
        if clip_name and clip_name.lower() not in act.name.lower():
            continue
        for fcu in act.fcurves:
            if abs(scale_x - 1.0) > 1e-4:
                for kp in fcu.keyframe_points:
                    kp.co.x *= scale_x
                    kp.handle_left.x *= scale_x
                    kp.handle_right.x *= scale_x
            if abs(spread_rad) > 1e-4 and "UpperArm" in fcu.data_path and "rotation_euler" in fcu.data_path and fcu.array_index == 2:
                sign = 1.0 if "Left" in fcu.data_path else -1.0
                for kp in fcu.keyframe_points:
                    kp.co.y += sign * spread_rad
            if mirror_lr:
                if "Left" in fcu.data_path:
                    fcu.data_path = fcu.data_path.replace("Left", "__TMP_RIGHT__")
                elif "Right" in fcu.data_path:
                    fcu.data_path = fcu.data_path.replace("Right", "Left")
                fcu.data_path = fcu.data_path.replace("__TMP_RIGHT__", "Right")
            fcu.update()

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_tangents=True,
        export_skins=True,
        export_animations=True,
        export_nla_strips=True,
        export_morph=True,
        export_draco_mesh_compression_enable=False,
    )


def edit_or_add_motion(
    glb_path: str,
    out_glb: str,
    *,
    asset_id: str = "hero",
    motion_prompt: str = "",
    clip_name: str = "",
    motion_source: str = "",
    speed_scale: float = 1.0,
    arm_spread_deg: float = 0.0,
    mirror_lr: bool = False,
    clean_foot_sliding: bool = True,
    loop_blend_frames: int = 6,
    render_video: bool = True,
) -> dict[str, Any]:
    """Iteratively add or edit character motion with before/after Motion QA Scorecards."""
    if not os.path.isfile(glb_path):
        raise FileNotFoundError(f"GLB not found: {glb_path}")

    before_qa = inspect_rig_and_motions(glb_path)
    working_glb = os.path.abspath(glb_path)

    with tempfile.TemporaryDirectory(prefix="motion_edit_") as tmp:
        # Optional: generate new motion from prompt or merge external motion_source
        if motion_prompt and motion_prompt.strip():
            from src.asset_factory.generators.motion_adapter import generate_and_retarget_motion

            gen_out = os.path.join(tmp, "generated_motion.glb")
            gres = generate_and_retarget_motion(
                asset_id=asset_id,
                char_glb=working_glb,
                motion_prompt=motion_prompt.strip(),
                out_glb=gen_out,
                name=clip_name or "edited_clip",
                retarget=True,
            )
            if gres.get("ok") and os.path.isfile(gen_out):
                working_glb = gen_out
        elif motion_source and os.path.isfile(motion_source):
            from src.asset_factory.motion_retarget import retarget_motion

            m_out = os.path.join(tmp, "merged_src.glb")
            cname = clip_name or os.path.splitext(os.path.basename(motion_source))[0]
            retarget_motion(
                input_path=working_glb,
                out_glb=m_out,
                make_loop=True,
                loop_frames=int(loop_blend_frames),
                merge_clips=[f"{cname}:{os.path.abspath(motion_source)}"],
                clean_foot_sliding=clean_foot_sliding,
            )
            if os.path.isfile(m_out):
                working_glb = m_out

        # Apply procedural limb / speed / mirror edits
        edited_tmp = os.path.join(tmp, "edited.glb")
        if abs(speed_scale - 1.0) > 1e-4 or abs(arm_spread_deg) > 1e-4 or mirror_lr:
            cmd = [
                DEFAULT_BLENDER,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                os.path.realpath(__file__),
                "--",
                "--_worker-edit",
                "--input",
                working_glb,
                "--out",
                edited_tmp,
                "--clip-name",
                clip_name,
                "--speed-scale",
                str(float(speed_scale)),
                "--arm-spread",
                str(float(arm_spread_deg)),
            ]
            if mirror_lr:
                cmd.append("--mirror-lr")
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            if proc.returncode != 0 or not os.path.isfile(edited_tmp):
                raise RuntimeError(f"Motion edit failed rc={proc.returncode}: {(proc.stderr or proc.stdout)[-800:]}")
            working_glb = edited_tmp

        if clean_foot_sliding:
            from src.asset_factory.motion_retarget import retarget_motion

            ik_out = os.path.join(tmp, "ik_cleaned.glb")
            retarget_motion(
                input_path=working_glb,
                out_glb=ik_out,
                make_loop=True,
                loop_frames=int(loop_blend_frames),
                clean_foot_sliding=True,
            )
            if os.path.isfile(ik_out):
                working_glb = ik_out

        os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
        shutil.copy2(working_glb, out_glb)

    preview_mp4 = os.path.join(os.path.dirname(os.path.abspath(out_glb)), "preview.mp4")
    if render_video:
        try:
            from src.asset_factory.preview_video import render_preview_video

            render_preview_video(out_glb, preview_mp4)
        except Exception:
            preview_mp4 = ""

    after_qa = inspect_rig_and_motions(out_glb)
    return {
        "ok": True,
        "out_glb": os.path.abspath(out_glb),
        "preview_mp4": preview_mp4 if (preview_mp4 and os.path.isfile(preview_mp4)) else None,
        "edits": {
            "speed_scale": speed_scale,
            "arm_spread_deg": arm_spread_deg,
            "mirror_lr": mirror_lr,
            "clean_foot_sliding": clean_foot_sliding,
            "loop_blend_frames": loop_blend_frames,
        },
        "before": before_qa,
        "after": after_qa,
    }


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv
        argv = raw[raw.index("--") + 1 :] if "--" in raw else raw[1:]

    ap = argparse.ArgumentParser(description="Iterative Rig & Motion Evaluation Studio")
    ap.add_argument("--_worker-inspect", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--_worker-edit", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--report", default="")
    ap.add_argument("--clip-name", default="")
    ap.add_argument("--speed-scale", type=float, default=1.0)
    ap.add_argument("--arm-spread", type=float, default=0.0)
    ap.add_argument("--mirror-lr", action="store_true")
    args = ap.parse_args(argv)

    if args._worker_inspect:
        _blender_inspect_worker(args.input, args.report)
        return 0
    if args._worker_edit:
        _blender_edit_motion_worker(args.input, args.out, args.clip_name, args.speed_scale, args.arm_spread, args.mirror_lr)
        return 0

    if args.out:
        res = edit_or_add_motion(
            args.input,
            args.out,
            clip_name=args.clip_name,
            speed_scale=args.speed_scale,
            arm_spread_deg=args.arm_spread,
            mirror_lr=args.mirror_lr,
        )
    else:
        res = inspect_rig_and_motions(args.input)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
