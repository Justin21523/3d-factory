#!/usr/bin/env python3
"""Real headless Blender 4.5 integration tests for P2-2: retopo_bake & skinning_harden."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.qc_cli import run_qc
from src.asset_factory.retopo_bake_cli import run_retopo_bake
from src.asset_factory.skinning_harden import harden_skinning

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
TEST_DIR = "/tmp/p2_2_test"

GEN_HIGH_PROP = r"""
import bpy, os, sys

out_path = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
obj = bpy.context.active_object
obj.name = "HighPolyProp"

sub = obj.modifiers.new(name="Subsurf", type="SUBSURF")
sub.levels = 4
sub.render_levels = 4
sub.subdivision_type = "SIMPLE"
bpy.ops.object.modifier_apply(modifier=sub.name)

mat = bpy.data.materials.new(name="HighPropMat")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
bsdf.inputs["Base Color"].default_value = (0.75, 0.35, 0.2, 1.0)
bsdf.inputs["Roughness"].default_value = 0.42
bsdf.inputs["Metallic"].default_value = 0.85
obj.data.materials.append(mat)

bpy.ops.wm.save_as_mainfile(filepath=out_path)
print("HIGH_PROP_OK", len(obj.data.polygons))
"""

GEN_BAD_SKIN = r"""
import bpy, os, sys

out_path = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)

# Create armature with 6 bones including shoulder & hip
bpy.ops.object.armature_add(enter_editmode=True, location=(0.0, 0.0, 0.0))
arm = bpy.context.active_object
arm.name = "TestRig"
eb = arm.data.edit_bones
eb[0].name = "Root"
eb[0].tail = (0.0, 0.0, 0.3)

bone_names = ["Pelvis", "Spine", "LeftShoulder", "RightShoulder", "LeftHip"]
prev = eb[0]
for i, bn in enumerate(bone_names):
    b = eb.new(bn)
    b.head = prev.tail
    b.tail = (0.0, 0.0, 0.3 + (i + 1) * 0.14)
    b.parent = prev
    prev = b
bpy.ops.object.mode_set(mode="OBJECT")

# Create grounded closed cube mesh with UV & material
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
mesh_obj = bpy.context.active_object
mesh_obj.name = "BadSkinnedChar"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

mat = bpy.data.materials.new(name="CharMat")
mat.use_nodes = True
mesh_obj.data.materials.append(mat)

# Bind armature modifier with DQS (use_deform_preserve_volume = True — violates LBS!)
mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
mod.object = arm
mod.use_deform_preserve_volume = True
mesh_obj.parent = arm

# Create 6 vertex groups and assign ALL 6 bones to every vertex summing to 1.45 != 1.0
all_bones = ["Root"] + bone_names
vgs = [mesh_obj.vertex_groups.new(name=bn) for bn in all_bones]
weights = [0.40, 0.35, 0.28, 0.22, 0.15, 0.05]  # sum = 1.45, k = 6
for v in mesh_obj.data.vertices:
    for vg, w in zip(vgs, weights):
        vg.add([v.index], w, "REPLACE")

bpy.ops.wm.save_as_mainfile(filepath=out_path)
fbx_path = os.path.splitext(out_path)[0] + ".fbx"
bpy.ops.export_scene.fbx(filepath=fbx_path, use_selection=False, add_leaf_bones=False)
print("BAD_SKIN_OK", out_path, fbx_path)
"""


class TestRetopoBakeAndSkinning(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)
        os.makedirs(TEST_DIR, exist_ok=True)
        cls.high_prop_blend = os.path.join(TEST_DIR, "high_prop.blend")
        cls.bad_skin_blend = os.path.join(TEST_DIR, "bad_skin.blend")
        cls.bad_skin_fbx = os.path.join(TEST_DIR, "bad_skin.fbx")

        for script, out in ((GEN_HIGH_PROP, cls.high_prop_blend), (GEN_BAD_SKIN, cls.bad_skin_blend)):
            proc = subprocess.run(
                [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script, "--", out],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode != 0 or not os.path.isfile(out):
                raise RuntimeError(f"Fixture generation failed:\n{proc.stdout}\n{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)

    def test_retopo_bake_gpu_dry_run_uses_gpu_lease(self) -> None:
        rc, rep, _out, _err = run_retopo_bake(
            self.high_prop_blend,
            os.path.join(TEST_DIR, "dry_out"),
            profile="prop",
            cpu_fallback=False,
            dry_run=True,
        )
        self.assertEqual(rc, 0)
        assert rep is not None
        self.assertTrue(rep["uses_gpu_lease"])
        self.assertEqual(rep["command"][1:6], ["run", "--class", "BATCH", "--tag", "3d-factory:bake"])

    def test_retopo_bake_prop_cpu_fallback_and_passes_qc_gate(self) -> None:
        out_dir = os.path.join(TEST_DIR, "prop_baked")
        rc, rep, stdout, stderr = run_retopo_bake(
            self.high_prop_blend,
            out_dir,
            profile="prop",
            target_tris=400,
            tex_size=128,
            cpu_fallback=True,
            web_derivative=True,
        )
        self.assertEqual(rc, 0, msg=f"stderr={stderr}\nstdout={stdout}")
        assert rep is not None
        self.assertTrue(rep["ok"])
        self.assertLess(rep["retopo"]["tris_after"], rep["retopo"]["tris_before"])
        self.assertLessEqual(rep["retopo"]["tris_after"], 450)
        self.assertFalse(rep["bake"]["use_denoising"])
        self.assertEqual(rep["bake"]["normal_space"], "TANGENT")

        master_glb = rep["export"]["master_glb"]
        self.assertTrue(os.path.isfile(master_glb))
        for k in ("base_color", "normal", "orm"):
            self.assertTrue(os.path.isfile(rep["bake"]["maps"][k]))

        # Directly validate exported asset_master.glb against P2-1 9-gate Tier-1 QC gate
        qc_report_path = os.path.join(out_dir, "qc_report.json")
        qc_rc, qc_rep, qc_out, qc_err = run_qc(master_glb, qc_report_path, profile="prop", asset_class="master")
        self.assertEqual(qc_rc, 0, msg=f"QC failed: {qc_rep}\n{qc_out}\n{qc_err}")
        assert qc_rep is not None
        self.assertTrue(qc_rep["passed"])

    def test_skinning_harden_fixes_6_bones_and_passes_g7(self) -> None:
        hardened_glb = os.path.join(TEST_DIR, "hardened_char.glb")
        harden_report = os.path.join(TEST_DIR, "skin_report.json")
        rep = harden_skinning(
            self.bad_skin_blend,
            hardened_glb,
            report_path=harden_report,
            blender_bin=BLENDER_BIN,
        )
        self.assertTrue(rep["ok"])
        self.assertTrue(os.path.isfile(hardened_glb))
        m = rep["meshes"][0]
        self.assertEqual(m["use_deform_preserve_volume_after"], [False])
        self.assertEqual(m["before"]["max_influences"], 6)
        self.assertLessEqual(m["after"]["max_influences"], 4)
        self.assertLess(m["after"]["max_abs_sum_error"], 1e-4)
        self.assertEqual(m["after"]["zero_weight_verts"], 0)
        self.assertGreaterEqual(len(m["smoothed_groups"]), 1)

        # Validate hardened.glb through Tier-1 QC Gate (G7 must PASS)
        qc_report_path = os.path.join(TEST_DIR, "skin_qc.json")
        qc_rc, qc_rep, qc_out, qc_err = run_qc(hardened_glb, qc_report_path, profile="hero", asset_class="master")
        assert qc_rep is not None, f"qc missing: {qc_out}\n{qc_err}"
        gates_raw = qc_rep["gates"]
        if isinstance(gates_raw, dict):
            g7 = gates_raw["G7_skin_weight_integrity"]
        else:
            g7 = next(g for g in gates_raw if g.get("id") == "G7_skin_weight_integrity" or g.get("gate") == "G7_skin_weight_integrity")
        self.assertIn(g7.get("status"), ("pass", "PASS"), msg=f"G7 failed: {g7}")
        self.assertLessEqual(qc_rep["metrics"]["skin_max_influences_seen"], 4)
        self.assertLess(qc_rep["metrics"]["skin_max_abs_weight_sum_error"], 1e-4)

    def test_skinning_harden_from_fbx_passes_g7(self) -> None:
        self.assertTrue(os.path.isfile(self.bad_skin_fbx))
        hardened_glb = os.path.join(TEST_DIR, "hardened_from_fbx.glb")
        rep = harden_skinning(
            self.bad_skin_fbx,
            hardened_glb,
            blender_bin=BLENDER_BIN,
        )
        self.assertTrue(rep["ok"])
        m = rep["meshes"][0]
        self.assertEqual(m["use_deform_preserve_volume_after"], [False])
        self.assertLessEqual(m["after"]["max_influences"], 4)
        self.assertLess(m["after"]["max_abs_sum_error"], 1e-4)
        self.assertEqual(m["after"]["zero_weight_verts"], 0)

        qc_report_path = os.path.join(TEST_DIR, "fbx_skin_qc.json")
        _rc, qc_rep, qc_out, qc_err = run_qc(hardened_glb, qc_report_path, profile="hero", asset_class="master")
        assert qc_rep is not None, f"qc missing: {qc_out}\n{qc_err}"
        g7 = next(g for g in qc_rep["gates"] if g.get("id") == "G7_skin_weight_integrity" or g.get("gate") == "G7_skin_weight_integrity")
        self.assertIn(g7.get("status"), ("pass", "PASS"), msg=f"G7 failed: {g7}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
