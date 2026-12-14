#!/usr/bin/env python3
"""Tests for Module M-D: Commercial-grade procedural 3D open-world factory (P3-4B)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from fastapi.testclient import TestClient

from src.discord_bot.handlers import handle_chat_message, handle_gen_world
from src.discord_bot.hermes_bridge import run_cli
from src.mcp_servers import world_server
from src.web_app.server import create_app
from src.world_factory.blender_terrain_gn import (
    _point_in_exclusion_mask,
    apply_hierarchical_flattening,
    generate_poisson_vegetation,
)
from src.world_factory.world_planner import (
    compute_lighting_preset,
    load_metric_registry,
    plan_world_blueprint,
    project_lipschitz_grade,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestWorldFactoryMD(unittest.TestCase):
    def test_metric_registry_and_fog_math(self) -> None:
        reg = load_metric_registry()
        self.assertEqual(reg["scale_tolerance"]["uniform_min"], 0.85)
        self.assertEqual(reg["scale_tolerance"]["uniform_max"], 1.15)
        self.assertGreaterEqual(reg["doorway_and_roads"]["single_door_min_clear_width_m"], 1.25)
        self.assertEqual(reg["navmesh"]["cs"], 0.25)
        self.assertEqual(reg["navmesh"]["tile_size_voxels"], 64)

        lp = compute_lighting_preset({}, visibility_distance_m=400.0)
        self.assertAlmostEqual(lp["godot_exp_density"], 0.009780, places=6)
        self.assertAlmostEqual(lp["threejs_exp2_density"], 0.004945, places=6)
        self.assertEqual(lp["tonemap"], "AgX")

    def test_lipschitz_grade_projection_and_flattening_and_veg_mask(self) -> None:
        pts = [(0.0, 0.0, 0.0), (10.0, 0.0, 5.0), (20.0, 0.0, 1.0), (30.0, 0.0, 8.0)]
        proj, max_g = project_lipschitz_grade(pts, max_grade=0.08, anchor_start_z=0.0)
        self.assertLessEqual(max_g, 0.080000)
        self.assertEqual(len(proj), 4)

        with tempfile.TemporaryDirectory() as tmp:
            bp = plan_world_blueprint("test frost town", world_id="test_md_plan", use_llm=False, worlds_root=tmp)
            for rd in bp["roads"]:
                if rd["road_type"] == "main":
                    self.assertLessEqual(rd["max_observed_grade"], 0.080000)
            self.assertGreaterEqual(len(bp["building_lots"]), 6)

            hf_flat, metrics = apply_hierarchical_flattening(bp)
            self.assertLessEqual(metrics["max_building_corner_height_diff_m"], 0.001)

            trees = generate_poisson_vegetation(bp, hf_flat, min_spacing_m=6.0, max_trees=120)
            self.assertGreater(len(trees), 20)
            for t in trees:
                self.assertFalse(_point_in_exclusion_mask(t["x"], t["y"], bp))
                self.assertTrue(0.85 <= t["scale"] <= 1.15)

    def test_four_surfaces_world_integration(self) -> None:
        # 1. FastMCP world_server tools
        self.assertEqual(
            sorted(world_server.TOOL_REGISTRY.keys()),
            [
                "assemble_world_rag",
                "bake_and_export_world",
                "build_terrain_and_pads",
                "plan_world_blueprint",
                "verify_world_walkthrough",
            ],
        )

        # 2. Web App /api/worlds
        with tempfile.TemporaryDirectory() as tmp:
            import shutil

            client = TestClient(create_app())
            r = client.post("/api/worlds", json={"prompt": "embervale frontier", "world_id": "test_md_api_tmp", "dry_run": True, "use_llm": False})
            self.assertEqual(r.status_code, 202, msg=r.text)
            wid = r.json()["world_id"]
            try:
                r2 = client.get(f"/api/worlds/{wid}")
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.json()["ok"])
            finally:
                shutil.rmtree(os.path.join(REPO_ROOT, "artifacts", "worlds", wid), ignore_errors=True)

            # 3. Discord handler & chat routing
            dres = handle_gen_world(user_id=123, allowed_ids=frozenset({123}), prompt="alpine village", dry_run=True, artifacts_root=tmp)
            self.assertTrue(dres["ok"])
            chat = handle_chat_message(user_id=123, allowed_ids=frozenset({123}), content="生成一座 3D 大世界城鎮", use_llm=False, artifacts_root=tmp)
            self.assertEqual(chat["intent"], "gen_world")
            self.assertTrue(chat["ok"])

        # 4. Hermes CLI parser check
        rc, hres = run_cli(["list"])
        self.assertEqual(rc, 0)
        self.assertTrue(hres["ok"])

    def test_embervale_crossroads_01_w1_to_w6_certificate(self) -> None:
        wdir = os.path.join(REPO_ROOT, "artifacts", "worlds", "embervale_crossroads_01")
        cert_path = os.path.join(wdir, "world_gate_certificate.json")
        if not os.path.isfile(cert_path):
            self.skipTest("embervale_crossroads_01 not built in this environment")
        with open(cert_path, "r", encoding="utf-8") as f:
            cert = json.load(f)
        self.assertTrue(cert["passed"], cert)
        self.assertEqual(len(cert["gates"]), 6)
        for g in cert["gates"]:
            self.assertTrue(g["passed"], g)
        mp4 = cert["w6"]["walkthrough_mp4"]
        self.assertTrue(mp4 and os.path.isfile(mp4) and os.path.getsize(mp4) > 20000)


if __name__ == "__main__":
    unittest.main()
