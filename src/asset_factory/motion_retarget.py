#!/usr/bin/env python3
"""Cross-Engine Headless Motion Retarget & Loop/Root-Motion Post-Processor (P2-4B).

Pure Blender 4.5.17 LTS headless `bpy` implementation (zero paid plugins):
  1. Bone name alignment to Godot 4.7 `SkeletonProfileHumanoid`:
       Root, Hips, Spine, Chest, UpperChest, Neck, Head,
       Left/Right Shoulder, UpperArm, LowerArm, Hand, UpperLeg, LowerLeg, Foot, Toes
     (supports common Mixamo, SkinTokens, and generic camelCase/snake_case names).
  2. Rest-Pose height proportion normalization (`--target-height`, default 1.75m).
  3. Horizontal Root Motion separation from `Hips` -> `Root` bone
     (prevents character drifting outside collision capsule).
  4. `-loop` action tail-to-head SLERP quaternion & linear location blend across `--loop-frames`.

Can be invoked via `python3` (spawns headless Blender) or inside Blender directly.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")

# Mapping from common Mixamo / SkinTokens / generic names (lowercased, stripped of prefixes)
# to Godot 4.7 SkeletonProfileHumanoid canonical bone names.
HUMANOID_BONE_MAP: dict[str, str] = {
    "root": "Root",
    "hips": "Hips",
    "pelvis": "Hips",
    "spine": "Spine",
    "spine1": "Chest",
    "spine_01": "Spine",
    "spine_02": "Chest",
    "chest": "Chest",
    "spine2": "UpperChest",
    "spine_03": "UpperChest",
    "upperchest": "UpperChest",
    "upper_chest": "UpperChest",
    "neck": "Neck",
    "head": "Head",
    "leftshoulder": "LeftShoulder",
    "left_shoulder": "LeftShoulder",
    "clavicle_l": "LeftShoulder",
    "leftarm": "LeftUpperArm",
    "leftupperarm": "LeftUpperArm",
    "left_upper_arm": "LeftUpperArm",
    "upperarm_l": "LeftUpperArm",
    "leftforearm": "LeftLowerArm",
    "leftlowerarm": "LeftLowerArm",
    "left_lower_arm": "LeftLowerArm",
    "lowerarm_l": "LeftLowerArm",
    "lefthand": "LeftHand",
    "left_hand": "LeftHand",
    "hand_l": "LeftHand",
    "rightshoulder": "RightShoulder",
    "right_shoulder": "RightShoulder",
    "clavicle_r": "RightShoulder",
    "rightarm": "RightUpperArm",
    "rightupperarm": "RightUpperArm",
    "right_upper_arm": "RightUpperArm",
    "upperarm_r": "RightUpperArm",
    "rightforearm": "RightLowerArm",
    "rightlowerarm": "RightLowerArm",
    "right_lower_arm": "RightLowerArm",
    "lowerarm_r": "RightLowerArm",
    "righthand": "RightHand",
    "right_hand": "RightHand",
    "hand_r": "RightHand",
    "leftupleg": "LeftUpperLeg",
    "leftupperleg": "LeftUpperLeg",
    "left_upper_leg": "LeftUpperLeg",
    "thigh_l": "LeftUpperLeg",
    "leftleg": "LeftLowerLeg",
    "leftlowerleg": "LeftLowerLeg",
    "left_lower_leg": "LeftLowerLeg",
    "calf_l": "LeftLowerLeg",
    "leftfoot": "LeftFoot",
    "left_foot": "LeftFoot",
    "foot_l": "LeftFoot",
    "lefttoebase": "LeftToes",
    "lefttoes": "LeftToes",
    "left_toes": "LeftToes",
    "ball_l": "LeftToes",
    "rightupleg": "RightUpperLeg",
    "rightupperleg": "RightUpperLeg",
    "right_upper_leg": "RightUpperLeg",
    "thigh_r": "RightUpperLeg",
    "rightleg": "RightLowerLeg",
    "rightlowerleg": "RightLowerLeg",
    "right_lower_leg": "RightLowerLeg",
    "calf_r": "RightLowerLeg",
    "rightfoot": "RightFoot",
    "right_foot": "RightFoot",
    "foot_r": "RightFoot",
    "righttoebase": "RightToes",
    "righttoes": "RightToes",
    "right_toes": "RightToes",
    "ball_r": "RightToes",
}

try:
    import bpy  # type: ignore
    from mathutils import Quaternion, Vector  # type: ignore

    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


def canonical_bone_name(raw_name: str) -> str | None:
    """Return canonical Godot 4.7 SkeletonProfileHumanoid name, or None if no mapping."""
    clean = raw_name.strip()
    if ":" in clean:
        clean = clean.split(":", 1)[1]
    key = clean.lower().replace(" ", "").replace("-", "_")
    if key in HUMANOID_BONE_MAP:
        return HUMANOID_BONE_MAP[key]
    key_no_us = key.replace("_", "")
    return HUMANOID_BONE_MAP.get(key_no_us)


def _blender_import(path: str) -> None:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        raise ValueError(f"Unsupported format '{ext}' for motion_retarget")
    bpy.context.view_layer.update()


def _ensure_root_bone(arm_obj: Any, hips_name: str = "Hips") -> bool:
    """Ensure a `Root` bone exists at world origin and is parent of `Hips`. Returns True if created."""
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    ebones = arm_obj.data.edit_bones
    created = False
    if "Root" not in ebones:
        root = ebones.new("Root")
        root.head = Vector((0.0, 0.0, 0.0))
        root.tail = Vector((0.0, 0.0, 0.25))
        created = True
    else:
        root = ebones["Root"]
    if hips_name in ebones and ebones[hips_name].parent is None and ebones[hips_name].name != "Root":
        ebones[hips_name].parent = root
        ebones[hips_name].use_connect = False
    bpy.ops.object.mode_set(mode="OBJECT")
    return created


def _rename_bones_to_godot_humanoid(arm_obj: Any) -> dict[str, str]:
    renamed: dict[str, str] = {}
    used = {b.name for b in arm_obj.data.bones}
    for bone in list(arm_obj.data.bones):
        target = canonical_bone_name(bone.name)
        if target and target != bone.name and target not in used:
            old = bone.name
            bone.name = target
            used.discard(old)
            used.add(target)
            renamed[old] = target
    return renamed


def _normalize_rest_height(arm_obj: Any, mesh_objs: list[Any], target_height: float) -> float:
    bpy.context.view_layer.update()
    pts = []
    for obj in (mesh_objs or [arm_obj]):
        for corner in obj.bound_box:
            pts.append(obj.matrix_world @ Vector(corner))
    if not pts:
        return 1.0
    min_z = min(p.z for p in pts)
    max_z = max(p.z for p in pts)
    height = max_z - min_z
    if height < 1e-4:
        return 1.0
    scale = float(target_height) / float(height)
    arm_obj.scale = tuple(s * scale for s in arm_obj.scale)
    bpy.context.view_layer.update()
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.context.view_layer.update()
    return round(scale, 6)


def _separate_root_motion(arm_obj: Any, action: Any) -> bool:
    """Transfer horizontal (X, Y) motion from Hips pose bone to Root pose bone (Blender Z-up)."""
    if "Hips" not in arm_obj.pose.bones or "Root" not in arm_obj.pose.bones:
        return False
    f_start = int(round(action.frame_range[0]))
    f_end = int(round(action.frame_range[1]))
    if f_end <= f_start:
        return False

    hips = arm_obj.pose.bones["Hips"]
    root = arm_obj.pose.bones["Root"]
    scene = bpy.context.scene
    scene.frame_set(f_start)
    base_x = float(hips.location.x)
    base_y = float(hips.location.y)

    moved = False
    for frame in range(f_start, f_end + 1):
        scene.frame_set(frame)
        dx = float(hips.location.x) - base_x
        dy = float(hips.location.y) - base_y
        if abs(dx) > 1e-5 or abs(dy) > 1e-5:
            moved = True
        root.location.x = dx
        root.location.y = dy
        root.location.z = 0.0
        root.keyframe_insert(data_path="location", frame=frame)
        hips.location.x = base_x
        hips.location.y = base_y
        hips.keyframe_insert(data_path="location", frame=frame)
    return moved


def _blend_loop_action(arm_obj: Any, action: Any, loop_frames: int) -> bool:
    """Blend tail frames into frame_start using SLERP for quaternions and linear lerp for locations."""
    f_start = int(round(action.frame_range[0]))
    f_end = int(round(action.frame_range[1]))
    total = f_end - f_start
    if total < 2:
        return False
    n = max(1, min(int(loop_frames), total // 2))
    scene = bpy.context.scene

    # Capture start pose snapshot
    scene.frame_set(f_start)
    start_loc = {pb.name: pb.location.copy() for pb in arm_obj.pose.bones}
    start_rot_q = {pb.name: pb.rotation_quaternion.copy() for pb in arm_obj.pose.bones}

    for k in range(1, n + 1):
        frame = f_end - n + k
        t = k / float(n)
        scene.frame_set(frame)
        for pb in arm_obj.pose.bones:
            pb.location = pb.location.lerp(start_loc[pb.name], t)
            pb.keyframe_insert(data_path="location", frame=frame)
            if pb.rotation_mode == "QUATERNION":
                q_cur = pb.rotation_quaternion.normalized()
                q_tgt = start_rot_q[pb.name].normalized()
                if q_cur.dot(q_tgt) < 0.0:
                    q_tgt = Quaternion((-q_tgt.w, -q_tgt.x, -q_tgt.y, -q_tgt.z))
                pb.rotation_quaternion = q_cur.slerp(q_tgt, t)
                pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)

    if not action.name.endswith("-loop"):
        action.name = f"{action.name}-loop"
    return True


def _blender_retarget(
    input_path: str,
    out_glb: str,
    *,
    target_height: float = 1.75,
    separate_root: bool = True,
    make_loop: bool = False,
    loop_frames: int = 6,
) -> dict[str, Any]:
    _blender_import(input_path)
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    if not arms:
        raise RuntimeError(f"No ARMATURE found in {input_path}")
    arm = arms[0]
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]

    renamed = _rename_bones_to_godot_humanoid(arm)
    root_created = _ensure_root_bone(arm, "Hips")
    height_scale = _normalize_rest_height(arm, meshes, target_height) if target_height > 0 else 1.0

    processed_actions: list[dict[str, Any]] = []
    actions = list(bpy.data.actions)
    if arm.animation_data is None and actions:
        arm.animation_data_create()

    for act in actions:
        arm.animation_data.action = act
        root_sep = _separate_root_motion(arm, act) if separate_root else False
        looped = _blend_loop_action(arm, act, loop_frames) if make_loop else False
        processed_actions.append(
            {
                "name": act.name,
                "frame_range": [int(round(act.frame_range[0])), int(round(act.frame_range[1]))],
                "root_motion_separated": root_sep,
                "loop_blended": looped,
            }
        )

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out_glb),
        export_format="GLB",
        export_apply=False,
        export_animations=True,
        export_tangents=True,
        export_draco_mesh_compression_enable=False,
    )

    return {
        "ok": True,
        "out_glb": os.path.abspath(out_glb),
        "renamed_bones": renamed,
        "bones_after": [b.name for b in arm.data.bones],
        "root_bone_created": root_created,
        "height_scale_applied": height_scale,
        "actions": processed_actions,
    }


def retarget_motion(
    input_path: str,
    out_glb: str,
    *,
    target_height: float = 1.75,
    separate_root: bool = True,
    make_loop: bool = False,
    loop_frames: int = 6,
    blender_bin: str = DEFAULT_BLENDER,
    timeout: int = 300,
) -> dict[str, Any]:
    """Run headless Blender 4.5 motion retarget & post-processing."""
    if IN_BLENDER:
        return _blender_retarget(
            input_path,
            out_glb,
            target_height=target_height,
            separate_root=separate_root,
            make_loop=make_loop,
            loop_frames=loop_frames,
        )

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
        os.path.abspath(out_glb),
        "--target-height",
        str(float(target_height)),
        "--loop-frames",
        str(int(loop_frames)),
    ]
    if not separate_root:
        cmd.append("--no-root-motion")
    if make_loop:
        cmd.append("--loop")

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"motion_retarget failed rc={proc.returncode}:\n{proc.stdout}\n{proc.stderr}")
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("RETARGET_OK "):
            return json.loads(line[len("RETARGET_OK ") :])
    return {"ok": True, "out_glb": os.path.abspath(out_glb)}


def main() -> int:
    argv = sys.argv
    if IN_BLENDER:
        argv = argv[argv.index("--") + 1 :] if "--" in argv else []
    else:
        argv = argv[1:]

    ap = argparse.ArgumentParser(description="Godot 4.7 SkeletonProfileHumanoid motion retarget & loop post-processor")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--target-height", type=float, default=1.75)
    ap.add_argument("--no-root-motion", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--loop-frames", type=int, default=6)
    ap.add_argument("--blender", default=DEFAULT_BLENDER)
    args = ap.parse_args(argv)

    if IN_BLENDER:
        res = _blender_retarget(
            args.input,
            args.out,
            target_height=args.target_height,
            separate_root=not args.no_root_motion,
            make_loop=args.loop,
            loop_frames=args.loop_frames,
        )
        print("RETARGET_OK " + json.dumps(res, ensure_ascii=False))
        return 0

    res = retarget_motion(
        args.input,
        args.out,
        target_height=args.target_height,
        separate_root=not args.no_root_motion,
        make_loop=args.loop,
        loop_frames=args.loop_frames,
        blender_bin=args.blender,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
