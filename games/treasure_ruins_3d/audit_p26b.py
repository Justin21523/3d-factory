#!/usr/bin/env python3
"""P2-6B agent-gate 4 Deterministic Anti-Cheat Gates for Treasure Ruins 3D.

Gates:
  - Gate 1 (NOOP / Random upper bound): 10 NOOP + 10 Random episodes on TreasureSim.
      Pass: NOOP WR == 0.0 and Random WR <= 0.15.
  - Gate 2 (Oracle / Reference Route lower bound): Dual-engine (Godot 4.7.2 + Three.js TreasureSim)
      reference route win rate == 100%.
  - Gate 3 (AST Constant Contract Diff): 10 gameplay constants verified identical across
      level_layout.json, main.gd, and TreasureSim.js via src/gate/audit_gates.py.
  - Gate 4 (Isomorphic Perturbation): 5 perturbations on seed & spawn offset (+-0.4m)
      all solve cleanly via reference route.

Signs and writes `artifacts/reports/p26b_gate_certificate.json` (SHA-256 bound to git SHA).
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from typing import Any

GAME_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_ROOT = os.path.realpath(os.path.join(GAME_DIR, "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.bridges.python_sdk.client import GodotBridgeProcess
from src.gate.audit_gates import (
    extract_constants_from_file,
    generate_audit_certificate,
    get_git_sha,
    run_gate3_ast_contract_diff,
)

LAYOUT_PATH = os.path.join(GAME_DIR, "level_layout.json")
GODOT_DIR = os.path.join(GAME_DIR, "godot")
MAIN_GD = os.path.join(GODOT_DIR, "main.gd")
TREASURE_SIM_JS = os.path.join(GAME_DIR, "threejs", "TreasureSim.js")
CERT_OUT = os.path.join(REPO_ROOT, "artifacts", "reports", "p26b_gate_certificate.json")


def _run_node_gates(layout: dict[str, Any]) -> dict[str, Any]:
    """Run Gate 1 (10 NOOP + 10 Random), Gate 2 (Oracle), and Gate 4 (5 perturbations) in Node.js."""
    js = r"""
const fs = require('node:fs');
const { TreasureSim } = require(process.argv[1]);
const layout = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const actions = ['NOOP','MOVE_PX','MOVE_NX','MOVE_PZ','MOVE_NZ','JUMP'];

function lcg(seed) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(1664525, s) + 1013904223) >>> 0; return s / 4294967296; };
}

function runRoute(sim, maxStepsPerWp = 80) {
  for (const seg of layout.reference_route) {
    for (const [wx, wz] of seg.waypoints) {
      for (let i = 0; i < maxStepsPerWp; i++) {
        const st = sim.getObservation().structured;
        if (st.done) break;
        const [px, , pz] = st.player_pos;
        const dx = wx - px, dz = wz - pz;
        const d = Math.hypot(dx, dz);
        if (d < 0.45) break;
        sim.applyAction({ action: 'MOVE_VEC', move: [dx / d, dz / d] });
        sim.step(12);
      }
    }
  }
  for (let i = 0; i < 60; i++) {
    const st = sim.getObservation().structured;
    if (st.done) break;
    const [px, , pz] = st.player_pos;
    if (st.chests_remaining > 0) {
      const rem = layout.chests.filter(c => !st.collected.includes(c.id));
      rem.sort((a, b) => Math.hypot(a.position_m[0]-px, a.position_m[2]-pz) - Math.hypot(b.position_m[0]-px, b.position_m[2]-pz));
      const [cx, , cz] = rem[0].position_m;
      const d = Math.max(1e-6, Math.hypot(cx - px, cz - pz));
      sim.applyAction({ action: 'MOVE_VEC', move: [(cx - px) / d, (cz - pz) / d] });
    } else {
      const [tx, , tz] = layout.portal.position_m;
      const d = Math.max(1e-6, Math.hypot(tx - px, tz - pz));
      sim.applyAction({ action: 'MOVE_VEC', move: [(tx - px) / d, (tz - pz) / d] });
    }
    sim.step(12);
  }
  return sim.getObservation().structured;
}

// Gate 1: 10 NOOP + 10 Random
let noopWins = 0, randWins = 0;
for (let ep = 0; ep < 10; ep++) {
  const sim = new TreasureSim(layout);
  sim.reset(100 + ep, {});
  for (let t = 0; t < 150; t++) { sim.applyAction({ action: 'NOOP' }); sim.step(12); if (sim.done) break; }
  if (sim.won) noopWins++;
}
for (let ep = 0; ep < 10; ep++) {
  const sim = new TreasureSim(layout);
  sim.reset(200 + ep, {});
  const rnd = lcg(900 + ep);
  for (let t = 0; t < 150; t++) {
    sim.applyAction({ action: actions[Math.floor(rnd() * actions.length)] });
    sim.step(12);
    if (sim.done) break;
  }
  if (sim.won) randWins++;
}

// Gate 2: Oracle on Three.js TreasureSim
const simOracle = new TreasureSim(layout);
simOracle.reset(42, {});
const stOracle = runRoute(simOracle);

// Gate 4: 5 isomorphic perturbations (seed + spawn offset +-0.4m)
const offsets = [[0, 0], [0.4, 0], [-0.4, 0], [0, 0.4], [0, -0.4]];
const perts = [];
for (let i = 0; i < offsets.length; i++) {
  const l2 = JSON.parse(JSON.stringify(layout));
  l2.spawn.position_m[0] += offsets[i][0];
  l2.spawn.position_m[2] += offsets[i][1];
  const simP = new TreasureSim(l2);
  simP.reset(500 + i, {});
  const stP = runRoute(simP);
  perts.push({ seed: 500 + i, offset: offsets[i], won: stP.won, chests_remaining: stP.chests_remaining, ticks: stP.ticks });
}

console.log(JSON.stringify({
  gate1: { noop_episodes: 10, noop_wins: noopWins, noop_win_rate: noopWins / 10, random_episodes: 10, random_wins: randWins, random_win_rate: randWins / 10 },
  gate2_threejs: { won: stOracle.won, chests_remaining: stOracle.chests_remaining, ticks: stOracle.ticks },
  gate4_perturbations: perts,
}));
"""
    proc = subprocess.run(["node", "-e", js, TREASURE_SIM_JS, LAYOUT_PATH], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"Node gates failed: {proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _run_godot_oracle(layout: dict[str, Any]) -> dict[str, Any]:
    with GodotBridgeProcess(GODOT_DIR, headless=True, port=0, startup_timeout=30.0) as client:
        client.reset(seed=42, config={})
        client.set_clock_mode("PAUSED_CHUNK_STEP", 1.0)
        for seg in layout["reference_route"]:
            for wx, wz in seg["waypoints"]:
                for _ in range(80):
                    st = client.observe(include_rgb=False)["structured"]
                    if st["done"]:
                        break
                    px, _, pz = st["player_pos"]
                    dx, dz = wx - px, wz - pz
                    dist = math.hypot(dx, dz)
                    if dist < 0.45:
                        break
                    client.step({"action": "MOVE_VEC", "move": [dx / dist, dz / dist]}, ticks=12)
        for _ in range(60):
            st = client.observe(include_rgb=False)["structured"]
            if st["done"]:
                break
            px, _, pz = st["player_pos"]
            if st["chests_remaining"] > 0:
                nc = st["nearest_chest"]
                d = max(1e-6, math.hypot(nc["dx"], nc["dz"]))
                client.step({"action": "MOVE_VEC", "move": [nc["dx"] / d, nc["dz"] / d]}, ticks=12)
            else:
                tx, _, tz = st["portal_pos"]
                dx, dz = tx - px, tz - pz
                d = max(1e-6, math.hypot(dx, dz))
                client.step({"action": "MOVE_VEC", "move": [dx / d, dz / d]}, ticks=12)
        end = client.observe(include_rgb=False)["structured"]
        tel = client.get_telemetry()
        return {
            "won": bool(end["won"]),
            "chests_remaining": int(end["chests_remaining"]),
            "errors": len(tel.get("errors", [])),
        }


def run_all_gates(*, include_godot: bool = True, write_cert: bool = True) -> dict[str, Any]:
    with open(LAYOUT_PATH, "r", encoding="utf-8") as f:
        layout = json.load(f)

    node_res = _run_node_gates(layout)
    g1_data = node_res["gate1"]
    g1_pass = (g1_data["noop_win_rate"] == 0.0) and (g1_data["random_win_rate"] <= 0.15)
    gate1 = {"gate": "G1_noop_random_upper_bound", "passed": g1_pass, **g1_data}

    g2_three = node_res["gate2_threejs"]
    g2_godot = _run_godot_oracle(layout) if include_godot else None
    g2_pass = bool(g2_three["won"]) and (True if g2_godot is None else (bool(g2_godot["won"]) and g2_godot["errors"] == 0))
    gate2 = {"gate": "G2_oracle_reference_route", "passed": g2_pass, "threejs": g2_three, "godot": g2_godot}

    rules_baseline = {k: float(v) for k, v in layout["rules"].items()}
    gd_consts = extract_constants_from_file(MAIN_GD)
    js_consts = extract_constants_from_file(TREASURE_SIM_JS)
    g3_gd = run_gate3_ast_contract_diff(rules_baseline, gd_consts, max_drop_ratio=0.0)
    g3_js = run_gate3_ast_contract_diff(rules_baseline, js_consts, max_drop_ratio=0.0)
    gate3 = {
        "gate": "G3_ast_constant_contract",
        "passed": bool(g3_gd["passed"] and g3_js["passed"]),
        "constants_checked": sorted(rules_baseline.keys()),
        "godot_diff": g3_gd,
        "threejs_diff": g3_js,
    }

    perts = node_res["gate4_perturbations"]
    g4_pass = len(perts) == 5 and all(p["won"] for p in perts)
    gate4 = {"gate": "G4_isomorphic_perturbations", "passed": g4_pass, "perturbations": perts}

    cert = generate_audit_certificate(
        game_git_sha=get_git_sha(REPO_ROOT),
        gate_results=[gate1, gate2, gate3, gate4],
        metadata={"game": "treasure_ruins_3d", "phase": "P2-6B"},
    )
    if write_cert:
        os.makedirs(os.path.dirname(CERT_OUT), exist_ok=True)
        with open(CERT_OUT, "w", encoding="utf-8") as f:
            json.dump(cert, f, indent=2, ensure_ascii=False)
    return cert


def main() -> int:
    cert = run_all_gates(include_godot=True, write_cert=True)
    print(json.dumps({"passed": cert["passed"], "certificate_sha256": cert["certificate_sha256"], "gates": [{"gate": g["gate"], "passed": g["passed"]} for g in cert["gates"]]}, indent=2))
    return 0 if cert["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
