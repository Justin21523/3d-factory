#!/usr/bin/env python3
"""Real headless Blender 4.5 integration test for blender_exporter.py + blender_qc_gate.py."""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.blender_exporter import export_master_glb
from src.asset_factory.qc_cli import run_qc

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
TEST_DIR = "/tmp/exporter_test"

# Create a floating, unapplied-scale prop + a collider whose suffix is ONLY on mesh data (simulating godot#115869)
GEN_RAW_BLEND = r"""
import bpy, os, sys

out_path = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)

# Visual prop: floating at z=2.0 with unapplied non-uniform scale
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 2.0))
vis = bpy.context.active_object
vis.name = "CrateProp"
vis.scale = (1.2, 0.8, 1.5)

# Collider mesh: suffix accidentally placed ONLY on mesh.name (godot#115869 bug)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 2.0))
col = bpy.context.active_object
col.name = "CrateCollider"
col.data.name = "CrateCollider-colonly"
col.scale = (1.2, 0.8, 1.5)

bpy.ops.wm.save_as_mainfile(filepath=out_path)
print("RAW_BLEND_OK", out_path)
"""


def parse_glb_json(glb_path: str) -> dict:
    with open(glb_path, "rb") as f:
        data = f.read()
    magic, _version, _total_len = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67, "Not a valid GLB file"
    chunk_len, chunk_type = struct.unpack_from("<II", data, 12)
    assert chunk_type == 0x4E4F534A, "First GLB chunk is not JSON"
    return json.loads(data[20 : 20 + chunk_len].decode("utf-8"))


class TestBlenderExporter(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)
        os.makedirs(TEST_DIR, exist_ok=True)
        cls.raw_blend = os.path.join(TEST_DIR, "raw_floating.blend")
        proc = subprocess.run(
            [
                BLENDER_BIN,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python-expr",
                GEN_RAW_BLEND,
                "--",
                cls.raw_blend,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0 or not os.path.isfile(cls.raw_blend):
            raise RuntimeError(f"Failed to create raw .blend: {proc.stdout}\n{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)

    def test_export_master_glb_and_pass_qc_gate(self) -> None:
        master_glb = os.path.join(TEST_DIR, "asset_master.glb")
        res = export_master_glb(self.raw_blend, master_glb, blender_bin=BLENDER_BIN)
        self.assertTrue(os.path.isfile(master_glb))
        self.assertFalse(res["draco_enabled"])

        # Inspect GLB JSON chunk directly:
        # 1. Node name must carry `-colonly` (godot#115869 fix)
        # 2. Must NOT contain KHR_draco_mesh_compression or KHR_mesh_quantization
        gltf = parse_glb_json(master_glb)
        node_names = [n.get("name", "") for n in gltf.get("nodes", [])]
        self.assertTrue(
            any(n.endswith("-colonly") for n in node_names),
            msg=f"Expected node ending with -colonly in {node_names}",
        )
        exts_used = set(gltf.get("extensionsUsed", []))
        self.assertNotIn("KHR_draco_mesh_compression", exts_used)
        self.assertNotIn("KHR_mesh_quantization", exts_used)

        # Feed exported asset_master.glb directly into Tier-1 Blender QC Gate (prop allows 2 shells if collider+mesh; test with config)
        cfg_path = os.path.join(TEST_DIR, "master_cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"profiles": {"prop": {"max_disconnected_shells": 2}}}, f)

        report_path = os.path.join(TEST_DIR, "qc_report.json")
        rc, rep, stdout, stderr = run_qc(master_glb, report_path, profile="prop", config_path=cfg_path)
        self.assertEqual(rc, 0, msg=f"QC failed: {rep}\n{stdout}\n{stderr}")
        assert rep is not None
        self.assertTrue(rep["passed"])
        self.assertAlmostEqual(rep["metrics"]["min_z"], 0.0, places=4)
        self.assertEqual(rep["metrics"]["non_manifold_edges"], 0)
        self.assertEqual(rep["metrics"]["loose_verts"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
