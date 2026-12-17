import json
import os
import subprocess
import tempfile
import unittest

from src.asset_factory import qc_sheet_cli as cli

BLENDER = cli.DEFAULT_BLENDER
CELL = 256


@unittest.skipUnless(os.path.isfile(BLENDER), "Blender not installed")
class QcSheetRenderTests(unittest.TestCase):
    """以真實 Blender 算一顆中灰方塊，鎖住燈光方向與無量尺兩項。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        glb = os.path.join(cls.tmp.name, "cube.glb")
        script = os.path.join(cls.tmp.name, "mk.py")
        with open(script, "w") as f:
            f.write(
                "import bpy\n"
                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                "bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0,0,0.5))\n"
                "m=bpy.data.materials.new('m'); m.use_nodes=True\n"
                "m.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value=(0.5,0.5,0.5,1)\n"
                "bpy.context.object.data.materials.append(m)\n"
                f"bpy.ops.export_scene.gltf(filepath={glb!r})\n"
            )
        subprocess.run([BLENDER, "-b", "--python", script], check=True, capture_output=True, timeout=300)
        cls.sheet = os.path.join(cls.tmp.name, "sheet.jpg")
        cls.report = os.path.join(cls.tmp.name, "rep.json")
        rc = cli.main(["--input", glb, "--out", cls.sheet, "--report", cls.report, "--cell", str(CELL)])
        assert rc == 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_front_face_is_lit_and_no_ruler_blocks(self):
        import numpy as np
        from PIL import Image

        px = np.asarray(Image.open(self.sheet).convert("L"), dtype=float)
        front = px[:CELL, :CELL]
        self.assertGreater(front[CELL // 2 + 15, CELL // 2], 100.0)   # 方塊正面有受光
        below_label = front[int(CELL * 0.2):, :]
        self.assertEqual(int((below_label > 225).sum()), 0)           # 沒有白色量尺塊
        with open(self.report) as f:
            self.assertEqual(json.load(f)["studio"]["ruler_ticks"], 0)


if __name__ == "__main__":
    unittest.main()
