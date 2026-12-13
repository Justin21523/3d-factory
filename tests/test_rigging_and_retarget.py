#!/usr/bin/env python3
"""Offline unit tests for P2-4B SkinTokens rigging_adapter & headless motion_retarget."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.generators.dispatcher import build_generation_command
from src.asset_factory.generators.rigging_adapter import build_rigging_command, run_skintokens_rig
from src.asset_factory.motion_retarget import canonical_bone_name, retarget_motion
from src.asset_factory.qc_cli import run_qc

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _make_mixamo_animated_glb(out_glb: str) -> None:
    """Create a real rigged Mixamo-named character mesh with horizontal Hips motion via Blender 4.5."""
    script = f"""
import bpy, mathutils
bpy.ops.wm.read_factory_settings(use_empty=True)

# Simple grounded box humanoid torso
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 1.0))
mesh = bpy.context.active_object
mesh.name = "HeroMesh"
mesh.scale = (0.35, 0.2, 1.0)
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.03)
bpy.ops.uv.pack_islands(margin=0.02)
bpy.ops.object.mode_set(mode="OBJECT")

# Create armature with Mixamo bone names
bpy.ops.object.armature_add(location=(0.0, 0.0, 0.0))
arm = bpy.context.active_object
arm.name = "HeroRig"
bpy.ops.object.mode_set(mode="EDIT")
eb = arm.data.edit_bones
b_hips = eb[0]
b_hips.name = "mixamorig:Hips"
b_hips.head = (0.0, 0.0, 0.9)
b_hips.tail = (0.0, 0.0, 1.15)
b_spine = eb.new("mixamorig:Spine")
b_spine.head = (0.0, 0.0, 1.15)
b_spine.tail = (0.0, 0.0, 1.45)
b_spine.parent = b_hips
b_larm = eb.new("mixamorig:LeftArm")
b_larm.head = (0.2, 0.0, 1.45)
b_larm.tail = (0.5, 0.0, 1.45)
b_larm.parent = b_spine
bpy.ops.object.mode_set(mode="OBJECT")

# Bind mesh to armature with normalized weights (100% Hips)
vg = mesh.vertex_groups.new(name="mixamorig:Hips")
vg.add([v.index for v in mesh.data.vertices], 1.0, "REPLACE")
mod = mesh.modifiers.new(name="Armature", type="ARMATURE")
mod.object = arm
mod.use_deform_preserve_volume = False
mesh.parent = arm

# Add walking action with horizontal Hips displacement (frames 1..20)
arm.animation_data_create()
act = bpy.data.actions.new(name="Walk")
arm.animation_data.action = act
pb_hips = arm.pose.bones["mixamorig:Hips"]
pb_hips.rotation_mode = "QUATERNION"
pb_hips.location = (0.0, 0.0, 0.0)
pb_hips.keyframe_insert(data_path="location", frame=1)
pb_hips.keyframe_insert(data_path="rotation_quaternion", frame=1)
pb_hips.location = (0.0, 1.5, 0.0)
pb_hips.rotation_quaternion = mathutils.Quaternion((0.98, 0.0, 0.0, 0.2)).normalized()
pb_hips.keyframe_insert(data_path="location", frame=20)
pb_hips.keyframe_insert(data_path="rotation_quaternion", frame=20)

bpy.ops.export_scene.gltf(
    filepath={out_glb!r},
    export_format="GLB",
    export_apply=False,
    export_animations=True,
    export_draco_mesh_compression_enable=False,
)
"""
    proc = subprocess.run(
        [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"Failed to create Mixamo test GLB:\n{proc.stdout}\n{proc.stderr}")


class TestRiggingAndRetarget(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_4b_rig_")
        cls.mixamo_glb = os.path.join(cls.tmp_root, "hero_mixamo.glb")
        _make_mixamo_animated_glb(cls.mixamo_glb)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_rigging_adapter_gpu_lease_high_wrapping(self) -> None:
        spec = build_rigging_command(
            asset_id="knight_hero",
            input_glb=self.mixamo_glb,
            out_glb=os.path.join(self.tmp_root, "rigged.glb"),
            work_dir=os.path.join(self.tmp_root, "rig_work"),
        )
        cmd = spec["command"]
        self.assertIn("gpu-lease", os.path.basename(cmd[0]))
        self.assertEqual(cmd[1:4], ["run", "--class", "HIGH"])
        self.assertEqual(spec["gpu_lease_tag"], "3d-factory:knight_hero:rig")

        dry = run_skintokens_rig(
            asset_id="knight_hero",
            input_glb=self.mixamo_glb,
            out_glb=os.path.join(self.tmp_root, "rigged.glb"),
            work_dir=os.path.join(self.tmp_root, "rig_work"),
            dry_run=True,
        )
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertTrue(dry["hardened"])

    def test_partcrafter_commercial_clean_adds_no_paint(self) -> None:
        ref = os.path.join(self.tmp_root, "dummy.png")
        with open(ref, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        spec = build_generation_command(
            asset_id="pc_prop",
            out_glb=os.path.join(self.tmp_root, "pc.glb"),
            work_dir=os.path.join(self.tmp_root, "pc_work"),
            reference_images=[ref],
            mesh_engine="partcrafter",
            profile="commercial_clean",
        )
        self.assertIn("--no-paint", spec["command"])
        self.assertEqual(spec["command"][1:4], ["run", "--class", "BATCH"])

    def test_bone_name_canonical_mapping(self) -> None:
        self.assertEqual(canonical_bone_name("mixamorig:Hips"), "Hips")
        self.assertEqual(canonical_bone_name("mixamorig:LeftArm"), "LeftUpperArm")
        self.assertEqual(canonical_bone_name("mixamorig:RightForeArm"), "RightLowerArm")
        self.assertEqual(canonical_bone_name("thigh_l"), "LeftUpperLeg")
        self.assertEqual(canonical_bone_name("ball_r"), "RightToes")

    def test_motion_retarget_aligns_bones_root_motion_loop_and_passes_g7(self) -> None:
        out_glb = os.path.join(self.tmp_root, "hero_retargeted.glb")
        res = retarget_motion(
            self.mixamo_glb,
            out_glb,
            target_height=1.75,
            separate_root=True,
            make_loop=True,
            loop_frames=5,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(os.path.isfile(out_glb))
        self.assertIn("Root", res["bones_after"])
        self.assertIn("Hips", res["bones_after"])
        self.assertIn("LeftUpperArm", res["bones_after"])
        self.assertTrue(res["actions"])
        self.assertTrue(res["actions"][0]["root_motion_separated"])
        self.assertTrue(res["actions"][0]["loop_blended"])
        self.assertTrue(res["actions"][0]["name"].endswith("-loop"))

        # Verify Tier-1 QC G7 (skin weight integrity) passes on the retargeted GLB
        qc_out = os.path.join(self.tmp_root, "retarget_qc.json")
        _rc, rep, _out, _err = run_qc(out_glb, qc_out, profile="hero", asset_class="master")
        self.assertIsNotNone(rep)
        gates = {g["id"]: g["status"] for g in rep["gates"]}
        self.assertEqual(gates.get("G7_skin_weight_integrity"), "PASS", msg=str(rep.get("fail_reasons")))


if __name__ == "__main__":
    unittest.main()
