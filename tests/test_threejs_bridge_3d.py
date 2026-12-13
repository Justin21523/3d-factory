#!/usr/bin/env python3
"""Tests for Three.js 0.187.0 3D AgentBridge + SimCore deterministic replay (120-step SHA-256 parity)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SIMCORE_JS = os.path.join(REPO_ROOT, "src", "bridges", "threejs", "SimCore.js")
BRIDGE_JS = os.path.join(REPO_ROOT, "src", "bridges", "threejs", "agent_bridge_3d.js")


class TestThreeJsBridge3D(unittest.TestCase):
    def test_120_step_deterministic_sha256_hash_and_bridge_contracts(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")

        js_script = f"""
const assert = require('node:assert');
const {{ SimCore }} = require({SIMCORE_JS!r});
const {{ Three3DAgentBridge, installThree3DBridge }} = require({BRIDGE_JS!r});

function run120Steps(seed) {{
  const sim = new SimCore();
  sim.reset(seed);
  const actions = [
    {{ action: 'FORWARD' }},
    {{ action: 'FORWARD', jump: true }},
    {{ action: 'RIGHT' }},
    {{ action: 'FORWARD' }},
  ];
  for (let s = 0; s < 10; s++) {{
    sim.applyAction(actions[s % actions.length]);
    sim.step(12); // 10 * 12 = 120 ticks
  }}
  return {{
    ticks: sim.ticks,
    hash: sim.getStateHash(),
    pos: sim.player.pos,
    snap: sim.takeSnapshot(),
  }};
}}

const runA = run120Steps(20261213);
const runB = run120Steps(20261213);
assert.strictEqual(runA.ticks, 120);
assert.strictEqual(runA.hash, runB.hash, '120-step SHA-256 hash mismatch!');

// Verify snapshot restore bit-level identity
const simSnap = new SimCore();
simSnap.reset(20261213);
simSnap.applyAction({{ action: 'FORWARD' }});
simSnap.step(24);
const midSnap = simSnap.takeSnapshot();
const midHash = simSnap.getStateHash();
simSnap.applyAction({{ action: 'LEFT', jump: true }});
simSnap.step(36);
assert.notStrictEqual(simSnap.getStateHash(), midHash);
simSnap.restoreSnapshot(midSnap);
assert.strictEqual(simSnap.getStateHash(), midHash);

// Verify Three3DAgentBridge same-microtask render + toDataURL + webglcontextlost
let animLoopArg = 'unset';
let renderCalled = 0;
let listeners = {{}};
const mockRenderer = {{
  setAnimationLoop(fn) {{ animLoopArg = fn; }},
  render(scene, cam) {{ renderCalled += 1; }},
  domElement: {{
    addEventListener(ev, fn) {{ listeners[ev] = fn; }},
    toDataURL(mime, q) {{
      assert.strictEqual(renderCalled, 1, 'render() must run before toDataURL in same microtask');
      return 'data:image/jpeg;base64,MOCKJPEGDATA';
    }},
  }},
}};
const mockPlayer = {{
  position: {{ x: 0, y: 0, z: 0, set(x, y, z) {{ this.x = x; this.y = y; this.z = z; }} }},
  rotation: {{ y: 0 }},
}};
const mockScene = {{ getObjectByName(n) {{ return n === 'Player' ? mockPlayer : null; }} }};

const bridge = installThree3DBridge(new SimCore(), mockRenderer, mockScene, {{}});
bridge.setClockMode('PAUSED_CHUNK_STEP', 1.0);
assert.strictEqual(animLoopArg, null);
bridge.reset(77);
const stepRes = bridge.stepAndObserve({{ action: 'FORWARD' }}, 12, true);
assert.strictEqual(stepRes.ticks_executed, 12);
assert.strictEqual(stepRes.obs.frame_jpeg, 'MOCKJPEGDATA');
assert.ok(mockPlayer.position.z > 0.9, 'scene Player node must sync with SimCore');

// Trigger webglcontextlost
let prevented = false;
listeners['webglcontextlost']({{ preventDefault() {{ prevented = true; }} }});
assert.strictEqual(prevented, true);
const tel = bridge.getTelemetry();
assert.ok(tel.errors.includes('WEBGL_CONTEXT_LOST'));

console.log(JSON.stringify({{
  ok: true,
  ticks: runA.ticks,
  hashA: runA.hash,
  hashB: runB.hash,
  playerZ: mockPlayer.position.z,
}}));
"""
        proc = subprocess.run([node_bin, "-e", js_script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data["ok"])
        self.assertEqual(data["ticks"], 120)
        self.assertEqual(data["hashA"], data["hashB"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
