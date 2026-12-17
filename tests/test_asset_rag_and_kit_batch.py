#!/usr/bin/env python3
"""Tests for P3-1: 3D Asset Multimodal RAG (LanceDB) & Stage-wise Batch Theme Kit Pipeline."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.asset_rag import index_published_assets, search_3d_assets
from src.asset_factory.kit_generator import expand_theme_to_kit_manifest, run_theme_kit_batch
from src.discord_bot.handlers import handle_gen_kit
from src.mcp_servers import create_server
from src.web_app import server as web_server


class TestAssetRagAndKitBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="p3_1_test_")
        cls.idx_res = index_published_assets()

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_lancedb_indexes_real_assets_and_filters_accurately(self) -> None:
        self.assertTrue(self.idx_res["ok"])
        self.assertEqual(self.idx_res["backend"], "lancedb")
        ids = set(self.idx_res["asset_ids"])
        for req in ("iron_chest_smoke", "iron_chest_partcrafter", "stone_wall_arch", "hero_m12d_upgraded", "spellcast_relay_smoke"):
            self.assertIn(req, ids)

        # Structured filter: max_tris=5000 must return iron_chest_smoke and exclude 1M-face partcrafter
        r_chest = search_3d_assets("treasure chest", max_tris=5000, min_score=0.5)
        self.assertTrue(r_chest["ok"])
        self.assertEqual(r_chest["backend"], "lancedb")
        hit_ids = [h["asset_id"] for h in r_chest["hits"]]
        self.assertIn("iron_chest_smoke", hit_ids)
        self.assertNotIn("iron_chest_partcrafter", hit_ids)

        # Structured filter: rigged_only=True must include hero_m12d_upgraded
        r_hero = search_3d_assets("character hero", rigged_only=True, min_score=0.5, top_k=20)
        self.assertTrue(r_hero["ok"])
        self.assertIn("hero_m12d_upgraded", [h["asset_id"] for h in r_hero["hits"]])
        self.assertTrue(r_hero["reuse_recommended"])

    def test_kit_generator_stage_wise_dry_run_and_real_batch(self) -> None:
        km = expand_theme_to_kit_manifest("medieval dungeon", kit_name="dungeon_dry")
        self.assertEqual(len(km["items"]), 3)
        self.assertLessEqual(km["max_concurrent_heavy_stages"], 2)
        rep = run_theme_kit_batch(km, dry_run=True, mock_vlm=True, artifacts_root=os.path.join(self.tmp, "artifacts"))
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["item_count"], 3)
        self.assertLessEqual(rep["max_concurrent_heavy_stages"], 2)
        self.assertTrue(os.path.isfile(rep["manifest_path"]))

    def test_mcp_and_discord_and_web_api_kit_wiring(self) -> None:
        self.assertIn("search_3d_assets", create_server.TOOL_REGISTRY)
        self.assertIn("submit_theme_kit", create_server.TOOL_REGISTRY)

        res_mcp = create_server.search_3d_assets("treasure chest", max_tris=5000, min_score=0.5)
        self.assertTrue(res_mcp["ok"])
        self.assertIn("iron_chest_smoke", [h["asset_id"] for h in res_mcp["hits"]])

        res_dc = handle_gen_kit(
            user_id=12345,
            allowed_ids=frozenset({12345}),
            theme="sci-fi lab",
            dry_run=True,
            artifacts_root=os.path.join(self.tmp, "dc_artifacts"),
        )
        self.assertTrue(res_dc["ok"])
        self.assertEqual(res_dc["item_count"], 3)

        app = web_server.create_app()
        client = TestClient(app)
        rw = client.post("/api/kits", json={"theme": "ruins pack", "dry_run": True})
        self.assertEqual(rw.status_code, 202)
        self.assertTrue(rw.json()["ok"])

    def test_zh_synonym_rag_treasure_chest(self) -> None:
        res_zh = create_server.search_3d_assets("寶箱", top_k=3)
        self.assertTrue(res_zh["ok"])
        hits = res_zh.get("hits") or []
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["asset_id"], "iron_chest_smoke")


if __name__ == "__main__":
    unittest.main()
