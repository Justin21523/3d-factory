#!/usr/bin/env python3
"""P3-6-MegaAcceptance verification tests (Phase 0-3 contracts & 5-world certificates)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestMega5WorldAcceptance(unittest.TestCase):
    def test_persistent_batch_lease_and_theme_compiler_contracts(self) -> None:
        from src.asset_factory.generators.dispatcher import batch_generate_3d, batch_generate_concept_2d
        from src.world_factory.world_theme_compiler import WorldThemeSpec, verify_zero_obb_collisions

        with tempfile.TemporaryDirectory() as tmp:
            c2d = batch_generate_concept_2d(
                [{"asset_id": "dry_item", "prompt": "wooden crate", "category": "prop"}],
                work_dir=os.path.join(tmp, "c2d"),
                dry_run=True,
            )
            self.assertTrue(c2d["ok"] and c2d["dry_run"])

            b3d = batch_generate_3d(
                [{"asset_id": "dry_item", "front_rgba": os.path.join(tmp, "fake.png")}],
                work_dir=os.path.join(tmp, "b3d"),
                dry_run=True,
            )
            self.assertTrue(b3d["ok"] and b3d["dry_run"])

            spec = WorldThemeSpec(
                world_id="dry_theme_01",
                theme_name="Dry Theme",
                prompt="test",
                assets={"cottage": "cozy_guild_cottage"},
            )
            self.assertEqual(spec.to_dict()["world_id"], "dry_theme_01")

            scene = {
                "buildings": [{"lot_id": "b1", "center_xy": [0.0, 0.0], "footprint_m": [8.0, 8.0], "yaw_rad": 0.0}],
                "plaza_props": [{"prop_id": "p1", "x": 0.2, "y": 0.2}],
                "npcs": [{"npc_id": "n1", "waypoints": [{"x": 0.1, "y": 0.1}]}],
            }
            obb = verify_zero_obb_collisions(scene, tmp)
            self.assertTrue(obb["ok"])
            self.assertEqual(obb["remaining_collisions"], 0)
            self.assertGreaterEqual(obb["nudged_count"], 1)

    def test_five_rpg_worlds_w1_to_w8_and_mega_ecosystem_report(self) -> None:
        mega_dir = os.path.join(REPO_ROOT, "artifacts", "verification_v24_mega")
        rep_path = os.path.join(mega_dir, "mega_ecosystem_report.json")
        if not os.path.isfile(rep_path):
            self.skipTest("Mega 5-world acceptance report not built in this environment")

        with open(rep_path, "r", encoding="utf-8") as f:
            eco = json.load(f)

        self.assertTrue(eco.get("tool_surfaces_ok"))
        self.assertTrue(eco.get("discord_bot_ok"))
        self.assertTrue(eco.get("webapp_8790_ok"))
        self.assertTrue(eco.get("rag_all_hit"))
        p1 = eco["phase1_summary"]
        self.assertEqual(p1["total_published"], 100)
        self.assertGreaterEqual(p1["rag_indexed_count"], 125)
        self.assertTrue(os.path.isfile(os.path.join(mega_dir, "index.html")))

        worlds = [
            "sakura_shrine_town_01",
            "sunspire_oasis_bazaar_01",
            "frostpeak_viking_harbor_01",
            "neon_cyber_alley_01",
            "crystal_sky_citadel_01",
        ]
        for wid in worlds:
            wdir = os.path.join(REPO_ROOT, "artifacts", "worlds", wid)
            cert_path = os.path.join(wdir, "world_gate_certificate.json")
            self.assertTrue(os.path.isfile(cert_path), f"Missing {cert_path}")
            with open(cert_path, "r", encoding="utf-8") as f:
                cert = json.load(f)
            self.assertTrue(cert["passed"], f"{wid} failed: {cert['gates']}")
            self.assertEqual(len(cert["gates"]), 8)
            for g in cert["gates"]:
                self.assertTrue(g["passed"], f"{wid} {g['id']} failed: {g}")
            w8_det = cert["gates"][-1]["detail"]
            self.assertIn("cam_inside=0", w8_det)
            self.assertIn("span=68.91m", w8_det)
            mp4 = cert["w6"]["walkthrough_mp4"]
            self.assertTrue(mp4 and os.path.isfile(mp4) and os.path.getsize(mp4) > 20000)


if __name__ == "__main__":
    unittest.main()
