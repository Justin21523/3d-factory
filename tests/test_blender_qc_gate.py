#!/usr/bin/env python3
"""Real headless Blender 4.5 integration tests for Tier-1 deterministic QC Gate.

Generates real .glb fixtures in /tmp/qc_test/ via Blender 4.5 LTS and verifies
qc_cli.py + blender_qc_gate.py end-to-end, then cleans up /tmp/qc_test/.
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
QC_CLI = os.path.join(REPO_ROOT, "src", "asset_factory", "qc_cli.py")
BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
TEST_DIR = "/tmp/qc_test"

GEN_FIXTURES_SCRIPT = r"""
import bpy, bmesh, os, sys

out_dir = sys.argv[sys.argv.index("--") + 1]
os.makedirs(out_dir, exist_ok=True)

# 1. good_prop.glb: closed manifold 1m cube, applied scale, grounded at min_z == 0, valid UV + packed 64x64 POT texture
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
obj = bpy.context.active_object
obj.name = "GoodProp"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

mat = bpy.data.materials.new(name="GoodPropMat")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
tex_node = mat.node_tree.nodes.new("ShaderNodeTexImage")
img = bpy.data.images.new(name="GoodPropTex", width=64, height=64, alpha=False)
img.pixels = [0.2, 0.6, 0.8, 1.0] * (64 * 64)
img.pack()
tex_node.image = img
mat.node_tree.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
obj.data.materials.append(mat)

good_path = os.path.join(out_dir, "good_prop.glb")
bpy.ops.export_scene.gltf(filepath=good_path, export_format="GLB")

# 2. bad_prop.glb: open non-manifold hole (1 face deleted), floating at min_z == 1.5, plus isolated loose vertex
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 2.0))
bad_obj = bpy.context.active_object
bad_obj.name = "BadProp"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

bm = bmesh.new()
bm.from_mesh(bad_obj.data)
bm.faces.ensure_lookup_table()
bm.faces.remove(bm.faces[0])
bm.verts.new((3.0, 3.0, 3.0))  # isolated floating vertex
bm.to_mesh(bad_obj.data)
bm.free()
bad_obj.data.update()

bad_path = os.path.join(out_dir, "bad_prop.glb")
bpy.ops.export_scene.gltf(
    filepath=bad_path,
    export_format="GLB",
    use_mesh_vertices=True,
    use_mesh_edges=True,
)

# 3. uv_oob.glb: closed 1m cube whose UVs are pushed outside [0,1]^2 (u up to 1.75, v down to -0.1)
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
uv_obj = bpy.context.active_object
uv_obj.name = "UvOutOfBounds"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
for loop_uv in uv_obj.data.uv_layers.active.data:
    loop_uv.uv.x = loop_uv.uv.x * 1.6 + 0.15
    loop_uv.uv.y = loop_uv.uv.y * 1.2 - 0.1
uv_path = os.path.join(out_dir, "uv_oob.glb")
bpy.ops.export_scene.gltf(filepath=uv_path, export_format="GLB")

# 4. rigged_bad.fbx: armature-skinned cube with one vertex at k=5 influences and one
#    vertex whose weights sum to 0.5 (FBX round-trip preserves both defects; the glTF
#    exporter clamps to 4 joints and normalizes weights, which would hide the bug).
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
rig_obj = bpy.context.active_object
rig_obj.name = "RiggedBad"
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
bpy.ops.object.armature_add(enter_editmode=True, location=(0.0, 0.0, 0.0))
arm = bpy.context.active_object
arm.name = "Rig"
eb = arm.data.edit_bones
eb[0].name = "B0"
eb[0].head = (0.0, 0.0, 0.0)
eb[0].tail = (0.0, 0.0, 0.5)
for i in range(1, 5):
    b = eb.new("B%d" % i)
    b.head = (0.1 * i, 0.0, 0.0)
    b.tail = (0.1 * i, 0.0, 0.5)
    b.parent = eb[0]
for b in eb:
    b.use_deform = True
bpy.ops.object.mode_set(mode="OBJECT")
vgs = {name: rig_obj.vertex_groups.new(name=name) for name in ("B0", "B1", "B2", "B3", "B4")}
for name in ("B0", "B1", "B2", "B3", "B4"):
    vgs[name].add([0], 0.2, "REPLACE")   # vertex 0 -> k = 5
vgs["B0"].add([1], 0.3, "REPLACE")
vgs["B1"].add([1], 0.2, "REPLACE")      # vertex 1 -> sum(w) = 0.5
for vi in range(2, 8):
    vgs["B0"].add([vi], 1.0, "REPLACE")
rig_mod = rig_obj.modifiers.new("Armature", "ARMATURE")
rig_mod.object = arm
rig_obj.parent = arm
bpy.context.view_layer.update()
rig_path = os.path.join(out_dir, "rigged_bad.fbx")
bpy.ops.export_scene.fbx(filepath=rig_path, use_mesh_modifiers=False, add_leaf_bones=False, mesh_smooth_type="FACE")
print("FIXTURES_OK", good_path, bad_path, uv_path, rig_path)
"""


def patch_glb_extensions(glb_path: str, out_path: str, extensions: list[str]) -> None:
    """Inject a Draco-style extension contract into a real .glb JSON chunk (simulated export)."""
    with open(glb_path, "rb") as f:
        data = f.read()
    magic, version, _total = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67 and version == 2
    json_len, json_type = struct.unpack_from("<II", data, 12)
    assert json_type == 0x4E4F534A
    doc = json.loads(data[20 : 20 + json_len].decode("utf-8"))
    rest = data[20 + json_len :]

    doc["extensionsUsed"] = sorted(set(doc.get("extensionsUsed", [])) | set(extensions))
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            prim.setdefault("extensions", {})
            prim["extensions"][extensions[0]] = {"bufferView": 0, "attributes": {"POSITION": 0}}

    blob = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    pad = (-len(blob)) % 4
    blob += b" " * pad
    out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(blob) + len(rest))
    out += struct.pack("<II", len(blob), 0x4E4F534A) + blob + rest
    with open(out_path, "wb") as f:
        f.write(out)


class TestBlenderQCGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)
        os.makedirs(TEST_DIR, exist_ok=True)
        proc = subprocess.run(
            [
                BLENDER_BIN,
                "--background",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python-expr",
                GEN_FIXTURES_SCRIPT,
                "--",
                TEST_DIR,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0 or "FIXTURES_OK" not in proc.stdout:
            raise RuntimeError(
                f"Failed to generate GLB fixtures (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            )
        cls.good_glb = os.path.join(TEST_DIR, "good_prop.glb")
        cls.bad_glb = os.path.join(TEST_DIR, "bad_prop.glb")
        cls.uv_oob_glb = os.path.join(TEST_DIR, "uv_oob.glb")
        cls.rigged_fbx = os.path.join(TEST_DIR, "rigged_bad.fbx")
        cls.draco_glb = os.path.join(TEST_DIR, "draco_master.glb")
        patch_glb_extensions(cls.good_glb, cls.draco_glb, ["KHR_draco_mesh_compression"])

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)

    def test_good_prop_passes(self) -> None:
        report_path = os.path.join(TEST_DIR, "good_report.json")
        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.good_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertTrue(os.path.isfile(report_path))

        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)

        self.assertTrue(rep["passed"])
        self.assertEqual(rep["fail_reasons"], [])
        m = rep["metrics"]
        self.assertEqual(m["total_tris"], 12)
        self.assertEqual(m["non_manifold_edges"], 0)
        self.assertEqual(m["non_manifold_verts"], 0)
        self.assertEqual(m["loose_verts"], 0)
        self.assertEqual(m["loose_edges"], 0)
        self.assertEqual(m["zero_area_faces"], 0)
        self.assertEqual(m["non_finite_verts"], 0)
        self.assertEqual(m["disconnected_shells"], 1)
        self.assertAlmostEqual(m["min_z"], 0.0, places=4)
        self.assertEqual(m["meshes_without_uv"], [])
        self.assertEqual(m["empty_material_slots"], 0)
        self.assertEqual(m["unbound_texture_nodes"], 0)
        self.assertTrue(m["all_textures_pot"])
        self.assertEqual(len(m["textures"]), 1)
        self.assertEqual(m["textures"][0]["width"], 64)
        self.assertEqual(m["textures"][0]["height"], 64)

    def test_bad_prop_fails_with_exact_reasons(self) -> None:
        report_path = os.path.join(TEST_DIR, "bad_report.json")
        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.bad_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 2, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertTrue(os.path.isfile(report_path))

        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)

        self.assertFalse(rep["passed"])
        m = rep["metrics"]
        self.assertGreaterEqual(m["non_manifold_edges"], 4)
        self.assertGreaterEqual(m["loose_verts"], 1)
        self.assertAlmostEqual(m["min_z"], 1.5, places=3)

        reasons_joined = "\n".join(rep["fail_reasons"])
        self.assertIn("non_manifold_edges", reasons_joined)
        self.assertIn("loose_verts", reasons_joined)
        self.assertIn("grounding_out_of_tolerance", reasons_joined)

    def test_config_override_triangle_budget(self) -> None:
        cfg_path = os.path.join(TEST_DIR, "strict_cfg.json")
        report_path = os.path.join(TEST_DIR, "strict_report.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"profiles": {"prop": {"max_tris": 4}}}, f)

        proc = subprocess.run(
            [
                sys.executable,
                QC_CLI,
                "--input",
                self.good_glb,
                "--profile",
                "prop",
                "--out",
                report_path,
                "--config",
                cfg_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 2)
        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        self.assertFalse(rep["passed"])
        self.assertTrue(any("triangle_budget_exceeded" in r for r in rep["fail_reasons"]))


    # ---------------------- P2-1: nine hard gates ------------------------- #

    def _run(self, input_path: str, extra: list[str] | None = None, profile: str = "prop", out_name: str = "run_report.json"):
        report_path = os.path.join(TEST_DIR, out_name)
        cmd = [sys.executable, QC_CLI, "--input", input_path, "--profile", profile, "--out", report_path]
        if extra:
            cmd += extra
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        self.assertTrue(os.path.isfile(report_path), msg=f"no report written: {proc.stdout}\n{proc.stderr}")
        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        return proc.returncode, rep

    def test_nine_hard_gates_reported(self) -> None:
        rc, rep = self._run(self.good_glb, out_name="gates_report.json")
        self.assertEqual(rc, 0, msg=str(rep["fail_reasons"]))
        self.assertEqual(rep["gate_count"], 9)
        self.assertEqual(len(rep["gates"]), 9)
        ids = [g["id"] for g in rep["gates"]]
        for expected in (
            "G1_manifold_topology",
            "G2_normal_orientation",
            "G3_degenerate_geometry",
            "G4_floating_fragments",
            "G5_lod_polycount_budget",
            "G6_uv_integrity_and_utilization",
            "G7_skin_weight_integrity",
            "G8_grounding_and_metric_scale",
            "G9_gltf2_spec_and_extension_contract",
        ):
            self.assertIn(expected, ids)
        by_id = {g["id"]: g for g in rep["gates"]}
        # Unrigged prop: skin weight gate is explicitly skipped, not silently missing.
        self.assertEqual(by_id["G7_skin_weight_integrity"]["status"], "SKIP")
        self.assertIn("no armature", by_id["G7_skin_weight_integrity"]["skip_reason"])
        self.assertEqual(by_id["G9_gltf2_spec_and_extension_contract"]["status"], "PASS")
        self.assertEqual(rep["gate_summary"]["fail"], 0)

    def test_lod_budget_defaults_per_profile(self) -> None:
        cases = {
            "hero": {"max_tris": 35000, "max_tris_hard_cap": 50000, "lod": {"lod0": 35000, "lod1": 12000, "lod2": 4500}},
            "prop": {"max_tris": 18000, "max_tris_hard_cap": 18000, "lod": {"lod0": 18000, "lod1": 6000, "lod2": 2000}},
            "modular": {"max_tris": 25000, "max_tris_hard_cap": 25000, "lod": {"lod0": 25000, "lod1": 8500, "lod2": 2800}},
            "env": {"max_tris": 25000, "max_tris_hard_cap": 25000, "lod": {"lod0": 25000, "lod1": 8500, "lod2": 2800}},
        }
        for profile, expect in cases.items():
            rc, rep = self._run(self.good_glb, profile=profile, out_name=f"lod_{profile}.json")
            self.assertEqual(rc, 0, msg=f"{profile}: {rep['fail_reasons']}")
            th = rep["thresholds"]
            self.assertEqual(int(th["max_tris"]), expect["max_tris"], msg=profile)
            self.assertEqual(int(th["max_tris_hard_cap"]), expect["max_tris_hard_cap"], msg=profile)
            self.assertEqual(
                {k: int(v) for k, v in th["lod_budgets"].items()}, expect["lod"], msg=profile
            )
            # `env` stays accepted but resolves to the canonical `modular` profile.
            self.assertEqual(rep["profile_resolved"], "modular" if profile == "env" else profile)

    def test_uv_out_of_bounds_fails_gate6(self) -> None:
        rc, rep = self._run(self.uv_oob_glb, out_name="uv_oob_report.json")
        self.assertEqual(rc, 2)
        m = rep["metrics"]
        self.assertGreater(m["uv_out_of_bounds_loops"], 0)
        self.assertGreater(m["uv_out_of_bounds_verts"], 0)
        self.assertEqual(m["per_mesh"][0]["uv"]["uv_out_of_bounds_loops"], m["uv_out_of_bounds_loops"])
        self.assertLess(m["per_mesh"][0]["uv"]["uv_min"][1], 0.0)
        self.assertGreater(m["per_mesh"][0]["uv"]["uv_max"][0], 1.0)
        reasons = "\n".join(rep["fail_reasons"])
        self.assertIn("uv_out_of_bounds", reasons)
        by_id = {g["id"]: g for g in rep["gates"]}
        self.assertEqual(by_id["G6_uv_integrity_and_utilization"]["status"], "FAIL")
        # Geometry itself is still clean: only the UV gate failed.
        self.assertEqual(m["non_manifold_edges"], 0)
        self.assertEqual(m["loose_verts"], 0)
        self.assertAlmostEqual(m["min_z"], 0.0, places=4)

    def test_uv_utilization_estimate_reported(self) -> None:
        rc, rep = self._run(self.good_glb, out_name="uv_util_report.json")
        self.assertEqual(rc, 0, msg=str(rep["fail_reasons"]))
        m = rep["metrics"]
        cov = m["uv_coverage_ratio_weighted"]
        self.assertIsNotNone(cov)
        self.assertGreater(cov, 0.0)
        self.assertLessEqual(cov, 1.0)
        # Real measured value for the default-cube UV layout: 0.375 (6 charts stacked in one quadrant).
        self.assertAlmostEqual(cov, 0.375, places=2)
        self.assertLess(cov, float(rep["thresholds"]["min_uv_utilization"]))
        self.assertTrue(any("uv_utilization_low" in w for w in rep["warnings"]))
        by_id = {g["id"]: g for g in rep["gates"]}
        self.assertEqual(by_id["G6_uv_integrity_and_utilization"]["status"], "WARN")

        # Configurable threshold: the same asset becomes a hard failure on demand.
        cfg_path = os.path.join(TEST_DIR, "uv_hard_cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"uv_utilization_hard_fail": True}, f)
        rc2, rep2 = self._run(self.good_glb, extra=["--config", cfg_path], out_name="uv_hard_report.json")
        self.assertEqual(rc2, 2)
        self.assertTrue(any("uv_utilization_low" in r for r in rep2["fail_reasons"]))

    def test_skin_weights_fail_gate7(self) -> None:
        rc, rep = self._run(self.rigged_fbx, out_name="skin_report.json")
        self.assertEqual(rc, 2)
        m = rep["metrics"]
        self.assertEqual(m["rigged_meshes"], ["RiggedBad"])
        self.assertEqual(m["skin_max_influences_seen"], 5)
        self.assertEqual(m["skin_verts_over_max_influences"], 1)
        self.assertEqual(m["skin_verts_non_normalized_weights"], 1)
        self.assertAlmostEqual(m["skin_max_abs_weight_sum_error"], 0.5, places=4)
        reasons = "\n".join(rep["fail_reasons"])
        self.assertIn("skin_weights_over_gpu_limit", reasons)
        self.assertIn("skin_weights_non_normalized", reasons)
        by_id = {g["id"]: g for g in rep["gates"]}
        self.assertEqual(by_id["G7_skin_weight_integrity"]["status"], "FAIL")
        self.assertEqual(rep["gate_summary"]["failed_gates"], ["G7_skin_weight_integrity"])
        self.assertEqual(m["non_manifold_edges"], 0)
        self.assertAlmostEqual(m["min_z"], 0.0, places=3)

    def test_master_glb_forbids_draco_extension(self) -> None:
        rc, rep = self._run(self.draco_glb, out_name="draco_master_report.json")
        self.assertEqual(rc, 2)
        self.assertEqual(rep["asset_class"], "master")
        self.assertIn("KHR_draco_mesh_compression", rep["gltf"]["document"]["extensions_used"])
        self.assertEqual(rep["gltf"]["forbidden_extensions_found"], ["KHR_draco_mesh_compression"])
        reasons = "\n".join(rep["fail_reasons"])
        self.assertIn("forbidden_gltf_extension", reasons)
        by_id = {g["id"]: g for g in rep["gates"]}
        self.assertEqual(by_id["G9_gltf2_spec_and_extension_contract"]["status"], "FAIL")

    def test_web_asset_class_allows_compressed_extension(self) -> None:
        rc, rep = self._run(
            self.draco_glb,
            extra=["--asset-class", "web"],
            out_name="draco_web_report.json",
        )
        self.assertEqual(rep["asset_class"], "web")
        self.assertFalse(any("forbidden_gltf_extension" in r for r in rep["fail_reasons"]))
        self.assertTrue(any("compressed_extensions_allowed_for_web" in w for w in rep["warnings"]))

    def test_gltf_validator_integration(self) -> None:
        rc, rep = self._run(self.good_glb, out_name="validator_report.json")
        self.assertEqual(rc, 0, msg=str(rep["fail_reasons"]))
        val = rep["gltf"]["validator"]
        if val.get("available"):
            self.assertEqual(val["num_errors"], 0, msg=json.dumps(val)[:800])
            self.assertTrue(val.get("validator_version"))
            by_id = {g["id"]: g for g in rep["gates"]}
            self.assertEqual(by_id["G9_gltf2_spec_and_extension_contract"]["evidence"]["num_errors"], 0)
        else:
            # Fallback contract: built-in JSON chunk checks must still run and be reported.
            self.assertTrue(any("gltf_validator_unavailable" in w for w in rep["warnings"]))
            self.assertTrue(rep["gltf"]["json_chunk_ok"])
            self.assertEqual(rep["gltf"]["document"]["asset_version"], "2.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
