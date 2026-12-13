#!/usr/bin/env python3
"""Unit & verification tests for P2-6B: 4 anti-cheat gates, RL-2 env, and skill distillation."""
from __future__ import annotations

import json
import os
import sys
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from games.treasure_ruins_3d.rl_playtest import TreasureSimEnv
from src.gate.audit_gates import (
    extract_constants_from_file,
    run_gate3_ast_contract_diff,
    verify_audit_certificate,
)

GAME_DIR = os.path.join(REPO_ROOT, "games", "treasure_ruins_3d")
CERT_PATH = os.path.join(REPO_ROOT, "artifacts", "reports", "p26b_gate_certificate.json")
RL_EVAL_PATH = os.path.join(REPO_ROOT, "artifacts", "reports", "p26b_rl_eval.json")
SKILL_PATH = os.path.join(REPO_ROOT, "skills", "treasure-ruins-playtest", "SKILL.md")


class TestP26BAgentGateAndRL(unittest.TestCase):
    def test_gate3_rejects_secret_difficulty_nerf(self) -> None:
        layout = json.load(open(os.path.join(GAME_DIR, "level_layout.json"), encoding="utf-8"))
        baseline = {k: float(v) for k, v in layout["rules"].items()}
        gd_consts = extract_constants_from_file(os.path.join(GAME_DIR, "godot", "main.gd"))
        # Secretly increase TIME_LIMIT_S by +50% (easier) and nerf GRAVITY by -30%
        tampered = dict(gd_consts)
        tampered["TIME_LIMIT_S"] = baseline["TIME_LIMIT_S"] * 1.5
        tampered["GRAVITY"] = baseline["GRAVITY"] * 0.7
        res = run_gate3_ast_contract_diff(baseline, tampered, max_drop_ratio=0.10)
        self.assertFalse(res["passed"])
        self.assertTrue(any("TIME_LIMIT_S" in r for r in res["fail_reasons"]))

    def test_gate_certificate_valid_and_all_four_passed(self) -> None:
        self.assertTrue(os.path.isfile(CERT_PATH), msg="Run audit_p26b.py first")
        cert = json.load(open(CERT_PATH, encoding="utf-8"))
        self.assertTrue(verify_audit_certificate(cert))
        self.assertTrue(cert["passed"])
        self.assertEqual(len(cert["gates"]), 4)
        for g in cert["gates"]:
            self.assertTrue(g["passed"], msg=g)

    def test_rl_env_deterministic_and_eval_report_valid(self) -> None:
        env = TreasureSimEnv(ticks_per_step=12, max_steps=20)
        try:
            obs1, _ = env.reset(seed=7)
            obs2, r2, _, _ = env.step(4)  # MOVE_NZ
            self.assertEqual(obs1.shape, (11,))
            self.assertEqual(obs2.shape, (11,))
            self.assertIsInstance(r2, float)
            self.assertLess(float(obs2[2]), float(obs1[2]))  # moved north (-Z)
        finally:
            env.close()

        self.assertTrue(os.path.isfile(RL_EVAL_PATH), msg="Run rl_playtest.py first")
        ev = json.load(open(RL_EVAL_PATH, encoding="utf-8"))
        self.assertTrue(ev["improved_return"])
        self.assertGreaterEqual(ev["trained_ppo"]["mean_chests_collected"], ev["baseline_random"]["mean_chests_collected"])

    def test_rl1_distilled_skill_exists_and_compact(self) -> None:
        self.assertTrue(os.path.isfile(SKILL_PATH))
        with open(SKILL_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
        self.assertLessEqual(len(lines), 100)


if __name__ == "__main__":
    unittest.main()
