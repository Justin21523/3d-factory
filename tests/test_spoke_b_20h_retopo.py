import json
import os
import subprocess
import tempfile
import unittest

from src.asset_factory import qc_sheet_cli
from src.asset_factory.retopo_bake_cli import run_retopo_bake

BLENDER = qc_sheet_cli.DEFAULT_BLENDER
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(os.path.isfile(BLENDER), "Blender not installed")
class RetopoBakeProductionTests(unittest.TestCase):
    """高面數球體 + 獨立小碎殼：減面後必須仍是封閉流形、UV 不被邊距壓扁、通過 Tier-1。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = os.path.join(cls.tmp.name, "dense.glb")
        script = os.path.join(cls.tmp.name, "mk.py")
        with open(script, "w") as f:
            f.write(
                "import bpy\n"
                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                "bpy.ops.mesh.primitive_uv_sphere_add(segments=256, ring_count=128, radius=0.5, location=(0,0,0.5))\n"
                "bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=0.02, location=(0.9,0,0.1))\n"
                "m=bpy.data.materials.new('m'); m.use_nodes=True\n"
                "for o in bpy.data.objects: o.data.materials.append(m)\n"
                f"bpy.ops.export_scene.gltf(filepath={cls.src!r})\n"
            )
        subprocess.run([BLENDER, "-b", "--python", script], check=True, capture_output=True, timeout=300)
        cls.out = os.path.join(cls.tmp.name, "out")
        cls.rc, cls.rep, _, cls.err = run_retopo_bake(input_path=cls.src, out_dir=cls.out, profile="prop",
                                                      target_tris=0, tex_size=512, cpu_fallback=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_manifold_and_uv_area(self):
        self.assertEqual(self.rc, 0, self.err)
        man = self.rep["retopo"]["manifold"]
        self.assertEqual((man["non_manifold_edges_left"], man["non_manifold_verts_left"]), (0, 0))
        self.assertGreaterEqual(self.rep["retopo"]["tris_after"], 10000)   # 不再砍到 5000 以下
        self.assertGreater(self.rep["uv"]["uv_area"], 0.2)                  # 舊版約 0.004

    def test_tier1_passes_without_repair(self):
        out = os.path.join(self.out, "t1.json")
        env = dict(os.environ, CUDA_VISIBLE_DEVICES="")
        subprocess.run(["python3", os.path.join(REPO, "src/asset_factory/qc_cli.py"), "--input",
                        self.rep["export"]["master_glb"], "--profile", "prop", "--out", out],
                       capture_output=True, text=True, timeout=300, env=env)
        with open(out) as f:
            rep = json.load(f)
        self.assertTrue(rep["passed"], rep.get("fail_reasons"))


if __name__ == "__main__":
    unittest.main()
