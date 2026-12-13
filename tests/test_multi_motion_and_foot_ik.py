#!/usr/bin/env python3
"""Tests for P2-5F: multi-motion NLA packing, foot-sliding IK cleanup, and Web App animate API."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.generators.motion_adapter import generate_and_pack_multi_motion
from src.asset_factory.motion_retarget import DEFAULT_BLENDER, retarget_motion
from src.web_app import server as web_server


def _build_rigged_clip_glb(out_glb: str, action_name: str, hips_z_offset: float = 0.0, foot_drift_x: float = 0.0) -> None:
    script = f"""
import bpy, math
bpy.ops.wm.read_factory_settings(use_empty=True)
arm_data = bpy.data.armatures.new("Arm")
arm = bpy.data.objects.new("Arm", arm_data)
bpy.context.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
eb = arm_data.edit_bones

def make_bone(name, head, tail, parent=None):
    b = eb.new(name)
    b.head = head
    b.tail = tail
    if parent:
        b.parent = parent
        b.use_connect = False
    return b

hips = make_bone("mixamorig:Hips", (0, 0, 0.9), (0, 0, 1.1))
spine = make_bone("mixamorig:Spine", (0, 0, 1.1), (0, 0, 1.45), hips)
make_bone("mixamorig:Head", (0, 0, 1.45), (0, 0, 1.75), spine)
l_up = make_bone("mixamorig:LeftUpLeg", (-0.1, 0, 0.9), (-0.1, 0, 0.45), hips)
l_lo = make_bone("mixamorig:LeftLeg", (-0.1, 0, 0.45), (-0.1, 0, 0.02), l_up)
make_bone("mixamorig:LeftFoot", (-0.1, 0, 0.02), (-0.1, 0.15, 0.0), l_lo)
r_up = make_bone("mixamorig:RightUpLeg", (0.1, 0, 0.9), (0.1, 0, 0.45), hips)
r_lo = make_bone("mixamorig:RightLeg", (0.1, 0, 0.45), (0.1, 0, 0.02), r_up)
make_bone("mixamorig:RightFoot", (0.1, 0, 0.02), (0.1, 0.15, 0.0), r_lo)
bpy.ops.object.mode_set(mode="OBJECT")

bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0, 0, 1.1))
body = bpy.context.active_object
body.name = "HeroBody"
vg = body.vertex_groups.new(name="mixamorig:Hips")
vg.add([v.index for v in body.data.vertices], 1.0, "REPLACE")
mod = body.modifiers.new("Armature", "ARMATURE")
mod.object = arm
mod.use_deform_preserve_volume = False
body.parent = arm

arm.animation_data_create()
act = bpy.data.actions.new({action_name!r})
arm.animation_data.action = act
for f in range(1, 13):
    bpy.context.scene.frame_set(f)
    t = (f - 1) / 11.0
    pb_h = arm.pose.bones["mixamorig:Hips"]
    pb_h.location = (0.0, 0.0, {hips_z_offset!r} * math.sin(t * math.pi))
    pb_h.keyframe_insert(data_path="location", frame=f)
    pb_lf = arm.pose.bones["mixamorig:LeftFoot"]
    pb_lf.location = ({foot_drift_x!r} * t, 0.0, -0.04 if f in (4, 5, 6) else 0.0)
    pb_lf.keyframe_insert(data_path="location", frame=f)

bpy.ops.export_scene.gltf(
    filepath={out_glb!r},
    export_format="GLB",
    export_animations=True,
    export_draco_mesh_compression_enable=False,
)
"""
    proc = subprocess.run(
        [DEFAULT_BLENDER, "--background", "--factory-startup", "--python-exit-code", "1", "--python-expr", script],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not os.path.isfile(out_glb):
        raise RuntimeError(f"Failed building {out_glb}:\n{proc.stdout}\n{proc.stderr}")


def _read_glb_animation_names(glb_path: str) -> list[str]:
    with open(glb_path, "rb") as f:
        data = f.read()
    # GLB header: magic(4), version(4), length(4), chunkLen(4), chunkType(4)
    chunk_len = int.from_bytes(data[12:16], "little")
    doc = json.loads(data[20 : 20 + chunk_len].decode("utf-8"))
    return [a.get("name", "") for a in doc.get("animations", [])]


class TestMultiMotionAndFootIK(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="p2_5f_test_")
        cls.clip_idle = os.path.join(cls.tmp, "idle.glb")
        cls.clip_walk = os.path.join(cls.tmp, "walk.glb")
        cls.clip_jump = os.path.join(cls.tmp, "jump.glb")
        _build_rigged_clip_glb(cls.clip_idle, "idle", hips_z_offset=0.01, foot_drift_x=0.02)
        _build_rigged_clip_glb(cls.clip_walk, "walk", hips_z_offset=0.02, foot_drift_x=0.06)
        _build_rigged_clip_glb(cls.clip_jump, "jump", hips_z_offset=0.25, foot_drift_x=0.01)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_nla_three_clip_merge_and_foot_sliding_cleanup(self) -> None:
        out_glb = os.path.join(self.tmp, "hero_multi_nla.glb")
        rep = retarget_motion(
            self.clip_idle,
            out_glb,
            target_height=1.75,
            separate_root=True,
            make_loop=True,
            merge_clips=[f"walk:{self.clip_walk}", f"jump:{self.clip_jump}"],
            clean_foot_sliding=True,
        )
        self.assertTrue(rep["ok"])
        self.assertGreaterEqual(len(rep.get("nla_tracks", [])), 3)
        anim_names = _read_glb_animation_names(out_glb)
        self.assertGreaterEqual(len(anim_names), 3)
        # Every processed action carries a structured foot-sliding cleanup report
        for act in rep["actions"]:
            fc = act["foot_sliding_cleanup"]
            self.assertTrue(fc["applied"])
            self.assertIn("before_slide_m", fc)
            self.assertIn("after_slide_m", fc)
            self.assertIn("min_foot_z_before_m", fc)
            self.assertIn("min_foot_z_after_m", fc)

    def test_multi_motion_adapter_dry_run(self) -> None:
        res = generate_and_pack_multi_motion(
            asset_id="hero_test",
            char_glb=self.clip_idle,
            motion_prompts=["idle breathing", "walk forward", "wave hand"],
            out_glb=os.path.join(self.tmp, "multi_dry.glb"),
            dry_run=True,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(len(res["clips"]), 3)
        self.assertTrue(res["clean_foot_sliding"])

    def test_web_app_animate_endpoint_and_ui_controls(self) -> None:
        app = web_server.create_app()
        client = TestClient(app)
        jobs = client.get("/api/jobs").json()["jobs"]
        target = next((j for j in jobs if j["asset_id"] == "hero_m12d_upgraded"), jobs[0])
        r = client.post(
            f"/api/jobs/{target['job_id']}/animate",
            json={"motion_prompt": "jump forward", "dry_run": True},
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["dry_run"])
        self.assertIn("gpu-lease", os.path.basename(body["command"][0]))

        html = client.get("/").text
        self.assertIn('id="animSpeedSelect"', html)
        self.assertIn('id="animLoopToggle"', html)
        self.assertIn('id="addMotionBtn"', html)
        self.assertIn("Add Motion", html)


if __name__ == "__main__":
    unittest.main()
