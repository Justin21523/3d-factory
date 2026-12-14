#!/usr/bin/env python3
"""Integration tests for P2-5C Spellcast3D sidecar export bridge & Web App API."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.web_app import server as web_server

BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")


def _make_clean_prop_glb(out_glb: str) -> None:
    script = f"""
import bpy
from mathutils import Vector
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
obj = bpy.context.active_object
obj.name = "SpellcastCrate"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
min_z = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
obj.location.z -= min_z
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.uv.smart_project(angle_limit=1.15192, island_margin=0.03)
bpy.ops.uv.pack_islands(margin=0.02)
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.export_scene.gltf(filepath={out_glb!r}, export_format="GLB", export_apply=True, export_draco_mesh_compression_enable=False)
"""
    proc = subprocess.run(
        [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"Failed to generate test GLB:\n{proc.stdout}\n{proc.stderr}")


class TestSpellcastBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = tempfile.mkdtemp(prefix="p2_5c_sc_")
        cls.export_dir = os.path.join(cls.tmp_root, "exports")
        os.makedirs(os.path.join(cls.export_dir, "crate_01"), exist_ok=True)
        cls.glb_path = os.path.join(cls.export_dir, "crate_01", "crate.glb")
        _make_clean_prop_glb(cls.glb_path)

        cls.orig_export_env = os.environ.get("SPELLCAST3D_EXPORT_DIR")
        os.environ["SPELLCAST3D_EXPORT_DIR"] = cls.export_dir

        cls.orig_artifacts = web_server.ARTIFACTS_ROOT
        cls.orig_uploads = web_server.UPLOADS_DIR
        cls.orig_exports = web_server.EXPORTS_DIR
        web_server.ARTIFACTS_ROOT = os.path.join(cls.tmp_root, "artifacts")
        web_server.UPLOADS_DIR = os.path.join(web_server.ARTIFACTS_ROOT, "uploads")
        web_server.EXPORTS_DIR = os.path.join(web_server.ARTIFACTS_ROOT, "exports")
        os.makedirs(web_server.ARTIFACTS_ROOT, exist_ok=True)
        cls.client = TestClient(web_server.create_app())

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.orig_export_env is None:
            os.environ.pop("SPELLCAST3D_EXPORT_DIR", None)
        else:
            os.environ["SPELLCAST3D_EXPORT_DIR"] = cls.orig_export_env
        web_server.ARTIFACTS_ROOT = cls.orig_artifacts
        web_server.UPLOADS_DIR = cls.orig_uploads
        web_server.EXPORTS_DIR = cls.orig_exports
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_setup_script_dry_run_exit_zero(self) -> None:
        script = os.path.join(REPO_ROOT, "scripts", "setup_spellcast3d_sidecar.sh")
        proc = subprocess.run([script, "--dry-run"], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("[DRY-RUN]", proc.stdout)

    def test_list_exports_and_path_traversal_blocked(self) -> None:
        r = self.client.get("/api/spellcast/exports")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["sidecar_available"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["files"][0]["rel_path"], "crate_01/crate.glb")

        bad = self.client.post("/api/spellcast/import", json={"rel_path": "../../etc/passwd", "sync": True})
        self.assertEqual(bad.status_code, 403)

    def test_import_relay_staging_to_published(self) -> None:
        r = self.client.post(
            "/api/spellcast/import",
            json={
                "rel_path": "crate_01/crate.glb",
                "asset_id": "sc_crate",
                "category": "prop",
                "profile": "personal_unrestricted",
                "target_tris": 128,
                "tex_size": 256,
                "mock_vlm": True,
                "sync": True,
            },
        )
        self.assertEqual(r.status_code, 202, msg=r.text)
        state = r.json()
        self.assertEqual(state["status"], "PUBLISHED", msg=state.get("last_error"))
        pub_dir = state["published_dir"]
        self.assertTrue(os.path.isfile(os.path.join(pub_dir, "asset_master.glb")))
        self.assertTrue(os.path.isfile(os.path.join(pub_dir, "tier1_qc_report.json")))

    def test_spellcast_live_report_closure_contract(self) -> None:
        import json

        rep_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "artifacts",
            "verification_v23",
            "spellcast_live_report.json",
        )
        if not os.path.isfile(rep_path):
            self.skipTest("spellcast_live_report.json not generated in this environment")
        with open(rep_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        self.assertTrue(bool(rep.get("export_generated_glb")), rep)
        self.assertEqual(rep.get("relay_status"), "PUBLISHED", rep)


if __name__ == "__main__":
    unittest.main()
