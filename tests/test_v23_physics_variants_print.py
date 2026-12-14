#!/usr/bin/env python3
"""Strict real-asset tests for P3-3 (Spoke B v2.3):
  - Module M-C: --rig-type generic QC, articulated joint extras, destructible >= 6 watertight pieces
  - Module M-E: snow PBR variant (QC PASS + pixel diff) & back_socket prop attachment (5 NLA + G7 PASS)
  - Module M-G: anime_npr preset, LOD0 > LOD1 > LOD2 bundle (G5 PASS), 120mm binary STL export
  - Four-way parity: Web App + Discord Bot + FastMCP + Hermes CLI
"""
from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from src.asset_factory.export_presets import apply_npr_toon_preset, build_lod_bundle, export_3d_print
from src.asset_factory.face_vrm_pipeline import _parse_glb_chunks
from src.asset_factory.physics_variants import generate_destructible_pair, tag_articulated_joint
from src.asset_factory.qc_cli import run_qc
from src.asset_factory.variant_and_socket import attach_prop_to_socket, build_material_variant
from src.discord_bot.handlers import handle_export_stl, handle_variant
from src.discord_bot.hermes_bridge import run_cli as hermes_run_cli
from src.mcp_servers import create_server
from src.web_app.server import create_app

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
CHEST_GLB = os.path.join(REPO_ROOT, "artifacts", "published", "prop", "iron_chest_smoke", "asset_master.glb")
HERO_GLB = os.path.join(REPO_ROOT, "artifacts", "published", "hero", "hero_m12d_upgraded", "asset_master.glb")


class TestV23PhysicsVariantsPrint(unittest.TestCase):
    def test_mc_rig_type_generic_and_articulation_and_destructible(self) -> None:
        self.assertTrue(os.path.isfile(CHEST_GLB))
        self.assertTrue(os.path.isfile(HERO_GLB))

        with tempfile.TemporaryDirectory() as tmp:
            # 1. --rig-type generic QC check on rigged hero
            qc_out = os.path.join(tmp, "generic_qc.json")
            rc, rep, _, _ = run_qc(HERO_GLB, qc_out, profile="hero", rig_type="generic")
            self.assertEqual(rc, 0, msg=str(rep.get("fail_reasons") if rep else None))
            self.assertEqual(rep["rig_type"], "generic")
            g7 = next(g for g in rep["gates"] if g["id"].startswith("G7"))
            self.assertEqual(g7["status"], "PASS")

            # 2. Articulated joint metadata -> node.extras + G9 PASS
            art_glb = os.path.join(tmp, "chest_articulated.glb")
            art_res = tag_articulated_joint(
                CHEST_GLB,
                art_glb,
                part_name="auto",
                joint_type="hinge",
                axis="X",
                limits_deg=(0.0, 110.0),
            )
            self.assertTrue(art_res["ok"])
            art_json, _ = _parse_glb_chunks(art_glb)
            node = art_json["nodes"][art_res["node_index"]]
            self.assertEqual(node["extras"]["articulation"]["joint_type"], "hinge")
            self.assertEqual(node["extras"]["articulation"]["limits_deg"], [0.0, 110.0])
            rc_art, rep_art, _, _ = run_qc(art_glb, os.path.join(tmp, "art_qc.json"), profile="prop")
            self.assertEqual(rc_art, 0, msg=str(rep_art.get("fail_reasons") if rep_art else None))

            # 3. Destructible pair on real iron_chest_smoke (>= 6 watertight positive-volume -convcol pieces)
            dest_dir = os.path.join(tmp, "destructible")
            dest = generate_destructible_pair(CHEST_GLB, dest_dir, pieces=8, seed=42)
            self.assertTrue(dest["ok"], dest)
            self.assertGreaterEqual(dest["piece_count"], 6)
            self.assertTrue(os.path.isfile(dest["intact_glb"]))
            self.assertTrue(os.path.isfile(dest["fractured_glb"]))
            for p in dest["pieces"]:
                self.assertIn("-convcol", p["name"])
                self.assertGreater(p["volume_m3"], 0.0)
                self.assertTrue(p["watertight"])
            frac_json, _ = _parse_glb_chunks(dest["fractured_glb"])
            self.assertGreaterEqual(len(frac_json.get("meshes", [])), 6)

    def test_me_snow_variant_and_socket_attachment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Snow variant on real iron_chest_smoke
            snow_glb = os.path.join(tmp, "chest_snow.glb")
            snow_jpg = os.path.join(tmp, "chest_snow.jpg")
            vres = build_material_variant(CHEST_GLB, snow_glb, variant="snow", tex_size=256, compare_jpg=snow_jpg)
            self.assertTrue(vres["ok"], vres)
            self.assertTrue(os.path.isfile(snow_jpg))
            rc_snow, rep_snow, _, _ = run_qc(snow_glb, os.path.join(tmp, "snow_qc.json"), profile="prop")
            self.assertEqual(rc_snow, 0, msg=str(rep_snow.get("fail_reasons") if rep_snow else None))

            # Verify embedded baseColor texture actually differs from original chest
            orig_json, orig_bin = _parse_glb_chunks(CHEST_GLB)
            snow_json, snow_bin = _parse_glb_chunks(snow_glb)

            def _base_color_bytes(gjson: dict, gbin: bytes) -> bytes:
                tex_idx = gjson["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
                img_idx = gjson["textures"][tex_idx]["source"]
                bv = gjson["bufferViews"][gjson["images"][img_idx]["bufferView"]]
                return gbin[bv["byteOffset"] : bv["byteOffset"] + bv["byteLength"]]

            orig_im = Image.open(io.BytesIO(_base_color_bytes(orig_json, orig_bin))).convert("RGB").resize((128, 128))
            snow_im = Image.open(io.BytesIO(_base_color_bytes(snow_json, snow_bin))).convert("RGB").resize((128, 128))
            diff = ImageChops.difference(orig_im, snow_im).getbbox()
            self.assertIsNotNone(diff, "Snow variant texture should differ from original")

            # 2. Attach iron_chest_smoke (scale=0.35) to hero_m12d_upgraded back_socket
            sock_glb = os.path.join(tmp, "hero_with_backpack.glb")
            sres = attach_prop_to_socket(HERO_GLB, CHEST_GLB, sock_glb, socket="back_socket", scale=0.35)
            self.assertTrue(sres["ok"], sres)
            sock_json, _ = _parse_glb_chunks(sock_glb)
            self.assertGreaterEqual(len(sock_json.get("animations", [])), 5)
            node_names = [n.get("name", "") for n in sock_json.get("nodes", [])]
            self.assertTrue(any("socket_back_socket" in n for n in node_names), node_names)

            rc_sock, rep_sock, _, _ = run_qc(sock_glb, os.path.join(tmp, "sock_qc.json"), profile="hero")
            self.assertEqual(rc_sock, 0, msg=str(rep_sock.get("fail_reasons") if rep_sock else None))
            g7 = next(g for g in rep_sock["gates"] if g["id"].startswith("G7"))
            self.assertEqual(g7["status"], "PASS")

    def test_mg_npr_lod_bundle_and_3d_print_stl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. NPR anime preset
            npr_glb = os.path.join(tmp, "chest_npr.glb")
            nres = apply_npr_toon_preset(CHEST_GLB, npr_glb, outline=True)
            self.assertTrue(nres["ok"])
            npr_json, _ = _parse_glb_chunks(npr_glb)
            self.assertEqual(npr_json["asset"]["extras"]["style_profile"], "anime_npr")
            self.assertTrue(nres["outline_meshes"])

            # 2. LOD0 -> LOD1 -> LOD2 bundle
            lod_glb = os.path.join(tmp, "chest_lods.glb")
            lres = build_lod_bundle(CHEST_GLB, lod_glb)
            self.assertTrue(lres["ok"], lres)
            self.assertGreater(lres["lod0_tris"], lres["lod1_tris"])
            self.assertGreater(lres["lod1_tris"], lres["lod2_tris"])
            self.assertGreater(lres["lod2_tris"], 0)

            # 3. 120mm binary STL export
            stl_path = os.path.join(tmp, "chest_120mm.stl")
            stres = export_3d_print(CHEST_GLB, stl_path, target_height_mm=120.0)
            self.assertTrue(stres["ok"], stres)
            self.assertTrue(os.path.isfile(stl_path))
            with open(stl_path, "rb") as f:
                raw = f.read()
            tri_count = struct.unpack("<I", raw[80:84])[0]
            self.assertEqual(tri_count, stres["tri_count"])
            self.assertGreater(tri_count, 100)
            self.assertEqual(len(raw), 84 + 50 * tri_count)

    def test_four_way_parity_and_whitelist(self) -> None:
        for tool in ("create_material_variant", "create_destructible_asset", "attach_socket_prop", "export_3d_print_stl"):
            self.assertIn(tool, create_server.TOOL_REGISTRY)

        allowed = frozenset({123456})
        self.assertFalse(handle_variant(user_id=999, asset_id="iron_chest_smoke", allowed_ids=allowed)["ok"])
        self.assertFalse(handle_export_stl(user_id=999, asset_id="iron_chest_smoke", allowed_ids=allowed)["ok"])

        app = create_app()
        client = TestClient(app)
        r = client.post("/api/jobs/iron_chest_smoke/export_3dprint", json={"height_mm": 120.0})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["ok"])

        rc, out = hermes_run_cli(["export-stl", "--asset-id", "iron_chest_smoke", "--height-mm", "120"])
        self.assertEqual(rc, 0, out)
        self.assertTrue(out["ok"])


if __name__ == "__main__":
    unittest.main()
