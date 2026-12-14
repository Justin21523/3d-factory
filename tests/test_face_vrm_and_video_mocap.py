#!/usr/bin/env python3
"""Tests for P3-2: 4-View Alignment, Module M-A (ARKit 52 + VRM 1.0), Module M-B (Video Mocap),
and Four-Way Parity (Web App + Discord Bot + FastMCP + Hermes CLI).
"""
from __future__ import annotations

import io
import json
import os
import shutil
import struct
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from src.asset_factory.face_vrm_pipeline import (
    ARKIT_52_BLENDSHAPES,
    _parse_glb_chunks,
    run_face_vrm_pipeline,
)
from src.asset_factory.generators.dispatcher import align_multiview_images, compose_multiview_sheet
from src.asset_factory.generators.video_mocap_adapter import (
    build_mocap_command,
    extract_video_mocap,
    probe_gvhmr_environment,
)
from src.asset_factory.qc_cli import run_qc
from src.discord_bot.handlers import handle_face_vrm, handle_mocap
from src.discord_bot.hermes_bridge import run_cli as hermes_run_cli
from src.mcp_servers import create_server
from src.web_app.server import create_app

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
HERO_MASTER_GLB = os.path.join(REPO_ROOT, "artifacts", "published", "hero", "hero_m12d_upgraded", "asset_master.glb")


class TestFaceVrmAndVideoMocap(unittest.TestCase):
    def test_4view_alignment_and_sheet_composition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("front.png", "back.png", "left.png", "right.png"):
                p = os.path.join(tmp, name)
                Image.new("RGB", (64, 64), (100, 140, 180)).save(p)
                paths.append(p)
            ordered, vmap = align_multiview_images(paths)
            # pixal3d_mv expects [front, left, back]
            self.assertEqual([os.path.basename(x) for x in ordered], ["front.png", "left.png", "back.png"])
            self.assertEqual(set(vmap.keys()), {"front", "back", "left", "right"})

            sheet = compose_multiview_sheet(vmap, os.path.join(tmp, "multiview_sheet.png"))
            self.assertTrue(sheet and os.path.isfile(sheet))
            with Image.open(sheet) as im:
                self.assertEqual(im.size, (1024, 1024))

    def test_real_hero_arkit52_vrm_and_expression_sheet(self) -> None:
        self.assertTrue(os.path.isfile(HERO_MASTER_GLB), f"Missing real hero asset: {HERO_MASTER_GLB}")
        with tempfile.TemporaryDirectory() as tmp:
            res = run_face_vrm_pipeline(HERO_MASTER_GLB, tmp, asset_id="hero_m12d_upgraded")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["injection"]["shape_key_count"], 52)
            self.assertEqual(res["injection"]["nan_count"], 0)
            self.assertEqual(len(ARKIT_52_BLENDSHAPES), 52)

            vrm_path = res["vrm_path"]
            self.assertTrue(os.path.isfile(vrm_path))
            gltf_json, _ = _parse_glb_chunks(vrm_path)
            self.assertIn("VRMC_vrm", gltf_json.get("extensionsUsed", []))
            self.assertIn("VRMC_springBone", gltf_json.get("extensionsUsed", []))
            vrm_ext = gltf_json["extensions"]["VRMC_vrm"]
            self.assertEqual(vrm_ext["specVersion"], "1.0")
            self.assertGreaterEqual(len(vrm_ext["humanoid"]["humanBones"]), 18)
            self.assertIn("happy", vrm_ext["expressions"]["preset"])

            sheet_path = res["expression_sheet_path"]
            self.assertTrue(os.path.isfile(sheet_path))
            with Image.open(sheet_path) as im:
                self.assertEqual(im.size, (1152, 1152))
                extrema = im.convert("L").getextrema()
                self.assertGreater(extrema[1] - extrema[0], 20, "Expression sheet appears blank/flat")

            rc, qc_rep, _, _ = run_qc(res["arkit52_glb"], os.path.join(tmp, "qc.json"), profile="hero")
            self.assertEqual(rc, 0, msg=str(qc_rep.get("fail_reasons") if qc_rep else None))
            g7 = next(g for g in qc_rep["gates"] if g["id"].startswith("G7"))
            self.assertEqual(g7["status"], "PASS")

    def test_video_mocap_gpu_lease_and_offline_nla_merge(self) -> None:
        env = probe_gvhmr_environment()
        self.assertTrue(env["weights_ready"], env)

        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "walk_ref.mp4")
            with open(vid, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypmp42")
            spec = build_mocap_command(asset_id="hero_m12d_upgraded", video_path=vid, out_dir=tmp)
            self.assertIn("gpu-lease", spec["command"][0])
            self.assertIn("BATCH", spec["command"])
            self.assertIn("3d-factory:hero_m12d_upgraded:mocap", spec["command"])

            # Dry-run check
            dry = extract_video_mocap(
                asset_id="hero_m12d_upgraded",
                char_glb=HERO_MASTER_GLB,
                video_path=vid,
                out_glb=os.path.join(tmp, "out.glb"),
                dry_run=True,
            )
            self.assertTrue(dry["ok"])
            self.assertTrue(dry["dry_run"])

            # Offline NLA merge using existing rigged GLB as motion clip fallback
            char_copy = os.path.join(tmp, "hero_copy.glb")
            shutil.copy2(HERO_MASTER_GLB, char_copy)
            merged = extract_video_mocap(
                asset_id="hero_m12d_upgraded",
                char_glb=char_copy,
                video_path=vid,
                out_glb=char_copy,
                clip_name="mocap_walk",
                fallback_motion_glb=HERO_MASTER_GLB,
            )
            self.assertTrue(merged["ok"], merged)
            self.assertTrue(os.path.isfile(char_copy))
            merged_json, _ = _parse_glb_chunks(char_copy)
            anim_names = [a.get("name", "") for a in merged_json.get("animations", [])]
            self.assertTrue(
                any("mocap_walk" in n for n in anim_names),
                f"Expected mocap_walk track in {anim_names}",
            )
            mp4 = merged.get("preview_mp4")
            self.assertTrue(mp4 and os.path.isfile(mp4), f"Expected preview_mp4, got {merged}")
            self.assertGreater(os.path.getsize(mp4), 10_000)

    def test_four_way_parity_web_bot_mcp_hermes(self) -> None:
        # 1. FastMCP registry
        self.assertIn("build_character_vrm", create_server.TOOL_REGISTRY)
        self.assertIn("extract_video_mocap", create_server.TOOL_REGISTRY)

        # 2. Discord Bot whitelist & handlers
        allowed = frozenset({123456})
        self.assertFalse(handle_face_vrm(user_id=999, asset_id="hero_m12d_upgraded", allowed_ids=allowed)["ok"])
        self.assertFalse(
            handle_mocap(user_id=999, asset_id="hero_m12d_upgraded", video_path="/tmp/a.mp4", allowed_ids=allowed)["ok"]
        )

        # 3. Web App /mocap (dry_run)
        app = create_app()
        client = TestClient(app)
        resp = client.post(
            "/api/jobs/hero_m12d_upgraded/mocap",
            data={"clip_name": "test_mocap", "dry_run": "true"},
            files={"video": ("clip.mp4", io.BytesIO(b"\x00\x00\x00\x18ftypmp42"), "video/mp4")},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["ok"])

        # 4. Hermes CLI mocap --dry-run
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tf:
            rc, out = hermes_run_cli(
                ["mocap", "--asset-id", "hero_m12d_upgraded", "--video", tf.name, "--dry-run"]
            )
            self.assertEqual(rc, 0, out)
            self.assertTrue(out["ok"])


if __name__ == "__main__":
    unittest.main()
