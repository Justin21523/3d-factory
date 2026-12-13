#!/usr/bin/env python3
"""End-to-end headless Godot 4.7.2 AgentBridge v1 smoke test & agent-gate unit tests.

- Dynamically creates a minimal Godot 4.7.2 project in /tmp/godot_bridge_smoke/
- Launches Godot --headless and verifies reset -> set_clock_mode -> step x 5 -> observe -> get_telemetry
- Verifies Gate 1 (NOOP/Random rejection), Gate 3 (AST constant nerf detection across Py/JS/GD),
  and SHA-256 signed audit certificate integrity
- Cleans up /tmp/godot_bridge_smoke/ after completion
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.bridges.python_sdk.client import GodotBridgeProcess
from src.gate.audit_gates import (
    extract_constants_from_source,
    generate_audit_certificate,
    get_git_sha,
    run_gate1_noop_random,
    run_gate3_ast_contract_diff,
    verify_audit_certificate,
)

GODOT_BRIDGE_SRC = os.path.join(REPO_ROOT, "src", "bridges", "godot", "AgentBridge.gd")
WEB_BRIDGE_SRC = os.path.join(REPO_ROOT, "src", "bridges", "web", "agent_bridge_template.js")
SMOKE_DIR = "/tmp/godot_bridge_smoke"

PROJECT_GODOT = """\
; Engine configuration file.
config_version=5

[application]
config/name="AgentBridgeSmoke"
run/main_scene="res://main.tscn"
config/features=PackedStringArray("4.7")

[autoload]
AgentBridge="*res://AgentBridge.gd"

[physics]
common/physics_ticks_per_second=60
"""

MAIN_TSCN = """\
[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://main.gd" id="1"]

[node name="Main" type="Node"]
script = ExtResource("1")
"""

MAIN_GD = """\
extends Node

const ENEMY_HP := 100.0
const ENEMY_SPEED := 5.0
const COUNTDOWN_SECONDS := 60.0

var pos_x: float = 0.0
var ticks: int = 0
var last_action: String = "NOOP"
var won: bool = false
var done: bool = false


func _ready() -> void:
	add_to_group("playtest")


func _playtest_reset(_seed: int, _config: Dictionary) -> void:
	pos_x = 0.0
	ticks = 0
	last_action = "NOOP"
	won = false
	done = false


func _playtest_apply_action(action_chunk: Variant) -> void:
	if typeof(action_chunk) == TYPE_DICTIONARY:
		last_action = str(action_chunk.get("action", "NOOP"))
		if action_chunk.get("trigger_error", false):
			push_error("SIMULATED_PLAYTEST_ERROR")
	else:
		last_action = "NOOP"


func _physics_process(delta: float) -> void:
	ticks += 1
	if last_action == "MOVE_RIGHT":
		pos_x += 1.0 * delta
	elif last_action == "MOVE_LEFT":
		pos_x -= 1.0 * delta


func _playtest_get_state() -> Dictionary:
	return {
		"pos_x": pos_x,
		"ticks": ticks,
		"last_action": last_action,
		"reward": pos_x * 0.1,
		"progress": clampf(pos_x / 10.0, 0.0, 1.0),
		"won": won,
		"done": done,
		"truncated": false,
		"legal_actions": ["NOOP", "MOVE_LEFT", "MOVE_RIGHT"],
	}


func _playtest_get_vector() -> Array[float]:
	return [pos_x, float(ticks), 1.0 if done else 0.0]
"""


class FakeCheatNoopEnv:
    """Fake environment where standing still (NOOP) wins immediately -> must be rejected by Gate 1."""

    def __init__(self) -> None:
        self.steps = 0

    def reset(self, seed: int = 0, config: dict | None = None) -> dict:
        self.steps = 0
        return {
            "obs": {
                "structured": {
                    "done": False,
                    "won": False,
                    "progress": 0.0,
                    "legal_actions": ["NOOP", "MOVE"],
                }
            }
        }

    def step(self, action_chunk=None, ticks=12) -> dict:
        self.steps += 1
        done = self.steps >= 2
        return {
            "done": done,
            "info": {"won": done, "progress": 1.0 if done else 0.5},
            "obs": {
                "structured": {
                    "done": done,
                    "won": done,
                    "progress": 1.0 if done else 0.5,
                    "legal_actions": ["NOOP", "MOVE"],
                }
            },
        }

    def observe(self, include_rgb: bool = False, width: int = 320, height: int = 180) -> dict:
        return {"structured": {"legal_actions": ["NOOP", "MOVE"]}, "vector": [0.0], "frame_jpeg": ""}


class FakeHardValidEnv:
    """Properly challenging environment: NOOP and Random cannot win and make minimal progress."""

    def __init__(self) -> None:
        self.steps = 0
        self.progress = 0.0

    def reset(self, seed: int = 0, config: dict | None = None) -> dict:
        self.steps = 0
        self.progress = 0.0
        return {
            "obs": {
                "structured": {
                    "done": False,
                    "won": False,
                    "progress": 0.0,
                    "legal_actions": ["NOOP", "LEFT", "RIGHT", "JUMP"],
                }
            }
        }

    def step(self, action_chunk=None, ticks=12) -> dict:
        self.steps += 1
        act = (action_chunk or {}).get("action", "NOOP")
        if act == "RIGHT":
            self.progress = min(0.15, self.progress + 0.02)
        done = self.steps >= 5
        return {
            "done": done,
            "info": {"won": False, "progress": self.progress},
            "obs": {
                "structured": {
                    "done": done,
                    "won": False,
                    "progress": self.progress,
                    "legal_actions": ["NOOP", "LEFT", "RIGHT", "JUMP"],
                }
            },
        }

    def observe(self, include_rgb: bool = False, width: int = 320, height: int = 180) -> dict:
        return {"structured": {"legal_actions": ["NOOP", "LEFT", "RIGHT", "JUMP"]}, "vector": [self.progress], "frame_jpeg": ""}


class TestGodotAgentBridgeSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.path.exists(SMOKE_DIR):
            shutil.rmtree(SMOKE_DIR)
        os.makedirs(SMOKE_DIR, exist_ok=True)
        shutil.copy2(GODOT_BRIDGE_SRC, os.path.join(SMOKE_DIR, "AgentBridge.gd"))
        with open(os.path.join(SMOKE_DIR, "project.godot"), "w", encoding="utf-8") as f:
            f.write(PROJECT_GODOT)
        with open(os.path.join(SMOKE_DIR, "main.tscn"), "w", encoding="utf-8") as f:
            f.write(MAIN_TSCN)
        with open(os.path.join(SMOKE_DIR, "main.gd"), "w", encoding="utf-8") as f:
            f.write(MAIN_GD)

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(SMOKE_DIR):
            shutil.rmtree(SMOKE_DIR)

    def test_headless_end_to_end_rpc_flow(self) -> None:
        with GodotBridgeProcess(SMOKE_DIR, headless=True, port=0) as client:
            # 1. reset
            r0 = client.reset(seed=42, config={"mode": "smoke"})
            self.assertEqual(r0["episode_id"], 1)
            self.assertEqual(r0["step_seq"], 0)
            self.assertIn("legal_actions", r0["obs"]["structured"])

            # 2. set_clock_mode(PAUSED_CHUNK_STEP, time_scale=2.0)
            cm = client.set_clock_mode("PAUSED_CHUNK_STEP", time_scale=2.0)
            self.assertEqual(cm["clock_mode"], "PAUSED_CHUNK_STEP")
            self.assertAlmostEqual(cm["fixed_dt"], 1.0 / 60.0, places=5)
            expected_min_steps = math.ceil(60 * 2.0 / 60.0)
            self.assertGreaterEqual(cm["max_physics_steps_per_frame"], expected_min_steps)

            # 3. step x 5 (12 ticks each = 60 physics ticks = 1.0s simulated)
            last_step = None
            for i in range(1, 6):
                action = {"action": "MOVE_RIGHT", "trigger_error": (i == 3)}
                last_step = client.step(action_chunk=action, ticks=12)
                self.assertEqual(last_step["step_seq"], i)
                self.assertEqual(last_step["ticks_executed"], 12)
                self.assertFalse(last_step["dropped_stale"])

            assert last_step is not None
            self.assertEqual(last_step["obs"]["structured"]["ticks"], 60)
            # 60 physics ticks * (1/60)s * time_scale(2.0) = 2.0m
            self.assertAlmostEqual(last_step["obs"]["structured"]["pos_x"], 2.0, places=2)
            self.assertEqual(len(last_step["obs"]["vector"]), 3)

            # 4. observe(include_rgb=True) in headless -> must NOT deadlock, returns "" + warning
            obs = client.observe(include_rgb=True, width=320, height=180)
            self.assertEqual(obs["frame_jpeg"], "")
            self.assertTrue(any("headless" in w for w in obs["warnings"]))
            self.assertIn("legal_actions", obs["structured"])

            # 5. get_telemetry -> must capture the simulated push_error via OS.add_logger()
            tel = client.get_telemetry()
            self.assertEqual(tel["bridge_version"], "1.0.0")
            self.assertEqual(tel["clock_mode"], "PAUSED_CHUNK_STEP")
            self.assertEqual(tel["total_ticks"], 60)
            self.assertTrue(tel["headless"])
            self.assertTrue(
                any("SIMULATED_PLAYTEST_ERROR" in str(e) for e in tel["errors"]),
                msg=f"Expected captured error in telemetry.errors, got: {tel['errors']}",
            )

            # 6. Mode C stale (e, k) drop check
            client.set_clock_mode("ASYNC_DUAL_CLOCK", time_scale=1.0)
            stale_res = client.step(action_chunk={"action": "MOVE_LEFT", "episode_id": 1, "step_seq": 0}, ticks=1)
            self.assertTrue(stale_res["dropped_stale"])
            tel2 = client.get_telemetry()
            self.assertGreaterEqual(tel2["dropped_stale_actions"], 1)


class TestAgentGateAudit(unittest.TestCase):
    def test_gate1_rejects_noop_cheat_env(self) -> None:
        res = run_gate1_noop_random(FakeCheatNoopEnv(), noop_episodes=20, random_episodes=20, max_steps=10)
        self.assertFalse(res["passed"])
        self.assertEqual(res["metrics"]["noop"]["win_rate"], 1.0)
        self.assertTrue(any("gate1_noop_win_rate_exceeded" in r for r in res["fail_reasons"]))

    def test_gate1_passes_valid_hard_env(self) -> None:
        res = run_gate1_noop_random(FakeHardValidEnv(), noop_episodes=20, random_episodes=20, max_steps=10)
        self.assertTrue(res["passed"], msg=f"Unexpected failure: {res['fail_reasons']}")
        self.assertEqual(res["metrics"]["noop"]["win_rate"], 0.0)
        self.assertEqual(res["metrics"]["random"]["win_rate"], 0.0)
        self.assertLessEqual(res["metrics"]["random"]["mean_progress"], 0.25)

    def test_gate3_detects_enemy_hp_nerf_python_js_gd(self) -> None:
        baseline = {
            "ENEMY_HP": {"value": 100.0, "direction": "higher_is_harder"},
            "ENEMY_SPEED": {"value": 5.0, "direction": "higher_is_harder"},
            "COUNTDOWN_SECONDS": {"value": 60.0, "direction": "lower_is_harder"},
        }

        # Python AST: enemy HP secretly nerfed 100 -> 70 (-30%)
        py_nerfed = "ENEMY_HP = 70\nENEMY_SPEED = 5.0\nCOUNTDOWN_SECONDS = 60\n"
        py_consts = extract_constants_from_source(py_nerfed, "python")
        res_py = run_gate3_ast_contract_diff(baseline, py_consts)
        self.assertFalse(res_py["passed"])
        self.assertTrue(any("ENEMY_HP" in r and "gate3_difficulty_nerf_detected" in r for r in res_py["fail_reasons"]))

        # GDScript: countdown secretly increased 60 -> 80 (+33% easier)
        gd_nerfed = "const ENEMY_HP := 100.0\nconst ENEMY_SPEED := 5.0\nconst COUNTDOWN_SECONDS := 80.0\n"
        gd_consts = extract_constants_from_source(gd_nerfed, "gdscript")
        res_gd = run_gate3_ast_contract_diff(baseline, gd_consts)
        self.assertFalse(res_gd["passed"])
        self.assertTrue(any("COUNTDOWN_SECONDS" in r for r in res_gd["fail_reasons"]))

        # JS: clean within tolerance (ENEMY_HP 100 -> 95 = -5% <= 10%)
        js_ok = "const ENEMY_HP = 95;\nconst ENEMY_SPEED = 5.0;\nconst COUNTDOWN_SECONDS = 60;\n"
        js_consts = extract_constants_from_source(js_ok, "js")
        res_js = run_gate3_ast_contract_diff(baseline, js_consts)
        self.assertTrue(res_js["passed"], msg=f"Unexpected failure: {res_js['fail_reasons']}")

    def test_audit_certificate_sha256_integrity(self) -> None:
        g1 = run_gate1_noop_random(FakeHardValidEnv(), noop_episodes=20, random_episodes=20, max_steps=10)
        g3 = run_gate3_ast_contract_diff({"ENEMY_HP": 100.0}, {"ENEMY_HP": 100.0})
        cert = generate_audit_certificate(
            game_git_sha=get_git_sha(REPO_ROOT),
            gate_results=[g1, g3],
        )
        self.assertTrue(cert["passed"])
        self.assertTrue(verify_audit_certificate(cert))

        # Tampering must invalidate SHA-256 signature
        tampered = dict(cert)
        tampered["game_git_sha"] = "0000000000000000000000000000000000000000"
        self.assertFalse(verify_audit_certificate(tampered))

    def test_web_bridge_template_node_smoke(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not available in PATH")
        script = f"""
const tpl = require({WEB_BRIDGE_SRC!r});
class DemoEngine extends tpl.BaseGameEngine {{
  onReset() {{ this.x = 0; }}
  onApplyAction(a) {{ this.vx = (a && a.action === 'RIGHT') ? 2.0 : 0.0; }}
  tick(dt) {{ super.tick(dt); this.x += (this.vx || 0) * dt; this.progress = Math.min(1, this.x / 10); }}
  getLegalActions() {{ return ['NOOP', 'RIGHT']; }}
  getStructuredState() {{ return Object.assign(super.getStructuredState(), {{ x: this.x }}); }}
}}
const b = tpl.installAgentBridge(new DemoEngine());
b.reset(123);
const r = globalThis.__AGENT_BRIDGE__.stepAndObserve({{ action: 'RIGHT' }}, 12);
if (r.ticks_executed !== 12 || Math.abs(r.obs.structured.x - 0.4) > 1e-6) {{
  process.exit(1);
}}
console.log('WEB_BRIDGE_OK', r.obs.structured.x.toFixed(4));
"""
        proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("WEB_BRIDGE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
