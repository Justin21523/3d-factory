#!/usr/bin/env python3
"""Real integration tests for the Tier-2 6-view sheet + conjunctive VLM QC audit.

Uses real headless Blender 4.5 for the contact sheet (AMD iGPU offscreen) and the
deterministic --mock-vlm path for the audit logic, so no network is required.
One live-endpoint test runs only when VLM_QC_LIVE=1 is set.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory import vlm_qc_audit as audit  # noqa: E402

QC_CLI = os.path.join(REPO_ROOT, "src", "asset_factory", "qc_cli.py")
SHEET_CLI = os.path.join(REPO_ROOT, "src", "asset_factory", "qc_sheet_cli.py")
AUDIT_CLI = os.path.join(REPO_ROOT, "src", "asset_factory", "vlm_qc_audit.py")
BLENDER_BIN = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
TEST_DIR = "/tmp/vlm_qc_test"

GEN_FIXTURE = r"""
import bpy, os, sys
out_dir = sys.argv[sys.argv.index("--") + 1]
os.makedirs(out_dir, exist_ok=True)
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
path = os.path.join(out_dir, "good_prop.glb")
bpy.ops.export_scene.gltf(filepath=path, export_format="GLB")

# Human-named rig, used to verify the "raise arms + slight squat" diagnostic stress pose.
bpy.ops.object.armature_add(enter_editmode=True, location=(0.0, 0.0, 0.0))
arm = bpy.context.active_object
arm.name = "HumanRig"
EB = arm.data.edit_bones
def bone(name, head, tail, parent=None):
    b = EB.new(name)
    b.head = head
    b.tail = tail
    b.use_deform = True
    if parent is not None:
        b.parent = parent
    return b
spine = bone("spine", (0, 0, 0.0), (0, 0, 0.5))
bone("upper_arm.L", (0.2, 0, 0.5), (0.6, 0, 0.5), spine)
bone("upper_arm.R", (-0.2, 0, 0.5), (-0.6, 0, 0.5), spine)
bone("thigh.L", (0.1, 0, 0.0), (0.1, 0, -0.45), spine)
bone("thigh.R", (-0.1, 0, 0.0), (-0.1, 0, -0.45), spine)
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.5))
body = bpy.context.active_object
body.name = "HumanBody"
body_mod = body.modifiers.new("Armature", "ARMATURE")
body_mod.object = arm
body.parent = arm
bpy.context.view_layer.update()
rig_path = os.path.join(out_dir, "human_rig.fbx")
bpy.ops.export_scene.fbx(filepath=rig_path, add_leaf_bones=False, mesh_smooth_type="FACE")
print("FIXTURE_OK", path)
"""


def verdict_json(**overrides) -> str:
    base = {
        "semantic_alignment": True,
        "structural_integrity": True,
        "anatomy_or_symmetry": True,
        "pbr_texture_cleanliness": True,
        "scale_and_grounding_visual": True,
        "overall_pass": True,
        "confidence": 0.91,
        "defects": [],
        "retry_action": "NONE",
        "prompt_patch": "",
    }
    base.update(overrides)
    return json.dumps(base)


class TestVlmQcAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)
        os.makedirs(TEST_DIR, exist_ok=True)

        proc = subprocess.run(
            [BLENDER_BIN, "--background", "--factory-startup", "--python-exit-code", "1",
             "--python-expr", GEN_FIXTURE, "--", TEST_DIR],
            capture_output=True, text=True, timeout=180,
        )
        if proc.returncode != 0 or "FIXTURE_OK" not in proc.stdout:
            raise RuntimeError(f"fixture generation failed rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")
        cls.asset = os.path.join(TEST_DIR, "good_prop.glb")
        cls.human_rig = os.path.join(TEST_DIR, "human_rig.fbx")

        # Real Tier-1 run (9 hard gates) -> report consumed by the Tier-2 audit.
        cls.tier1_report = os.path.join(TEST_DIR, "tier1_report.json")
        proc = subprocess.run(
            [sys.executable, QC_CLI, "--input", cls.asset, "--profile", "prop", "--out", cls.tier1_report],
            capture_output=True, text=True, timeout=180,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Tier-1 QC failed:\n{proc.stdout}\n{proc.stderr}")
        with open(cls.tier1_report, "r", encoding="utf-8") as f:
            cls.tier1 = json.load(f)

        # Real 6-view contact sheet, rendered headless on the AMD iGPU.
        cls.sheet = os.path.join(TEST_DIR, "qc_sheet.jpg")
        proc = subprocess.run(
            [sys.executable, SHEET_CLI, "--input", cls.asset, "--out", cls.sheet,
             "--report", os.path.join(TEST_DIR, "qc_sheet_report.json")],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0 or not os.path.isfile(cls.sheet):
            raise RuntimeError(f"sheet render failed rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")
        with open(os.path.join(TEST_DIR, "qc_sheet_report.json"), "r", encoding="utf-8") as f:
            cls.sheet_report = json.load(f)

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(TEST_DIR):
            shutil.rmtree(TEST_DIR)

    # ------------------------------------------------------------------ #
    # Tier-2 sheet: real render evidence
    # ------------------------------------------------------------------ #

    def test_sheet_is_2x3_grid_and_not_black(self) -> None:
        from PIL import Image
        import numpy as np

        self.assertEqual(self.sheet_report["layout"]["sheet_px"], [1536, 1024])
        self.assertEqual(self.sheet_report["layout"]["rows"], 2)
        self.assertEqual(self.sheet_report["layout"]["cols"], 3)
        self.assertEqual(self.sheet_report["render"]["engine"], "BLENDER_EEVEE_NEXT")

        im = np.asarray(Image.open(self.sheet).convert("RGB"), dtype=np.float32)
        self.assertEqual(im.shape, (1024, 1536, 3))
        lum = im.mean(axis=2)
        # Hard criterion from the ticket: pixel variance > 1.0 on the 0..255 scale.
        self.assertGreater(float(lum.var()), 1.0)
        self.assertGreater(float(lum.max()), 200.0)   # labels/rulers are drawn
        self.assertLess(float(lum.min()), 100.0)      # shaded geometry is drawn

        for idx, cell in enumerate(self.sheet_report["sheet_stats"]["cells"]):
            self.assertGreater(cell["variance"] * 255.0 * 255.0, 1.0, msg=f"cell {idx} flat")
            self.assertGreater(cell["non_background_pixels"], 500, msg=f"cell {idx} empty")

        # Mid-grey studio background #808080 (top-left corner of the first cell is background).
        corner = im[2, 2]
        for ch in range(3):
            self.assertAlmostEqual(float(corner[ch]), 128.0, delta=6.0)

        # Every cell carries its view label (white emissive text in the top-left strip).
        for idx, (r, c) in enumerate([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]):
            strip = lum[r * 512 : r * 512 + 60, c * 512 : c * 512 + 260]
            self.assertGreater(int((strip > 200).sum()), 300, msg=f"cell {idx} has no label")

    def test_sheet_render_used_igpu_and_left_rtx5080_idle(self) -> None:
        policy = self.sheet_report["device_policy"]
        self.assertEqual(policy["env"]["MESA_VK_DEVICE_SELECT"], "renderD129")
        self.assertIsNone(policy["env"]["DISPLAY"])
        self.assertIsNone(policy["env"]["WAYLAND_DISPLAY"])
        self.assertEqual(policy["cycles"]["cycles_device_type"], "NONE")
        nvidia = policy["after"].get("nvidia") or {}
        if nvidia.get("available"):
            self.assertLess(nvidia["memory_used_mib"], 1024, msg="RTX 5080 memory grew during sheet render")
            self.assertLess(nvidia["utilization_percent"], 25)

    def test_diagnostic_stress_pose_applies_to_human_named_rig(self) -> None:
        sheet = os.path.join(TEST_DIR, "sheet_rig.jpg")
        report_path = os.path.join(TEST_DIR, "sheet_rig_report.json")
        proc = subprocess.run(
            [sys.executable, SHEET_CLI, "--input", self.human_rig, "--out", sheet, "--report", report_path],
            capture_output=True, text=True, timeout=600,
        )
        self.assertEqual(proc.returncode, 0, msg=f"{proc.stdout}\n{proc.stderr}")
        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        rig = rep["rig"]
        self.assertEqual(rig["armatures"], ["HumanRig"])
        self.assertTrue(rig["diagnostic_pose"]["applied"], msg=json.dumps(rig["diagnostic_pose"]))
        self.assertGreaterEqual(rig["diagnostic_pose"]["bones_touched"], 4)
        touched = {b["bone"] for b in rig["diagnostic_pose"]["bones"]}
        self.assertIn("upper_arm.L", touched)
        self.assertIn("thigh.L", touched)
        self.assertGreaterEqual(rig["bone_boxes"]["bones_drawn"], 5)
        # The wireframe+rig cell must contain drawn line/bone pixels.
        wire_cell = rep["sheet_stats"]["cells"][5]
        self.assertGreater(wire_cell["non_background_pixels"], 1000)

    def test_diagnostic_pose_can_be_disabled(self) -> None:
        sheet = os.path.join(TEST_DIR, "sheet_rig_nopose.jpg")
        report_path = os.path.join(TEST_DIR, "sheet_rig_nopose_report.json")
        proc = subprocess.run(
            [sys.executable, SHEET_CLI, "--input", self.human_rig, "--out", sheet,
             "--report", report_path, "--no-diagnostic-pose"],
            capture_output=True, text=True, timeout=600,
        )
        self.assertEqual(proc.returncode, 0, msg=f"{proc.stdout}\n{proc.stderr}")
        with open(report_path, "r", encoding="utf-8") as f:
            rep = json.load(f)
        self.assertFalse(rep["rig"]["diagnostic_pose"]["applied"])
        self.assertEqual(rep["rig"]["diagnostic_pose"]["reason"], "disabled by --no-diagnostic-pose")

    # ------------------------------------------------------------------ #
    # Conjunctive enforcement
    # ------------------------------------------------------------------ #

    def _audit(self, name: str, extra: list[str], asset_id: str = "crate_001", state: str | None = None):
        out = os.path.join(TEST_DIR, f"{name}_audit.json")
        state_file = state or os.path.join(TEST_DIR, f"{name}_state.json")
        cmd = [
            sys.executable, AUDIT_CLI,
            "--tier1-report", self.tier1_report,
            "--asset-id", asset_id,
            "--prompt", "wooden cargo crate with iron corners",
            "--category", "prop",
            "--height-m", "1.0",
            "--sheet", self.sheet,
            "--out", out,
            "--state-file", state_file,
            "--quarantine-dir", os.path.join(TEST_DIR, "quarantine"),
        ] + extra
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        self.assertTrue(os.path.isfile(out), msg=f"no audit report\n{proc.stdout}\n{proc.stderr}")
        with open(out, "r", encoding="utf-8") as f:
            rep = json.load(f)
        return proc.returncode, rep

    def test_all_true_passes(self) -> None:
        rc, rep = self._audit("pass", ["--mock-vlm", "--mock-verdict", verdict_json()])
        self.assertEqual(rc, 0)
        self.assertTrue(rep["overall_pass"])
        self.assertEqual(rep["audit_status"], "OK")
        self.assertEqual(rep["retry_action"], "NONE")
        self.assertEqual(rep["enforcement"]["failing_criteria"], [])
        self.assertEqual(rep["retry_state"]["status"], "PASS")
        self.assertFalse(rep["enforcement"]["override_applied"])

    def test_single_false_forces_fail_and_overrides_vlm_claim(self) -> None:
        # The VLM claims overall_pass=true while one conjunctive field is false.
        payload = verdict_json(pbr_texture_cleanliness=False, overall_pass=True,
                               defects=["3/4 PERSPECTIVE: smeared albedo across the top face"],
                               retry_action="NONE")
        rc, rep = self._audit("tex", ["--mock-vlm", "--mock-verdict", payload])
        self.assertEqual(rc, 2)
        self.assertFalse(rep["overall_pass"])
        enf = rep["enforcement"]
        self.assertEqual(enf["failing_criteria"], ["pbr_texture_cleanliness"])
        self.assertEqual(enf["conjunctive_pass"], False)
        self.assertEqual(rep["retry_action"], "REBAKE_OR_DELIGHT")
        self.assertTrue(enf["override_applied"])
        self.assertEqual(enf["vlm_claimed_overall_pass"], True)

    def test_retry_action_is_minimal_sufficient_stage(self) -> None:
        cases = [
            ({"anatomy_or_symmetry": False}, "RERIG_ONLY"),
            ({"pbr_texture_cleanliness": False}, "REBAKE_OR_DELIGHT"),
            ({"semantic_alignment": False}, "REGENERATE_2D"),
            ({"scale_and_grounding_visual": False}, "REGENERATE_3D"),
            ({"structural_integrity": False}, "REGENERATE_3D"),
            ({"anatomy_or_symmetry": False, "pbr_texture_cleanliness": False}, "REBAKE_OR_DELIGHT"),
            ({"semantic_alignment": False, "pbr_texture_cleanliness": False}, "REGENERATE_2D"),
        ]
        for i, (flags, expected) in enumerate(cases):
            payload = verdict_json(overall_pass=False, **flags)
            rc, rep = self._audit(f"action_{i}", ["--mock-vlm", "--mock-verdict", payload], asset_id=f"act_{i}")
            self.assertEqual(rc, 2, msg=f"{flags}")
            self.assertEqual(rep["retry_action"], expected, msg=f"{flags} -> {rep['retry_action']}")

    def test_low_confidence_blocks_pass(self) -> None:
        payload = verdict_json(confidence=0.42, overall_pass=True)
        rc, rep = self._audit("conf", ["--mock-vlm", "--mock-verdict", payload])
        self.assertEqual(rc, 2)
        self.assertFalse(rep["overall_pass"])
        self.assertIn("confidence<0.8", rep["enforcement"]["retry_drivers"])

    def test_three_failures_quarantine_the_asset(self) -> None:
        state = os.path.join(TEST_DIR, "quarantine_state.json")
        payload = verdict_json(structural_integrity=False, overall_pass=False,
                               defects=["FRONT ORTHO: hole in the front panel"])
        rcs = []
        for attempt in range(1, 4):
            rc, rep = self._audit(f"q{attempt}", ["--mock-vlm", "--mock-verdict", payload],
                                  asset_id="broken_crate", state=state)
            rcs.append((rc, rep["retry_state"]["status"], rep["retry_state"]["attempts"]))
        self.assertEqual(rcs, [(2, "RETRY", 1), (2, "RETRY", 2), (3, "QUARANTINE", 3)])

        qdir = os.path.join(TEST_DIR, "quarantine", "broken_crate")
        self.assertTrue(os.path.isdir(qdir), msg="quarantine folder missing")
        self.assertIn("qc_sheet.jpg", os.listdir(qdir))
        self.assertIn("tier1_report.json", os.listdir(qdir))
        with open(state, "r", encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(st["assets"]["broken_crate"]["status"], "QUARANTINE")
        self.assertEqual(len(st["assets"]["broken_crate"]["history"]), 3)

    def test_malformed_vlm_output_fails_closed(self) -> None:
        bad = os.path.join(TEST_DIR, "bad_vlm_payload.txt")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("Sure! The asset looks great, I would say it passes QA.")
        rc, rep = self._audit("malformed", ["--mock-vlm", "--mock-verdict-file", bad])
        self.assertEqual(rc, 1)
        self.assertEqual(rep["audit_status"], "VLM_OUTPUT_INVALID")
        self.assertFalse(rep["overall_pass"])
        self.assertEqual(rep["attempt_consumed"], False)

    def test_missing_boolean_field_fails_closed(self) -> None:
        payload = json.dumps({
            "semantic_alignment": True, "structural_integrity": True,
            "pbr_texture_cleanliness": True, "scale_and_grounding_visual": True,
            "overall_pass": True, "confidence": 0.9,
        })
        rc, rep = self._audit("missing", ["--mock-vlm", "--mock-verdict", payload])
        self.assertEqual(rc, 1)
        self.assertEqual(rep["audit_status"], "VLM_OUTPUT_INVALID")
        self.assertFalse(rep["overall_pass"])
        self.assertIn("missing_field:anatomy_or_symmetry", rep["vlm"]["validation_errors"])

    def test_unreachable_endpoint_fails_closed(self) -> None:
        rc, rep = self._audit("unreach", ["--endpoint", "http://127.0.0.1:9/v1"])
        self.assertEqual(rc, 1)
        self.assertEqual(rep["audit_status"], "ENDPOINT_UNREACHABLE")
        self.assertFalse(rep["overall_pass"])

    def test_text_only_endpoint_cannot_pass_visual_review(self) -> None:
        rc, rep = self._audit("textonly", ["--mock-vlm", "--text-only", "--mock-verdict", verdict_json()])
        self.assertEqual(rc, 1)
        self.assertEqual(rep["audit_status"], "IMAGE_INPUT_UNAVAILABLE")
        self.assertFalse(rep["overall_pass"])

    def test_tier1_failure_blocks_pass_even_with_clean_visuals(self) -> None:
        tampered = json.loads(json.dumps(self.tier1))
        tampered["passed"] = False
        tampered["fail_reasons"] = ["non_manifold_edges: 12 > 0"]
        path = os.path.join(TEST_DIR, "tier1_failed.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(tampered, f)
        out = os.path.join(TEST_DIR, "tier1_blocked_audit.json")
        proc = subprocess.run(
            [sys.executable, AUDIT_CLI, "--tier1-report", path, "--asset-id", "blocked",
             "--prompt", "crate", "--category", "prop", "--sheet", self.sheet,
             "--out", out, "--state-file", os.path.join(TEST_DIR, "blocked_state.json"),
             "--mock-vlm", "--mock-verdict", verdict_json()],
            capture_output=True, text=True, timeout=300,
        )
        self.assertEqual(proc.returncode, 2)
        with open(out, "r", encoding="utf-8") as f:
            rep = json.load(f)
        self.assertFalse(rep["overall_pass"])
        self.assertIn("tier1_gate_failed", rep["enforcement"]["retry_drivers"])
        self.assertEqual(rep["retry_action"], "REGENERATE_3D")

    # ------------------------------------------------------------------ #
    # Pure logic (no subprocess)
    # ------------------------------------------------------------------ #

    def test_extract_json_object_handles_fences_and_prose(self) -> None:
        self.assertEqual(audit.extract_json_object('```json\n{"a": true}\n```'), {"a": True})
        self.assertEqual(audit.extract_json_object('prefix {"a": {"b": "}"}} suffix'), {"a": {"b": "}"}})
        self.assertIsNone(audit.extract_json_object("no json here"))

    def test_enforce_conjunction_truth_table(self) -> None:
        all_true = {f: True for f in audit.CONJUNCTIVE_FIELDS}
        all_true["confidence"] = 0.9
        for field in audit.CONJUNCTIVE_FIELDS:
            v = dict(all_true)
            v[field] = False
            enf = audit.enforce_conjunction(v, tier1_passed=True, min_confidence=0.8)
            self.assertFalse(enf["overall_pass"], msg=field)
            self.assertEqual(enf["failing_criteria"], [field])
        enf = audit.enforce_conjunction(all_true, tier1_passed=True, min_confidence=0.8)
        self.assertTrue(enf["overall_pass"])
        self.assertEqual(enf["retry_action"], "NONE")

    def test_tier1_summary_is_compact_and_metric_bearing(self) -> None:
        s = audit.tier1_summary(self.tier1)
        self.assertTrue(s["tier1_passed"])
        self.assertEqual(s["total_tris"], 12)
        self.assertEqual(len(s["gates"]), 9)
        self.assertEqual(s.get("gltf_validator_errors"), 0)
        self.assertLess(len(json.dumps(s)), 4000)

    @unittest.skipUnless(os.environ.get("VLM_QC_LIVE") == "1", "set VLM_QC_LIVE=1 to hit the local R9700 endpoint")
    def test_live_local_vlm_endpoint(self) -> None:
        rc, rep = self._audit("live", [])
        self.assertIn(rc, (0, 2))
        self.assertEqual(rep["audit_status"], "OK")
        self.assertEqual(rep["model"], audit.DEFAULT_MODEL)
        self.assertTrue(rep["endpoint"]["image_input"])
        for field in audit.CONJUNCTIVE_FIELDS:
            self.assertIn(field, rep["verdict"])
        self.assertIn("confidence", rep["verdict"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
