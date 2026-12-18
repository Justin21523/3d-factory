"""P3-9 Final Lock：上採樣 OOM 輪廓預判、魔法／冷色發光、HUD 初值、28 個 MCP 工具註冊。"""
from __future__ import annotations

import glob
import io
import json
import os
import struct
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(REPO, rel), "r", encoding="utf-8") as f:
        return f.read()


def _write_rgba(path: str, rgba) -> None:
    from PIL import Image

    Image.fromarray(rgba, "RGBA").save(path)


def _bulky_textured(size: int = 512):
    """胖矮、內部細節多的輪廓（模擬樹冠／晶石）。"""
    import numpy as np

    yy, xx = np.mgrid[0:size, 0:size]
    rgba = np.zeros((size, size, 4), dtype=np.uint8)
    blob = ((xx - size / 2) / (size * 0.42)) ** 2 + ((yy - size / 2) / (size * 0.40)) ** 2 <= 1.0
    stripes = ((xx // 6 + yy // 6) % 2).astype(np.uint8) * 200 + 30
    rgba[..., 0] = stripes
    rgba[..., 1] = 255 - stripes
    rgba[..., 2] = 90
    rgba[..., 3] = np.where(blob, 255, 0)
    return rgba


def _slim_flat(size: int = 512):
    """細長、內部平塗的輪廓（模擬一般樹幹或桿）。"""
    import numpy as np

    rgba = np.zeros((size, size, 4), dtype=np.uint8)
    rgba[40:480, 220:290, :3] = (120, 90, 60)
    rgba[40:480, 220:290, 3] = 255
    return rgba


class UpsamplePrecheckTest(unittest.TestCase):
    def test_bulky_detailed_tree_skips_upsample(self):
        from src.asset_factory.generators import dispatcher as dp

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "concept_rgba.png")
            _write_rgba(p, _bulky_textured())
            res = dp.upsample_precheck("elven_glow_willow_tree", "willow tree", p)
            self.assertTrue(res["in_scope"])
            self.assertTrue(res["skip_upsample"], res)
            for k in ("fill", "aspect", "edge", "compactness", "fragments"):
                self.assertIn(k, res["features"])

    def test_slim_flat_tree_keeps_1024(self):
        from src.asset_factory.generators import dispatcher as dp

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "concept_rgba.png")
            _write_rgba(p, _slim_flat())
            res = dp.upsample_precheck("forge_charred_ironwood_tree", "", p)
            self.assertTrue(res["in_scope"])
            self.assertFalse(res["skip_upsample"])

    def test_out_of_scope_and_missing_file(self):
        from src.asset_factory.generators import dispatcher as dp

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "concept_rgba.png")
            _write_rgba(p, _bulky_textured())
            # 範圍外（桌子、石拱門＝材質字）：照常 1024
            self.assertFalse(dp.upsample_precheck("steam_drafting_gear_table", "oak drafting table", p)["skip_upsample"])
            self.assertFalse(dp.upsample_precheck("witch_gnarled_stone_arch", "stone arch", p)["in_scope"])
        self.assertFalse(dp.upsample_precheck("coal_slag_rock", "", "/nonexistent.png")["skip_upsample"])

    def test_rock_nouns_word_level(self):
        from src.asset_factory.vegetation import is_rock_like

        self.assertTrue(is_rock_like("elven_luminous_crystal_rock"))
        self.assertTrue(is_rock_like("forge_magma_veined_basalt"))
        self.assertFalse(is_rock_like("forge_obsidian_dragon_chest"))
        self.assertFalse(is_rock_like("steam_rocket_launcher"))  # rock⊂rocket 不算
        self.assertFalse(is_rock_like("witch_gnarled_stone_arch"))

    @unittest.skipUnless(glob.glob(os.path.join(REPO, "artifacts/kits/*_v26b_kit/concepts_2d/forge_ember_ash_tree_v26b/concept_rgba.png")),
                         "需要 v26b 調參集概念圖")
    def test_v26b_tuning_set_regression(self):
        """調參集：v26b 6 件 OOM 資產全命中；正常 1024 通過的鐵木樹、玄武岩不命中。"""
        from src.asset_factory.generators import dispatcher as dp

        def check(aid: str) -> bool:
            p = glob.glob(os.path.join(REPO, f"artifacts/kits/*_v26b_kit/concepts_2d/{aid}/concept_rgba.png"))[0]
            return dp.upsample_precheck(aid, "", p)["skip_upsample"]

        for aid in ("elven_glow_willow_tree_v26b", "elven_luminous_crystal_rock_v26b", "forge_ember_ash_tree_v26b",
                    "coral_giant_staghorn_tree_v26b", "witch_gnarled_birch_tree_v26b", "witch_carved_moss_pumpkin_rock_v26b"):
            self.assertTrue(check(aid), aid)
        for aid in ("forge_charred_ironwood_tree_v26b", "forge_magma_veined_basalt_v26b", "steam_coal_slag_rock_v26b",
                    "coral_tropical_palm_tree_v26b"):
            self.assertFalse(check(aid), aid)

    def test_skip_upsample_ladder_never_uses_cascade(self):
        from src.asset_factory.generators import dispatcher as dp

        seen = []
        profile = {"remesh": 768, "cascade": 1}

        def gen(engine, seed, tag):
            seen.append((profile["remesh"], profile["cascade"], seed))
            if len(seen) == 1:
                raise RuntimeError("IndexError: empty mesh")

        res = dp.run_3d_with_fallback(gen, profile, engine="trellis32", seed=5, tag="t", reset=lambda: None,
                                      low_vram_first=True, skip_upsample=True)
        self.assertTrue(res["ok"])
        self.assertFalse(res["oom"])
        self.assertEqual([c for _, c, _ in seen], [0, 0])
        self.assertEqual(seen[0][0], dp.VEGETATION_REMESH)
        self.assertNotEqual(seen[0][2], seen[1][2])  # 第二次換 seed

    def test_batch_and_single_workers_wire_precheck(self):
        src = _read("src/asset_factory/generators/dispatcher.py")
        self.assertIn('skip_upsample=bool((item.get("upsample_precheck") or {}).get("skip_upsample"))', src)
        self.assertIn('skip_upsample=bool(precheck.get("skip_upsample"))', src)
        self.assertIn('"upsample_precheck": upsample_precheck(str(it["asset_id"]), str(it.get("prompt") or ""), it.get("front_rgba"))', src)
        kit = _read("src/asset_factory/kit_generator.py")
        self.assertIn('"precheck_512": precheck_512', kit)
        self.assertIn('"oom_assets": oom_assets', kit)


def _quad_glb(path: str, base_rgb) -> None:
    import numpy as np
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(base_rgb).save(buf, format="PNG")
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
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(binb)))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(binb), 0x004E4942) + binb)


class MagicEmissiveTest(unittest.TestCase):
    WAND = "steampunk copper tesla coil wand staff with glowing blue arc rings, RPG 3D wand"

    def test_magic_intent_scope(self):
        from src.asset_factory.emissive_glow import concept_prompt_boost, emissive_intent

        it = emissive_intent("steam_tesla_coil_wand", self.WAND)
        self.assertTrue(it["any"] and it["magic"])
        self.assertFalse(it["warm"])
        self.assertTrue(emissive_intent("elven_starlight_lotus_staff", "staff with luminous mana crystal")["magic"])
        self.assertTrue(emissive_intent("coral_conch_shell_scepter", "scepter with glowing arcane pearl")["magic"])
        # 器物名詞＋能量詞缺一不可
        self.assertFalse(emissive_intent("steam_copper_coil_pipe", "copper coil pipe rack")["any"])
        self.assertFalse(emissive_intent("staff_room_table", "wooden staff room table")["any"])
        self.assertFalse(emissive_intent("forge_obsidian_war_axe", "obsidian war axe")["any"])
        self.assertIn("bright saturated luminous color", concept_prompt_boost("steam_tesla_coil_wand", self.WAND))

    def test_cold_color_projected_into_emissive_texture(self):
        import numpy as np
        from PIL import Image

        from src.asset_factory.emissive_glow import _image_bytes, _read_glb, inject_emissive

        base = np.full((64, 64, 3), 45, dtype=np.uint8)  # TRELLIS 常把電弧烘成暗色
        concept = np.zeros((128, 128, 4), dtype=np.uint8)
        concept[..., 3] = 255
        concept[:, :64, :3] = (40, 190, 255)  # 左半：亮青藍電弧（h≈196°，非暖色）
        concept[:, 64:, :3] = (60, 50, 45)    # 右半：暗銅
        with tempfile.TemporaryDirectory() as d:
            src_p, out_p, c_p = (os.path.join(d, n) for n in ("in.glb", "out.glb", "concept_rgba.png"))
            _quad_glb(src_p, base)
            _write_rgba(c_p, concept)
            rep = inject_emissive(src_p, out_p, asset_id="steam_tesla_coil_wand", prompt=self.WAND, concept_rgba=c_p)
            self.assertTrue(rep["applied"], rep)
            self.assertTrue(rep.get("projected_used"))
            self.assertEqual(rep["projection_mode"], "bright")
            self.assertGreater(rep["projected_ratio"], 0.2)
            doc, bn = _read_glb(out_p)
            mat = doc["materials"][0]
            em = np.asarray(Image.open(io.BytesIO(_image_bytes(doc, bn, doc["textures"][mat["emissiveTexture"]["index"]]["source"]))).convert("RGB"))
            left, right = em[:, :24].mean(axis=(0, 1)), em[:, 40:].mean(axis=(0, 1))
            self.assertGreater(left[2], 150)  # 左半藍色發光
            self.assertLess(right.max(), 10)   # 暗銅不發光

    def test_warm_mode_ignores_cold_pixels(self):
        import numpy as np

        from src.asset_factory.emissive_glow import inject_emissive

        concept = np.zeros((128, 128, 4), dtype=np.uint8)
        concept[..., 3] = 255
        concept[..., :3] = (40, 190, 255)
        with tempfile.TemporaryDirectory() as d:
            src_p, out_p, c_p = (os.path.join(d, n) for n in ("in.glb", "out.glb", "c.png"))
            _quad_glb(src_p, np.full((64, 64, 3), 45, dtype=np.uint8))
            _write_rgba(c_p, concept)
            rep = inject_emissive(src_p, out_p, asset_id="forge_iron_magma_lantern", prompt="lantern with glowing magma core", concept_rgba=c_p)
            self.assertEqual(rep.get("projection_mode"), "warm")
            self.assertLess(rep.get("projected_ratio", 0.0), 0.01)


class HudInitialValueTest(unittest.TestCase):
    def test_no_hardcoded_legacy_hud(self):
        src = _read("src/world_factory/navmesh_and_engines.py")
        for tok in ("Cat Knight", "Village Plaza", "Wooden Sword &nbsp;", "Moss Chest", "East Ruins"):
            self.assertNotIn(tok, src)
        self.assertIn('<span id="quest-text">Loading quest...</span>', src)
        self.assertIn("questTextEl.textContent = `1. Talk to ${guardianSpeaker} in ${themeTitle} [E]`;", src)
        self.assertIn('"label": tool_display_label(v["asset_id"])', src)

    def test_tool_label(self):
        from src.world_factory.navmesh_and_engines import tool_display_label

        self.assertEqual(tool_display_label("forge_obsidian_war_axe_v26b"), "Obsidian War Axe")
        self.assertEqual(tool_display_label("steam_tesla_coil_wand_v26c"), "Tesla Coil Wand")
        self.assertEqual(tool_display_label("gold_pickaxe_t3a_r2"), "Gold Pickaxe")

    def test_w9_scans_index_html(self):
        src = _read("src/world_factory/world_qc_runner.py")
        self.assertIn('os.path.join(world_dir, "threejs_app", "index.html")', src)
        self.assertIn('"Cat Knight"', src)


class WorldPlannerLlmTest(unittest.TestCase):
    def test_planner_disables_thinking(self):
        src = _read("src/world_factory/world_planner.py")
        self.assertIn('"chat_template_kwargs": {"enable_thinking": False}', src)
        self.assertIn("urlopen(req, timeout=60.0)", src)


class McpToolSurfaceTest(unittest.TestCase):
    def test_28_tools_registered_across_three_servers(self):
        from src.mcp_servers import create_server, game_server, world_server

        n = len(create_server.TOOL_REGISTRY), len(game_server.TOOL_REGISTRY), len(world_server.TOOL_REGISTRY)
        self.assertEqual(n, (17, 6, 5))
        self.assertEqual(sum(n), 28)
        for name in ("plan_world_blueprint", "build_terrain_and_pads", "assemble_world_rag", "bake_and_export_world",
                     "verify_world_walkthrough"):
            self.assertIn(name, world_server.TOOL_REGISTRY)


if __name__ == "__main__":
    unittest.main()
