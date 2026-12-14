#!/usr/bin/env python3
"""Parity tests for 4-view reference uploads, flexible categories, RAG search,
and live Spellcast3D sidecar status across Web App & Discord Bot.
"""
from __future__ import annotations

import io
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from src.asset_factory.manifest import (
    CATEGORY_PRESETS,
    create_manifest,
    resolve_category_and_type,
)
from src.asset_factory.spellcast_bridge import list_spellcast_exports
from src.discord_bot.handlers import handle_gen3d, handle_search, handle_spellcast
from src.web_app.server import create_app


class TestParityFeatures(unittest.TestCase):
    def test_flexible_category_resolution(self) -> None:
        self.assertIn("character", CATEGORY_PRESETS)
        self.assertIn("environment", CATEGORY_PRESETS)
        self.assertIn("custom", CATEGORY_PRESETS)
        self.assertEqual(resolve_category_and_type("character"), ("hero", "character"))
        self.assertEqual(resolve_category_and_type("npc"), ("hero", "npc"))
        self.assertEqual(resolve_category_and_type("environment"), ("modular", "environment"))
        self.assertEqual(resolve_category_and_type("weapon"), ("prop", "weapon"))
        self.assertEqual(resolve_category_and_type("custom", "sci-fi drone"), ("prop", "sci-fi drone"))

        manifest = create_manifest("drone_01", "custom", asset_type="sci-fi drone", profile="personal_unrestricted")
        self.assertEqual(manifest["category"], "prop")
        self.assertEqual(manifest["asset_type"], "sci-fi drone")

    def test_spellcast_exports_includes_live_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = list_spellcast_exports(export_dir=tmp)
            self.assertIn("sidecar_online", res)
            self.assertIn("sidecar_url", res)
            self.assertIn("sidecar_status", res)
            self.assertIsInstance(res["sidecar_online"], bool)

    def test_web_app_4view_upload_and_flexible_category(self) -> None:
        app = create_app()
        client = TestClient(app)

        health = client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        hdata = health.json()
        self.assertIn("category_presets", hdata)
        self.assertIn("spellcast_sidecar", hdata)
        self.assertIn("character", hdata["category_presets"])

        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        resp = client.post(
            "/api/jobs",
            data={
                "asset_id": "parity_4view_test",
                "prompt": "stylized warrior character",
                "category": "character",
                "profile": "personal_unrestricted",
                "dry_run_gen": "true",
                "mock_vlm": "true",
            },
            files={
                "ref_front": ("front.png", io.BytesIO(fake_png), "image/png"),
                "ref_back": ("back.png", io.BytesIO(fake_png), "image/png"),
                "ref_left": ("left.png", io.BytesIO(fake_png), "image/png"),
                "ref_right": ("right.png", io.BytesIO(fake_png), "image/png"),
            },
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        body = resp.json()
        self.assertEqual(body["category"], "hero")
        self.assertEqual(body.get("asset_type"), "character")
        self.assertEqual(body.get("reference_views"), ["front", "back", "left", "right"])

        # Clean up dry-run staging dir inside default artifacts root
        st_dir = body.get("staging_dir")
        if st_dir and os.path.isdir(st_dir):
            import shutil
            shutil.rmtree(st_dir, ignore_errors=True)

    def test_web_app_rag_search_endpoint(self) -> None:
        app = create_app()
        client = TestClient(app)
        resp = client.get("/api/rag/search", params={"q": "treasure chest", "max_tris": 5000})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertIn("hits", data)
        ids = [r["asset_id"] for r in data["hits"]]
        self.assertIn("iron_chest_smoke", ids)
        self.assertNotIn("iron_chest_partcrafter", ids)

    def test_discord_handlers_parity_search_4view_and_custom(self) -> None:
        allowed = frozenset({123456})
        # Unauthorized check
        deny = handle_search(user_id=999, query="chest", allowed_ids=allowed)
        self.assertFalse(deny["ok"])
        self.assertFalse(deny["authorized"])

        # Authorized RAG search
        sr = handle_search(user_id=123456, query="treasure chest", max_tris=5000, allowed_ids=allowed)
        self.assertTrue(sr["ok"], sr)
        ids = [r["asset_id"] for r in sr["hits"]]
        self.assertIn("iron_chest_smoke", ids)

        # Authorized custom category + 4-view refs
        with tempfile.TemporaryDirectory() as tmp:
            refs = []
            for name in ("front.png", "back.png", "left.png", "right.png"):
                p = os.path.join(tmp, name)
                with open(p, "wb") as f:
                    f.write(b"png")
                refs.append(p)
            gr = handle_gen3d(
                user_id=123456,
                allowed_ids=allowed,
                asset_id="bot_parity_custom",
                prompt="sci-fi hover bike",
                category="custom",
                custom_type="hover_bike",
                reference_images=refs,
                dry_run_gen=True,
                mock_vlm=True,
                artifacts_root=tmp,
                auto_run=False,
            )
            self.assertTrue(gr["ok"], gr)
            self.assertEqual(gr["category"], "prop")
            self.assertEqual(gr["asset_type"], "hover_bike")
            self.assertEqual(gr["reference_count"], 4)

        sc = handle_spellcast(user_id=123456, allowed_ids=allowed)
        self.assertTrue(sc["ok"])
        self.assertIn("sidecar_online", sc)


if __name__ == "__main__":
    unittest.main()
