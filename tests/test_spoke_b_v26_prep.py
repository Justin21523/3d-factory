"""v26 從零大考前的修正回歸測試（架構師審片 4 項＋盤點時發現的發佈 bug）。"""
from __future__ import annotations

import inspect
import json
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _glb_with_animations(path: str, names: list[str]) -> None:
    doc = {"asset": {"version": "2.0"}, "animations": [{"name": n, "channels": [], "samplers": []} for n in names]}
    js = json.dumps(doc).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js)))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)


class HeroMotionDefaultsTest(unittest.TestCase):
    def test_hero_with_rigging_gets_idle_and_walk(self):
        from src.asset_factory.dag_orchestrator import _default_hero_motions

        self.assertEqual(_default_hero_motions("hero", True, None), ["idle breathing", "walk forward"])
        self.assertEqual(_default_hero_motions("hero", True, [" dance "]), ["dance"])
        self.assertEqual(_default_hero_motions("prop", True, None), [])
        self.assertEqual(_default_hero_motions("hero", False, None), [])

    def test_submit_job_applies_motion_and_texture_floor(self):
        from src.asset_factory.dag_orchestrator import submit_asset_job

        with tempfile.TemporaryDirectory() as d:
            st = submit_asset_job(asset_id="unit_hero_x", category="hero", prompt="knight", enable_rigging=True,
                                  tex_size=512, dry_run_gen=True, artifacts_root=d, auto_run=False)
            opts = st["options"] if "options" in st else st.get("opts") or {}
            if not opts:
                opts = next(v for v in st.values() if isinstance(v, dict) and "tex_size" in v)
            self.assertEqual(opts["motion_prompts"], ["idle breathing", "walk forward"])
            self.assertGreaterEqual(opts["tex_size"], 1024)

    def test_glb_animation_names_and_gate_source(self):
        from src.asset_factory.dag_orchestrator import glb_animation_names

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.glb")
            _glb_with_animations(p, ["idle_breathing-loop", "walk_forward-loop"])
            self.assertEqual(glb_animation_names(p), ["idle_breathing-loop", "walk_forward-loop"])
            self.assertEqual(glb_animation_names(os.path.join(d, "missing.glb")), [])
        src = _read("src/asset_factory/dag_orchestrator.py")
        self.assertIn("HERO_NO_ANIMATION", src)
        self.assertIn("generate_and_pack_multi_motion", src)
        self.assertIn("rescue_difficult_character_rig(pre_rig, rescued)", src)

    def test_kit_items_pass_motion_prompts(self):
        self.assertIn('motion_prompts=item.get("motion_prompts")', _read("src/asset_factory/kit_generator.py"))
        self.assertIn('"motion_prompts": ["idle breathing", "walk forward"] if cat == "hero"', _read("scripts/run_spoke_b_timed_acceptance.py"))

    def test_motion_adapter_requires_packed_animations(self):
        src = _read("src/asset_factory/generators/motion_adapter.py")
        self.assertIn('"ok": bool(retarget_rep.get("ok")) and bool(clip_specs) and bool(packed)', src)
        self.assertIn("merge_clips=None", src)  # 不重複合併同一角色檔（_1/_2 重複軌）


class PublishFinalMasterTest(unittest.TestCase):
    def test_final_stage_glb_becomes_asset_master(self):
        from src.asset_factory import dag_orchestrator as dag

        with tempfile.TemporaryDirectory() as d:
            staging = os.path.join(d, "staging", "job1")
            os.makedirs(staging)
            with open(os.path.join(staging, "asset_master.glb"), "wb") as f:
                f.write(b"PRE-REPAIR")
            final = os.path.join(staging, "asset_healed_l2.glb")
            with open(final, "wb") as f:
                f.write(b"FINAL-RIGGED")
            calls = {}
            orig_upd, orig_save = dag.update_manifest_section, dag.save_manifest
            dag.update_manifest_section = lambda m, sec, upd: calls.setdefault(sec, {}).update(upd) or m
            dag.save_manifest = lambda m, p: None
            orig_write = dag._write_job_state
            dag._write_job_state = lambda root, st: None
            try:
                state = {"category": "hero", "asset_id": "h1", "staging_dir": staging}
                pub = dag._move_to_published(d, state, final, {})
            finally:
                dag.update_manifest_section, dag.save_manifest, dag._write_job_state = orig_upd, orig_save, orig_write
            with open(os.path.join(pub, "asset_master.glb"), "rb") as f:
                self.assertEqual(f.read(), b"FINAL-RIGGED")
            with open(os.path.join(pub, "asset_master_prerepair.glb"), "rb") as f:
                self.assertEqual(f.read(), b"PRE-REPAIR")
            self.assertEqual(calls["geometry"]["master_glb"], os.path.join(pub, "asset_master.glb"))


class VegetationClassifierTest(unittest.TestCase):
    """v26 第一次大考：oak 木桶／oak 桌子被當植被 → 生成出盆栽、2 次 OOM、世界缺木桶中止。"""

    def test_wood_species_material_is_not_vegetation(self):
        from src.asset_factory.dag_orchestrator import _should_allow_open_surface
        from src.asset_factory.generators.dispatcher import is_vegetation

        for aid, p in (("steam_brass_oil_drum", "riveted brass and oak steampunk oil drum barrel with copper bands"),
                       ("steam_drafting_gear_table", "sturdy oak engineer drafting table with brass gears"),
                       ("witch_oak_potion_cask", "banded dark oak witch potion cask barrel"),
                       ("forge_weaponsmith_pavilion", "weaponsmith market stall with dark leather canopy"),
                       ("knight_helmet", "steel helmet"), ("rogue_cloak", "dark cloak"), ("street_lamp", "street lamp"),
                       ("coral_white_shell_villa", "white limestone domed Atlantean villa")):
            self.assertFalse(is_vegetation(aid, p), aid)
            self.assertFalse(_should_allow_open_surface(aid, p), aid)

    def test_real_trees_and_open_forms(self):
        from src.asset_factory.dag_orchestrator import _should_allow_open_surface
        from src.asset_factory.generators.dispatcher import is_vegetation

        for aid, p in (("steam_copper_pipe_elm", "autumn bronze-leaf elm tree with thick trunk"),
                       ("witch_autumn_maple_tree", "lush autumn maple tree"),
                       ("coral_tropical_palm_tree", "tall tropical palm tree")):
            self.assertTrue(is_vegetation(aid, p), aid)
            self.assertTrue(_should_allow_open_surface(aid, p), aid)
        self.assertTrue(_should_allow_open_surface("coral_giant_staghorn", "pink staghorn coral reef cluster"))
        self.assertTrue(_should_allow_open_surface("witch_pumpkin_potion_stall", "stall with pumpkins"))

    def test_barrel_has_substitute_with_destructible(self):
        from src.world_factory.world_theme_compiler import ROLE_SUBSTITUTES

        self.assertIn("barrel", ROLE_SUBSTITUTES)
        self.assertIn("generate_destructible_pair(b_src", _read("src/world_factory/world_theme_compiler.py"))


class VegetationAndVramTest(unittest.TestCase):
    def test_vegetation_and_emissive_prompt_boosts(self):
        from src.asset_factory.generators.dispatcher import _build_safe_concept_prompt

        tree = _build_safe_concept_prompt("gnarled autumn maple tree", "prop", "witch_autumn_maple_tree")
        self.assertIn("chunky sculpted foliage clusters", tree)
        self.assertIn("no thin scattered needles", tree)
        lantern = _build_safe_concept_prompt("iron cage lantern with a glowing orange magma ember core", "prop", "forge_magma_lantern")
        self.assertIn("bright saturated orange-yellow", lantern)
        barrel = _build_safe_concept_prompt("wooden barrel", "prop", "barrel")
        self.assertNotIn("foliage", barrel)
        self.assertNotIn("orange-yellow", barrel)

    def test_vegetation_ladder_tries_1024_before_512(self):
        from src.asset_factory.generators import dispatcher as dp

        seen = []

        def gen(engine, seed, tag):
            seen.append((profile["remesh"], profile["cascade"]))
            if len(seen) == 1:
                raise RuntimeError("torch.OutOfMemoryError: CUDA out of memory")

        profile = {"remesh": 768, "cascade": 1}
        res = dp.run_3d_with_fallback(gen, profile, engine="trellis32", seed=1, tag="t", reset=lambda: None, low_vram_first=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["oom"])
        self.assertEqual(seen, [(dp.VEGETATION_REMESH, 1), (dp.VEGETATION_REMESH, 0)])

    def test_vram_tiers_and_retention(self):
        from src.asset_factory import dag_orchestrator as dag
        from src.asset_factory.generators import dispatcher as dp

        self.assertEqual(dp.TRELLIS_UPSAMPLE_RESOLUTION, 1024)
        for k in ("trellis_upsample_1536", "sparse_structure_64^3", "Direct3D-S2", "X-Part", "Puppeteer"):
            self.assertIn(k, dp.VRAM_TIERS["24gb"]["features"])
        self.assertEqual(dag.REPAIR_MIN_FACE_RETENTION, 0.55)

    def test_open_surface_shell_limit(self):
        src = _read("src/asset_factory/blender_qc_gate.py")
        self.assertIn("OPEN_SURFACE_MAX_SHELLS = 8", src)
        self.assertIn('th["max_disconnected_shells"] = max(int(th["max_disconnected_shells"]), OPEN_SURFACE_MAX_SHELLS)', src)


class EmissiveTest(unittest.TestCase):
    def test_intent(self):
        from src.asset_factory.emissive_glow import emissive_intent

        self.assertTrue(emissive_intent("forge_iron_magma_lantern", "lantern with glowing magma core")["warm"])
        self.assertTrue(emissive_intent("coral_glowing_pearl_lantern", "handheld lantern holding a glowing aqua pearl")["any"])
        self.assertTrue(emissive_intent("forge_magma_veined_basalt", "basalt boulder with glowing molten lava cracks")["warm"])
        # 只對光源物件與熔岩類：寫到 glowing 的容器、建物、樹都不套（v26 盤點原本 40+ 件會被套）
        self.assertFalse(emissive_intent("elven_glowing_spore_urn", "bioluminescent spore urn")["any"])
        self.assertFalse(emissive_intent("elven_glow_willow_tree", "willow tree with glowing leaves")["any"])
        self.assertFalse(emissive_intent("oak_barrel", "wooden barrel")["any"])

    def test_inject_on_textured_quad(self):
        import io

        import numpy as np
        from PIL import Image

        from src.asset_factory.emissive_glow import _read_glb, inject_emissive

        # 一個帶 base color 貼圖的四邊形：左半亮橘（應發光）、右半暗灰
        img = np.zeros((64, 64, 3), dtype=np.uint8)
        img[:, :32] = (255, 140, 30)
        img[:, 32:] = (40, 40, 40)
        buf = io.BytesIO()
        Image.fromarray(img).save(buf, format="PNG")
        png = buf.getvalue()
        pos = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=np.float32).tobytes()
        uv = np.array([[0, 1], [1, 1], [1, 0], [0, 0]], dtype=np.float32).tobytes()
        idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.uint16).tobytes() + b"\0\0"
        binb = pos + uv + idx + png
        binb += b"\0" * ((4 - len(binb) % 4) % 4)
        doc = {
            "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binb)}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 48}, {"buffer": 0, "byteOffset": 48, "byteLength": 32},
                            {"buffer": 0, "byteOffset": 80, "byteLength": 12}, {"buffer": 0, "byteOffset": 94, "byteLength": len(png)}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]},
                          {"bufferView": 1, "componentType": 5126, "count": 4, "type": "VEC2"},
                          {"bufferView": 2, "componentType": 5123, "count": 6, "type": "SCALAR"}],
            "images": [{"bufferView": 3, "mimeType": "image/png"}], "textures": [{"source": 0}],
            "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2, "material": 0}]}],
            "nodes": [{"mesh": 0}], "scenes": [{"nodes": [0]}], "scene": 0,
        }
        js = json.dumps(doc).encode()
        js += b" " * ((4 - len(js) % 4) % 4)
        with tempfile.TemporaryDirectory() as d:
            src_p, out_p = os.path.join(d, "in.glb"), os.path.join(d, "out.glb")
            with open(src_p, "wb") as f:
                f.write(struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(binb)))
                f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
                f.write(struct.pack("<II", len(binb), 0x004E4942) + binb)
            rep = inject_emissive(src_p, out_p, asset_id="forge_magma_lantern", prompt="lantern with a glowing magma core")
            self.assertTrue(rep["applied"])
            self.assertGreater(rep["color_mask_ratio"], 0.3)
            out_doc, out_bin = _read_glb(out_p)
            mat = out_doc["materials"][0]
            self.assertIn("emissiveTexture", mat)
            self.assertIn("KHR_materials_emissive_strength", out_doc["extensionsUsed"])
            import trimesh

            self.assertEqual(len(trimesh.load(out_p, force="mesh").faces), 2)

    def test_dag_wires_emissive_and_vlm_note(self):
        src = _read("src/asset_factory/dag_orchestrator.py")
        self.assertIn("inject_emissive(master_glb, emis_glb", src)
        self.assertIn("VLM_EMISSIVE_NOTE", src)


class WorldWaterAndGroundTest(unittest.TestCase):
    def test_water_level_relative_to_pz_and_no_confetti(self):
        src = _read("src/world_factory/navmesh_and_engines.py")
        self.assertIn("pz + Number(wp.y ?? -0.38)", src)
        self.assertNotIn("ctx.fillRect(px, py, 3, 3)", src)
        self.assertIn("function basinMask(", src)
        self.assertIn("renderWaterView()", src)
        self.assertIn("water_ok", _read("src/world_factory/world_qc_runner.py"))

    def test_basin_chooser_avoids_route(self):
        from src.world_factory.world_theme_compiler import _basin_dist, _dist_to_poly, choose_water_basins

        self.assertLess(_basin_dist({"kind": "circle", "x": 0, "z": 0, "r": 5}, 0, 0), 0)
        self.assertAlmostEqual(_basin_dist({"kind": "rect", "x0": 0, "x1": 10, "z0": 0, "z1": 10}, 15, 5), 5.0)
        self.assertAlmostEqual(_dist_to_poly([(0, 0), (10, 0)], 5, 3), 3.0)
        # 路線點落在第一個候選（南側海灣）內 → 改用第二個候選
        basins, tried = choose_water_basins("tiered_harbor_promenade", [(0.0, 60.0, 0.0)])
        self.assertTrue(basins)
        self.assertEqual(len(tried), 1)
        self.assertLess(basins[0]["z1"], 0)

    def test_tree_clearance_uses_canopy(self):
        src = _read("src/world_factory/world_theme_compiler.py")
        self.assertIn("TREE_CAMERA_MARGIN_M", src)
        self.assertIn("_dist_to_poly(route_pts, tx, tz) < tree_route_clear[sp]", src)


class EntryPointUnificationTest(unittest.TestCase):
    """Web App、Discord、Hermes CLI、FastMCP 全部走同一個 DAG 入口（同一套防 OOM／1024／多軌動作）。"""

    def test_all_entry_points_share_dag_submit(self):
        from src.asset_factory import dag_orchestrator as dag
        from src.discord_bot import handlers, hermes_bridge

        self.assertIs(handlers.submit_asset_job, dag.submit_asset_job)
        self.assertIs(hermes_bridge.handle_gen3d, handlers.handle_gen3d)
        self.assertIn("from src.asset_factory.dag_orchestrator import submit_asset_job as _submit_asset_job", _read("src/mcp_servers/create_server.py"))
        self.assertIn("submit_asset_job", _read("src/web_app/server.py"))
        self.assertIn("from src.asset_factory.dag_orchestrator import", _read("src/web_app/server.py"))
        for rel in ("src/web_app/server.py", "src/mcp_servers/create_server.py"):
            self.assertNotIn("tex_size: int = 512", _read(rel))

    def test_single_item_worker_uses_same_vram_ladder(self):
        from src.asset_factory import dag_orchestrator as dag
        from src.asset_factory.generators import dispatcher as dp

        worker = inspect.getsource(dp._run_comfy_worker)
        self.assertIn("install_trellis_vram_profile(ns", worker)
        self.assertIn("run_3d_with_fallback(", worker)
        self.assertEqual(dag.HERO_PIPELINE, "dispatcher")
        self.assertNotIn('mesh_engine="pixal3d"', _read("src/asset_factory/dag_orchestrator.py"))


if __name__ == "__main__":
    unittest.main()
