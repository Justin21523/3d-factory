#!/usr/bin/env python3
"""DR-3 RL-2 Lightweight PyTorch PPO Playtester for Treasure Ruins 3D (P2-6B).

Wraps the deterministic Node.js `TreasureSim.js` core as a persistent stdin/stdout RPC env:
  - Observation: 11-dim float vector (player pos/vel, chests remaining, portal dist, time left, grounded, won)
  - Actions: 6 discrete actions [NOOP, MOVE_PX, MOVE_NX, MOVE_PZ, MOVE_NZ, JUMP]
  - Reward: chest pickups + distance shaping toward nearest chest/portal + state-visitation exploration bonus
  - Runs on RTX 5080 (<= 2 GB VRAM) when invoked via `gpu-lease run --class BATCH --tag 3d-factory:p26b_rl -- ...`

Writes real baseline vs. trained metrics to `artifacts/reports/p26b_rl_eval.json`.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim

GAME_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_ROOT = os.path.realpath(os.path.join(GAME_DIR, "..", ".."))
TREASURE_SIM_JS = os.path.join(GAME_DIR, "threejs", "TreasureSim.js")
LAYOUT_PATH = os.path.join(GAME_DIR, "level_layout.json")
EVAL_OUT = os.path.join(REPO_ROOT, "artifacts", "reports", "p26b_rl_eval.json")

ACTIONS = ["NOOP", "MOVE_PX", "MOVE_NX", "MOVE_PZ", "MOVE_NZ", "JUMP"]

NODE_ENV_SCRIPT = r"""
const fs = require('node:fs');
const readline = require('node:readline');
const { TreasureSim } = require(process.argv[1]);
const layout = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const sim = new TreasureSim(layout);

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', (line) => {
  if (!line.trim()) return;
  const req = JSON.parse(line);
  if (req.cmd === 'reset') {
    const obs = sim.reset(req.seed || 0, {});
    process.stdout.write(JSON.stringify({ vector: obs.vector, structured: obs.structured }) + '\n');
  } else if (req.cmd === 'step') {
    sim.applyAction({ action: req.action || 'NOOP' });
    const obs = sim.step(req.ticks || 12);
    process.stdout.write(JSON.stringify({ vector: obs.vector, structured: obs.structured }) + '\n');
  } else if (req.cmd === 'close') {
    process.exit(0);
  }
});
"""


class TreasureSimEnv:
    """Persistent Node.js-backed deterministic RL environment wrapping TreasureSim.js."""

    def __init__(self, layout_path: str = LAYOUT_PATH, ticks_per_step: int = 12, max_steps: int = 120) -> None:
        self.layout_path = layout_path
        with open(layout_path, "r", encoding="utf-8") as f:
            self.layout = json.load(f)
        self.ticks_per_step = int(ticks_per_step)
        self.max_steps = int(max_steps)
        self.proc = subprocess.Popen(
            ["node", "-e", NODE_ENV_SCRIPT, TREASURE_SIM_JS, self.layout_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.steps = 0
        self.visited: set[tuple[int, int]] = set()
        self.prev_target_dist = 0.0

    def _rpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Node TreasureSimEnv closed unexpectedly")
        return json.loads(line)

    def _target_dist(self, st: dict[str, Any]) -> float:
        px, _, pz = st["player_pos"]
        rem = [c for c in self.layout["chests"] if c["id"] not in st["collected"]]
        if rem:
            return min(math.hypot(c["position_m"][0] - px, c["position_m"][2] - pz) for c in rem)
        pp = self.layout["portal"]["position_m"]
        return math.hypot(pp[0] - px, pp[2] - pz)

    def reset(self, seed: int = 0) -> tuple[np.ndarray, dict[str, Any]]:
        res = self._rpc({"cmd": "reset", "seed": int(seed)})
        self.steps = 0
        self.visited.clear()
        self.prev_target_dist = self._target_dist(res["structured"])
        return np.asarray(res["vector"], dtype=np.float32), res["structured"]

    def step(self, action_idx: int) -> tuple[np.ndarray, float, bool, dict[str, Any]]:
        action_name = ACTIONS[int(action_idx)]
        res = self._rpc({"cmd": "step", "action": action_name, "ticks": self.ticks_per_step})
        self.steps += 1
        st = res["structured"]
        base_r = float(st["reward"])
        # Dense shaping + state-visitation exploration bonus
        td = self._target_dist(st)
        shaping = (self.prev_target_dist - td) * 0.2
        self.prev_target_dist = td
        cell = (int(round(st["player_pos"][0])), int(round(st["player_pos"][2])))
        explore = 0.05 if cell not in self.visited else 0.0
        self.visited.add(cell)
        reward = base_r + shaping + explore - 0.005
        done = bool(st["done"]) or (self.steps >= self.max_steps)
        return np.asarray(res["vector"], dtype=np.float32), float(reward), done, st

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write(json.dumps({"cmd": "close"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()


class ActorCritic(nn.Module):
    def __init__(self, obs_dim: int = 11, act_dim: int = 6, hidden: int = 128) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(obs_dim, hidden),
            nn.Tanh(),
            nn.Linear(hidden, hidden),
            nn.Tanh(),
        )
        self.pi = nn.Linear(hidden, act_dim)
        self.v = nn.Linear(hidden, 1)

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        h = self.net(x)
        return self.pi(h), self.v(h).squeeze(-1)


def _norm_obs(v: np.ndarray) -> np.ndarray:
    out = v.copy()
    out[0] /= 8.0
    out[1] /= 4.0
    out[2] /= 8.0
    out[3] /= 5.0
    out[4] /= 6.0
    out[5] /= 5.0
    out[6] /= 3.0
    out[7] /= 16.0
    out[8] /= 90.0
    return out


def evaluate_policy(env: TreasureSimEnv, model: ActorCritic | None, device: torch.device, episodes: int = 10, seed_base: int = 1000) -> dict[str, Any]:
    rng = np.random.default_rng(seed_base)
    returns: list[float] = []
    chests_list: list[int] = []
    wins = 0
    for ep in range(episodes):
        obs, _ = env.reset(seed_base + ep)
        ep_r = 0.0
        st: dict[str, Any] = {}
        while True:
            if model is None:
                a = int(rng.integers(0, len(ACTIONS)))
            else:
                with torch.no_grad():
                    x = torch.from_numpy(_norm_obs(obs)).unsqueeze(0).to(device)
                    logits, _ = model(x)
                    a = int(torch.argmax(logits, dim=-1).item())
            obs, r, done, st = env.step(a)
            ep_r += r
            if done:
                break
        returns.append(ep_r)
        chests_list.append(int(len(st.get("collected", []))))
        if st.get("won"):
            wins += 1
    return {
        "episodes": episodes,
        "mean_return": round(float(np.mean(returns)), 4),
        "mean_chests_collected": round(float(np.mean(chests_list)), 4),
        "max_chests_collected": int(max(chests_list)),
        "win_rate": round(wins / float(episodes), 4),
    }


def train_ppo(*, updates: int = 35, rollout_steps: int = 128, write_eval: bool = True) -> dict[str, Any]:
    t0 = time.monotonic()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(42)
    np.random.seed(42)

    env = TreasureSimEnv(ticks_per_step=12, max_steps=120)
    try:
        baseline = evaluate_policy(env, None, device, episodes=10, seed_base=1000)

        model = ActorCritic(obs_dim=11, act_dim=len(ACTIONS), hidden=128).to(device)
        opt = optim.Adam(model.parameters(), lr=3e-4)
        gamma, lam, clip_eps = 0.99, 0.95, 0.2
        curve: list[dict[str, Any]] = []

        obs, _ = env.reset(0)
        ep_num = 0
        for upd in range(updates):
            buf_obs, buf_act, buf_logp, buf_rew, buf_done, buf_val = [], [], [], [], [], []
            for _ in range(rollout_steps):
                x = torch.from_numpy(_norm_obs(obs)).unsqueeze(0).to(device)
                with torch.no_grad():
                    logits, val = model(x)
                    dist = torch.distributions.Categorical(logits=logits)
                    act = dist.sample()
                    logp = dist.log_prob(act)
                next_obs, rew, done, _st = env.step(int(act.item()))
                buf_obs.append(_norm_obs(obs))
                buf_act.append(int(act.item()))
                buf_logp.append(float(logp.item()))
                buf_rew.append(float(rew))
                buf_done.append(float(done))
                buf_val.append(float(val.item()))
                obs = next_obs
                if done:
                    ep_num += 1
                    obs, _ = env.reset(ep_num)

            with torch.no_grad():
                _, last_v = model(torch.from_numpy(_norm_obs(obs)).unsqueeze(0).to(device))
                last_v_f = float(last_v.item())

            adv = np.zeros(rollout_steps, dtype=np.float32)
            gae = 0.0
            for t in reversed(range(rollout_steps)):
                nv = last_v_f if t == rollout_steps - 1 else buf_val[t + 1]
                mask = 1.0 - buf_done[t]
                delta = buf_rew[t] + gamma * nv * mask - buf_val[t]
                gae = delta + gamma * lam * mask * gae
                adv[t] = gae
            ret = adv + np.asarray(buf_val, dtype=np.float32)
            adv_t = torch.from_numpy((adv - adv.mean()) / (adv.std() + 1e-8)).to(device)
            ret_t = torch.from_numpy(ret).to(device)
            obs_t = torch.from_numpy(np.asarray(buf_obs, dtype=np.float32)).to(device)
            act_t = torch.tensor(buf_act, dtype=torch.long, device=device)
            old_lp_t = torch.tensor(buf_logp, dtype=torch.float32, device=device)

            for _ in range(4):
                logits, vals = model(obs_t)
                dist = torch.distributions.Categorical(logits=logits)
                lp = dist.log_prob(act_t)
                ratio = torch.exp(lp - old_lp_t)
                s1 = ratio * adv_t
                s2 = torch.clamp(ratio, 1.0 - clip_eps, 1.0 + clip_eps) * adv_t
                pi_loss = -torch.min(s1, s2).mean()
                v_loss = 0.5 * ((vals - ret_t) ** 2).mean()
                ent = dist.entropy().mean()
                loss = pi_loss + v_loss - 0.02 * ent
                opt.zero_grad()
                loss.backward()
                opt.step()

            if (upd + 1) % 7 == 0 or upd == updates - 1:
                ev = evaluate_policy(env, model, device, episodes=5, seed_base=2000 + upd)
                curve.append({"update": upd + 1, "mean_return": ev["mean_return"], "mean_chests": ev["mean_chests_collected"], "win_rate": ev["win_rate"]})

        trained = evaluate_policy(env, model, device, episodes=10, seed_base=1000)
        peak_vram_mib = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 2) if device.type == "cuda" else 0.0
        report = {
            "device": str(device),
            "gpu_name": torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu",
            "updates": updates,
            "rollout_steps": rollout_steps,
            "total_env_steps": updates * rollout_steps,
            "elapsed_s": round(time.monotonic() - t0, 2),
            "peak_vram_mib": peak_vram_mib,
            "baseline_random": baseline,
            "trained_ppo": trained,
            "learning_curve": curve,
            "improved_return": trained["mean_return"] >= baseline["mean_return"],
        }
        if write_eval:
            os.makedirs(os.path.dirname(EVAL_OUT), exist_ok=True)
            with open(EVAL_OUT, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
        return report
    finally:
        env.close()


def main() -> int:
    rep = train_ppo()
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
