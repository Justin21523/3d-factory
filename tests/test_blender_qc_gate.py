#!/usr/bin/env python3
"""Real headless Blender 4.5 integration tests for Tier-1 deterministic QC Gate.

Generates real .glb fixtures in /tmp/qc_test/ via Blender 4.5 LTS and verifies
qc_cli.py + blender_qc_gate.py end-to-end, then cleans up /tmp/qc_test/.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
QC_CLI = os.path.join(REPO_ROOT, "src", "asset_factory", "qc_cli.py")
BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
TEST_DIR = "/tmp/qc_test"

GEN_FIXTURES_SCRIPT = r"""
import bpy, bmesh, os, sys

out_dir = sys.argv[sys.argv.index("--") + 1]
os.makedirs(out_dir, exist_ok=True)

# 1. good_prop.glb: closed manifold 1m cube, applied scale, grounded at min_z == 0, valid UV + packed 64x64 POT texture
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
obj = bpy.context.active_object
obj.name = "GoodProp"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

mat = bpy.data.materials.new(name="GoodPropMat")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
tex_node = mat.node_tree.nodes.new("ShaderNodeTexImage")
img = bpy.data.images.new(name="GoodPropTex", width=64, height=64, alpha=False)
img.pixels = [0.2, 0.6, 0.8, 1.0] * (64 * 64)
img.pack()
tex_node.image = img
mat.node_tree.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
obj.data.materials.append(mat)

good_path = os.path.join(out_dir, "good_prop.glb")
bpy.ops.export_scene.gltf(filepath=good_path, export_format="GLB")

# 2. bad_prop.glb: open non-manifold hole (1 face deleted), floating at min_z == 1.5, plus isolated loose vertex
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 2.0))
bad_obj = bpy.context.active_object
bad_obj.name = "BadProp"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

bm = bmesh.new()
bm.from_mesh(bad_obj.data)
bm.faces.ensure_lookup_table()
bm.faces.remove(bm.faces[0])
bm.verts.new((3.0, 3.0, 3.0))  # isolated floating vertex
bm.to_mesh(bad_obj.data)
bm.free()
bad_obj.data.update()

bad_path = os.path.join(out_dir, "bad_prop.glb")
bpy.ops.export_scene.gltf(
    filepath=bad_path,
    export_format="GLB",
    use_mesh_vertices=True,
    use_mesh_edges=True,
)
print("FIXTURES_OK", good_path, bad_path)
"""


class TestBlenderQCGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)
        os.makedirs(TEST_DIR, exist_ok=True)
        proc = subprocess.run(
            [
                BLENDER_BIN,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python-expr",
                GEN_FIXTURES_SCRIPT,
                "--",
                TEST_DIR,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0 or "FIXTURES_OK" not in proc.stdout:
            raise RuntimeError(
                f"Failed to generate GLB fixtures (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            )
        cls.good_glb = os.path.join(TEST_DIR, "good_prop.glb")
        cls.bad_glb = os.path.join(TEST_DIR, "bad_prop.glb")

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)

    def test_good_prop_passes(self) -> None:
        report_path = os.path.join(TEST_DIR, "good_report.json")
        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.good_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertTrue(os.path.isfile(report_path))

        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)

        self.assertTrue(rep["passed"])
        self.assertEqual(rep["fail_reasons"], [])
        m = rep["metrics"]
        self.assertEqual(m["total_tris"], 12)
        self.assertEqual(m["non_manifold_edges"], 0)
        self.assertEqual(m["non_manifold_verts"], 0)
        self.assertEqual(m["loose_verts"], 0)
        self.assertEqual(m["loose_edges"], 0)
        self.assertEqual(m["zero_area_faces"], 0)
        self.assertEqual(m["non_finite_verts"], 0)
        self.assertEqual(m["disconnected_shells"], 1)
        self.assertAlmostEqual(m["min_z"], 0.0, places=4)
        self.assertEqual(m["meshes_without_uv"], [])
        self.assertEqual(m["empty_material_slots"], 0)
        self.assertEqual(m["unbound_texture_nodes"], 0)
        self.assertTrue(m["all_textures_pot"])
        self.assertEqual(len(m["textures"]), 1)
        self.assertEqual(m["textures"][0]["width"], 64)
        self.assertEqual(m["textures"][0]["height"], 64)

    def test_bad_prop_fails_with_exact_reasons(self) -> None:
        report_path = os.path.join(TEST_DIR, "bad_report.json")
        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.bad_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 2, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertTrue(os.path.isfile(report_path))

        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)

        self.assertFalse(rep["passed"])
        m = rep["metrics"]
        self.assertGreaterEqual(m["non_manifold_edges"], 4)
        self.assertGreaterEqual(m["loose_verts"], 1)
        self.assertAlmostEqual(m["min_z"], 1.5, places=3)

        reasons_joined = "\n".join(rep["fail_reasons"])
        self.assertIn("non_manifold_edges", reasons_joined)
        self.assertIn("loose_verts", reasons_joined)
        self.assertIn("grounding_out_of_tolerance", reasons_joined)

    def test_config_override_triangle_budget(self) -> None:
        cfg_path = os.path.join(TEST_DIR, "strict_cfg.json")
        report_path = os.path.join(TEST_DIR, "strict_report.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"profiles": {"prop": {"max_tris": 4}}}, f)

        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.good_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
                "--config",
                cfg_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 2)
        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        self.assertFalse(rep["passed"])
        self.assertTrue(any("triangle_budget_exceeded" in r for r in rep["fail_reasons"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
