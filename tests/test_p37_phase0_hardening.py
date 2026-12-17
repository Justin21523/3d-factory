#!/usr/bin/env python3
"""Unit tests for P3-7 Phase 0 hardening (allow_open_surface, 5-topology layouts, W9 gate, cross-world divergence)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from src.asset_factory.dag_orchestrator import MAX_STAGE_RETRIES, _should_allow_open_surface
from src.asset_factory.qc_cli import DEFAULT_BLENDER, run_qc
from src.world_factory.world_qc_runner import verify_cross_world_divergence
from src.world_factory.world_theme_compiler import WorldThemeSpec, _generate_archetype_layout


class TestP37Phase0Hardening(unittest.TestCase):
    def test_open_surface_whitelist_and_retry_cap(self) -> None:
        self.assertEqual(MAX_STAGE_RETRIES, 2)
        self.assertTrue(_should_allow_open_surface("elven_glow_willow_tree", "bioluminescent tree"))
        self.assertTrue(_should_allow_open_surface("reef_staghorn_coral_01", "coral branch"))
        self.assertFalse(_should_allow_open_surface("steam_iron_chest", "brass chest"))

    def test_blender_qc_allow_open_surface_real_glb(self) -> None:
        """Real Blender 4.5 test: an open-surface leaf plane fails without --allow-open-surface and passes with it."""
        with tempfile.TemporaryDirectory() as tmp:
            glb = os.path.join(tmp, "open_leaf.glb")
            rep_strict = os.path.join(tmp, "rep_strict.json")
            rep_open = os.path.join(tmp, "rep_open.json")
            py = (
                "import bpy, bmesh, sys\n"
                "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                "mesh=bpy.data.meshes.new('Leaf'); obj=bpy.data.objects.new('Leaf', mesh)\n"
                "bpy.context.collection.objects.link(obj)\n"
                "bm=bmesh.new(); bmesh.ops.create_grid(bm, x_segments=2, y_segments=2, size=0.5)\n"
                "for v in bm.verts: v.co.z = 0.25 + 0.1 * v.co.x\n"
                "mz=min(v.co.z for v in bm.verts)\n"
                "for v in bm.verts: v.co.z -= mz\n"
                "bmesh.ops.triangulate(bm, faces=bm.faces[:]); bm.to_mesh(mesh); bm.free()\n"
                "bpy.context.view_layer.objects.active=obj; obj.select_set(True)\n"
                "bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.uv.smart_project(); bpy.ops.object.mode_set(mode='OBJECT')\n"
                "img=bpy.data.images.new('T', 64, 64); img.generated_color=(0.2,0.8,0.3,1.0)\n"
                "mat=bpy.data.materials.new('M'); mat.use_nodes=True\n"
                "bsdf=mat.node_tree.nodes.get('Principled BSDF'); tex=mat.node_tree.nodes.new('ShaderNodeTexImage'); tex.image=img\n"
                "mat.node_tree.links.new(tex.outputs['Color'], bsdf.inputs['Base Color'])\n"
                "obj.data.materials.append(mat)\n"
                "bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format='GLB', export_tangents=True)\n"
            )
            p = subprocess.run([DEFAULT_BLENDER, "--background", "--python-expr", py, "--", glb], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)

            rc_strict, r_strict, out_s, err_s = run_qc(glb, rep_strict, profile="prop", allow_open_surface=False)
            self.assertNotEqual(rc_strict, 0)
            self.assertIsNotNone(r_strict, f"strict QC failed to produce report: out={out_s} err={err_s}")
            self.assertFalse(r_strict["passed"])

            rc_open, r_open, out_o, err_o = run_qc(glb, rep_open, profile="prop", allow_open_surface=True)
            self.assertIsNotNone(r_open, f"open QC failed to produce report: out={out_o} err={err_o}")
            self.assertEqual(rc_open, 0, json.dumps(r_open, indent=2))
            self.assertTrue(r_open["passed"])

    def test_five_archetypes_layout_divergence(self) -> None:
        archetypes = [
            "tiered_harbor_promenade",
            "spiral_canopy_terraces",
            "canyon_lava_citadel",
            "archipelago_causeway_lagoon",
            "winding_hollow_village",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            wdirs = []
            for arch in archetypes:
                spec = WorldThemeSpec(world_id=f"w_{arch}", theme_name=arch, prompt=arch, assets={}, layout_archetype=arch)
                lay = _generate_archetype_layout(spec, 0.0)
                wd = os.path.join(tmp, arch)
                os.makedirs(wd, exist_ok=True)
                blds = [{"center_xy": [c[2], -c[3]]} for c in lay["cot_specs"]]
                blds.append({"center_xy": [lay["tower_spec"][2], -lay["tower_spec"][3]]})
                with open(os.path.join(wd, "assembled_scene.json"), "w", encoding="utf-8") as f:
                    json.dump({"world_id": arch, "layout_archetype": arch, "buildings": blds}, f)
                wdirs.append(wd)
            div = verify_cross_world_divergence(wdirs, min_mean_dist_m=4.0)
            self.assertTrue(div["ok"], json.dumps(div, indent=2))


if __name__ == "__main__":
    unittest.main()
