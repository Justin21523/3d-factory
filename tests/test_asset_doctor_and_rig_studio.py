#!/usr/bin/env python3
"""Tests for P3-4A-Plus: Proactive Asset Doctor, Rig & Motion Studio & Four-Way Parity."""
from __future__ import annotations

import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from src.asset_factory.asset_doctor import auto_repair_asset, diagnose_asset, rescue_difficult_character_rig
from src.asset_factory.qc_cli import run_qc
from src.asset_factory.rig_motion_studio import edit_or_add_motion, inspect_rig_and_motions
from src.discord_bot.handlers import handle_diagnose, handle_repair, handle_rig_qa
from src.discord_bot.hermes_bridge import run_cli as hermes_run_cli
from src.mcp_servers import create_server
from src.web_app.server import create_app

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
HERO_GLB = os.path.join(REPO_ROOT, "artifacts", "published", "hero", "hero_m12d_upgraded", "asset_master.glb")
CHEST_GLB = os.path.join(REPO_ROOT, "artifacts", "published", "prop", "iron_chest_smoke", "asset_master.glb")


class TestAssetDoctorAndRigStudio(unittest.TestCase):
    def test_diagnose_and_auto_repair_pass_qc(self) -> None:
        self.assertTrue(os.path.isfile(CHEST_GLB))
        pub_dir = os.path.dirname(CHEST_GLB)
        diag = diagnose_asset(pub_dir, use_llm=False)
        self.assertTrue(diag["ok"])
        self.assertIn("issues", diag)
        self.assertIn("recommended_actions", diag)

        with tempfile.TemporaryDirectory() as tmp:
            repaired = os.path.join(tmp, "repaired.glb")
            rep = auto_repair_asset(CHEST_GLB, repaired)
            self.assertTrue(rep["ok"])
            rc, qc_rep, _, _ = run_qc(repaired, os.path.join(tmp, "qc.json"), profile="prop")
            self.assertEqual(rc, 0, msg=str(qc_rep.get("fail_reasons") if qc_rep else None))

    def test_rescue_difficult_character_rig_passes_g7(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rescued = os.path.join(tmp, "rescued_hero.glb")
            res = rescue_difficult_character_rig(CHEST_GLB, rescued)
            self.assertTrue(res["ok"])
            self.assertEqual(res["bones"], 22)
            self.assertEqual(res["clips"], ["idle-loop", "walk-loop"])

            rc, qc_rep, _, _ = run_qc(rescued, os.path.join(tmp, "qc.json"), profile="hero")
            self.assertEqual(rc, 0, msg=str(qc_rep.get("fail_reasons") if qc_rep else None))
            g7 = next(g for g in qc_rep["gates"] if g["id"].startswith("G7"))
            self.assertEqual(g7["status"], "PASS")

    def test_rig_motion_studio_inspect_and_edit(self) -> None:
        self.assertTrue(os.path.isfile(HERO_GLB))
        qa = inspect_rig_and_motions(HERO_GLB)
        self.assertTrue(qa["ok"])
        self.assertTrue(qa["has_armature"])
        self.assertGreaterEqual(qa["bone_count"], 22)
        self.assertGreaterEqual(qa["clip_count"], 5)
        for cl in qa["clips"]:
            self.assertIn(cl["grade"], ("PASS", "WARN", "NEEDS_FIX"))

        with tempfile.TemporaryDirectory() as tmp:
            edited = os.path.join(tmp, "edited.glb")
            eres = edit_or_add_motion(
                HERO_GLB,
                edited,
                speed_scale=1.1,
                arm_spread_deg=5.0,
                clean_foot_sliding=True,
                render_video=False,
            )
            self.assertTrue(eres["ok"])
            self.assertGreaterEqual(eres["after"]["clip_count"], 5)

    def test_four_way_parity_doctor_and_studio(self) -> None:
        for tool in ("diagnose_asset", "auto_repair_asset", "inspect_rig_and_motions", "edit_character_motion"):
            self.assertIn(tool, create_server.TOOL_REGISTRY)

        wl = frozenset({123456})
        self.assertFalse(handle_diagnose(user_id=999, asset_id="hero_m12d_upgraded", allowed_ids=wl)["ok"])
        self.assertFalse(handle_repair(user_id=999, asset_id="hero_m12d_upgraded", allowed_ids=wl)["ok"])
        self.assertFalse(handle_rig_qa(user_id=999, asset_id="hero_m12d_upgraded", allowed_ids=wl)["ok"])

        app = create_app()
        client = TestClient(app)
        d = client.get("/api/jobs/hero_m12d_upgraded/diagnose")
        self.assertEqual(d.status_code, 200, d.text)
        self.assertTrue(d.json()["ok"])

        rc, out = hermes_run_cli(["diagnose", "--asset-id", "hero_m12d_upgraded"])
        self.assertEqual(rc, 0, out)
        self.assertTrue(out["ok"])

    def test_preview_video_pixel_std_and_xray_filmstrip(self) -> None:
        from src.asset_factory.preview_video import render_preview_video, render_rig_xray_and_filmstrip

        with tempfile.TemporaryDirectory() as tmp:
            mp4 = os.path.join(tmp, "preview.mp4")
            xray_mp4 = os.path.join(tmp, "rig_xray.mp4")
            film = os.path.join(tmp, "motion_filmstrip.jpg")
            r1 = render_preview_video(HERO_GLB, mp4)
            self.assertTrue(r1["ok"], r1)
            self.assertGreater(r1.get("pixel_std", 0.0), 12.0)

            r2 = render_rig_xray_and_filmstrip(HERO_GLB, xray_mp4, film)
            self.assertTrue(r2["ok"], r2)
            self.assertGreater(r2.get("pixel_std_min", 0.0), 12.0)
            self.assertTrue(os.path.isfile(film))

    def test_robe_sticking_8dim_qa_and_head_local_expr(self) -> None:
        from src.asset_factory.asset_doctor import detect_robe_sticking
        from src.asset_factory.face_vrm_pipeline import render_expression_sheet
        from src.asset_factory.rig_motion_studio import inspect_rig_and_motions

        wiz_glb = os.path.join(REPO_ROOT, "artifacts", "published", "hero", "wizard_v23", "asset_master.glb")
        if os.path.isfile(wiz_glb):
            rs = detect_robe_sticking(wiz_glb)
            self.assertTrue(rs["ok"])
            self.assertIn("webbing_ratio", rs)
            self.assertIn("cross_bleed_ratio", rs)
            self.assertIn("center_wall_ratio", rs)

        qa = inspect_rig_and_motions(HERO_GLB)
        cl = qa["clips"][0]
        for key in (
            "foot_sliding_score",
            "skate_ratio",
            "max_penetration_mm",
            "mean_floating_mm",
            "mean_jerk_m_s3",
            "joint_limit_violations",
            "loop_delta_deg",
            "grade",
        ):
            self.assertIn(key, cl)

        with tempfile.TemporaryDirectory() as tmp:
            expr = os.path.join(tmp, "expr.jpg")
            er = render_expression_sheet(HERO_GLB, expr)
            self.assertTrue(er["ok"], er)
            self.assertTrue(os.path.isfile(expr))

    def test_published_chibifox_advisory_and_hero_expr_non_black(self) -> None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        chibi_dir = os.path.join(root, "artifacts", "published", "hero", "chibifox_v23")
        if os.path.isdir(chibi_dir):
            diag = diagnose_asset(chibi_dir, use_llm=False)
            self.assertTrue(diag.get("healthy"), diag)
            rs = diag.get("robe_sticking") or {}
            if rs.get("sticking_detected"):
                self.assertTrue(rs.get("advisory"), rs)

        hero_expr = os.path.join(root, "artifacts", "published", "hero", "hero_m12d_upgraded", "expression_sheet.jpg")
        if os.path.isfile(hero_expr):
            import numpy as np
            from PIL import Image
            arr = np.asarray(Image.open(hero_expr).convert("RGB"), dtype=np.float32)
            self.assertGreater(float(arr.std()), 12.0)


if __name__ == "__main__":
    unittest.main()
