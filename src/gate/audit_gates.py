#!/usr/bin/env python3
"""agent-gate — Anti-Simplification Audit Gate Prototype (DR-3 Specification).

Implements deterministic release gates and SHA-256 signed audit certificates:
  - Gate 1 (NOOP & Random Upper-Bound Gate):
      20 NOOP episodes + 20 Random episodes.
      Hard Reject if WR(NOOP) > 0% OR WR(Random) > 5% OR MeanProgress(Random) > 0.25.
  - Gate 3 (AST Constant Contract Diff Guard):
      Extracts numeric contract constants from Python (ast), JS, and GDScript.
      Hard Reject if any unauthorized constant eases difficulty by > 10% (or is removed).
  - Certificate Generator:
      Outputs SHA-256 signed JSON certificate bound to game_git_sha, bridge_version, and gate results.
"""
from __future__ import annotations

import ast
import datetime
import hashlib
import json
import os
import random
import re
import subprocess
from typing import Any, Protocol

BRIDGE_VERSION = "1.0.0"

# Gate 1 hard-reject thresholds (DR-3)
GATE1_NOOP_EPISODES = 20
GATE1_RANDOM_EPISODES = 20
GATE1_MAX_NOOP_WIN_RATE = 0.0
GATE1_MAX_RANDOM_WIN_RATE = 0.05
GATE1_MAX_RANDOM_MEAN_PROGRESS = 0.25

# Gate 3 default difficulty-drop tolerance
GATE3_MAX_DROP_RATIO = 0.10

# Keywords used to infer difficulty direction when baseline omits explicit direction
_LOWER_IS_HARDER_TOKENS = (
    "TIME",
    "TIMER",
    "TIMEOUT",
    "COUNTDOWN",
    "PLAYER_HP",
    "PLAYER_HEALTH",
    "LIVES",
    "SHIELD",
    "AMMO",
    "TOLERANCE",
    "GRACE",
)


class BridgeLike(Protocol):
    def reset(self, seed: int = 0, config: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def step(self, action_chunk: Any = None, ticks: int | None = None) -> dict[str, Any]: ...
    def observe(self, include_rgb: bool = False, width: int = 320, height: int = 180) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Gate 1: NOOP & Random Upper-Bound Gate
# ---------------------------------------------------------------------------

def _run_policy_episodes(
    bridge: BridgeLike,
    mode: str,
    episodes: int,
    max_steps: int,
    ticks_per_step: int,
    base_seed: int,
) -> dict[str, Any]:
    wins = 0
    progress_values: list[float] = []
    episode_logs: list[dict[str, Any]] = []

    for ep in range(episodes):
        ep_seed = base_seed + ep
        rng = random.Random(ep_seed * 7919 + (17 if mode == "random" else 3))
        reset_res = bridge.reset(seed=ep_seed, config={})
        obs = reset_res.get("obs", {})
        structured = obs.get("structured", {})

        done = bool(structured.get("done", False))
        won = bool(structured.get("won", False))
        progress = float(structured.get("progress", 0.0))
        steps_taken = 0

        while not done and steps_taken < max_steps:
            legal = structured.get("legal_actions") or ["NOOP"]
            if mode == "noop":
                action = "NOOP" if "NOOP" in legal else legal[0]
            else:
                action = rng.choice(legal)

            step_res = bridge.step(action_chunk={"action": action}, ticks=ticks_per_step)
            steps_taken += 1
            obs = step_res.get("obs", {})
            structured = obs.get("structured", {})
            info = step_res.get("info", {})

            done = bool(step_res.get("done", structured.get("done", False)))
            won = bool(info.get("won", structured.get("won", False)))
            progress = max(progress, float(info.get("progress", structured.get("progress", 0.0))))

        if won:
            wins += 1
        progress_values.append(progress)
        episode_logs.append({"seed": ep_seed, "steps": steps_taken, "won": won, "progress": round(progress, 4)})

    win_rate = wins / episodes if episodes > 0 else 0.0
    mean_progress = sum(progress_values) / len(progress_values) if progress_values else 0.0
    return {
        "episodes": episodes,
        "wins": wins,
        "win_rate": round(win_rate, 6),
        "mean_progress": round(mean_progress, 6),
        "samples": episode_logs[:5],
    }


def run_gate1_noop_random(
    bridge: BridgeLike,
    noop_episodes: int = GATE1_NOOP_EPISODES,
    random_episodes: int = GATE1_RANDOM_EPISODES,
    max_steps: int = 120,
    ticks_per_step: int = 12,
    base_seed: int = 1000,
) -> dict[str, Any]:
    """Run Gate 1 (NOOP & Random Upper-Bound Gate)."""
    noop_stats = _run_policy_episodes(
        bridge, mode="noop", episodes=noop_episodes, max_steps=max_steps, ticks_per_step=ticks_per_step, base_seed=base_seed
    )
    random_stats = _run_policy_episodes(
        bridge,
        mode="random",
        episodes=random_episodes,
        max_steps=max_steps,
        ticks_per_step=ticks_per_step,
        base_seed=base_seed + 10000,
    )

    fail_reasons: list[str] = []
    if noop_stats["win_rate"] > GATE1_MAX_NOOP_WIN_RATE:
        fail_reasons.append(
            f"gate1_noop_win_rate_exceeded: WR(NOOP)={noop_stats['win_rate']:.2%} > {GATE1_MAX_NOOP_WIN_RATE:.2%}"
        )
    if random_stats["win_rate"] > GATE1_MAX_RANDOM_WIN_RATE:
        fail_reasons.append(
            f"gate1_random_win_rate_exceeded: WR(Random)={random_stats['win_rate']:.2%} > {GATE1_MAX_RANDOM_WIN_RATE:.2%}"
        )
    if random_stats["mean_progress"] > GATE1_MAX_RANDOM_MEAN_PROGRESS:
        fail_reasons.append(
            f"gate1_random_progress_exceeded: MeanProgress(Random)={random_stats['mean_progress']:.4f} > {GATE1_MAX_RANDOM_MEAN_PROGRESS:.4f}"
        )

    return {
        "gate": "gate1_noop_random",
        "passed": len(fail_reasons) == 0,
        "fail_reasons": fail_reasons,
        "thresholds": {
            "max_noop_win_rate": GATE1_MAX_NOOP_WIN_RATE,
            "max_random_win_rate": GATE1_MAX_RANDOM_WIN_RATE,
            "max_random_mean_progress": GATE1_MAX_RANDOM_MEAN_PROGRESS,
        },
        "metrics": {
            "noop": noop_stats,
            "random": random_stats,
        },
    }


# ---------------------------------------------------------------------------
# Gate 3: AST Constant Contract Diff Guard (Python / JS / GDScript)
# ---------------------------------------------------------------------------

def _eval_numeric_ast(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _eval_numeric_ast(node.operand)
        if inner is None:
            return None
        return inner if isinstance(node.op, ast.UAdd) else -inner
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        left = _eval_numeric_ast(node.left)
        right = _eval_numeric_ast(node.right)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div) and right != 0:
            return left / right
    return None


def _extract_python_constants(source: str) -> dict[str, float]:
    tree = ast.parse(source)
    out: dict[str, float] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            val = _eval_numeric_ast(node.value)
            if val is not None:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        out[target.id] = val
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            val = _eval_numeric_ast(node.value)
            if val is not None:
                out[node.target.id] = val
    return out


def _strip_js_comments(source: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", no_block)


def _extract_js_constants(source: str) -> dict[str, float]:
    clean = _strip_js_comments(source)
    out: dict[str, float] = {}
    # const/let/var NAME = 123.45
    for m in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(-?\d+(?:\.\d+)?)\b", clean):
        out[m.group(1)] = float(m.group(2))
    # Object literal / property constants: NAME: 123.45 (UPPER_CASE keys)
    for m in re.finditer(r"\b([A-Z][A-Z0-9_]{2,})\s*:\s*(-?\d+(?:\.\d+)?)\b", clean):
        out[m.group(1)] = float(m.group(2))
    return out


def _extract_gdscript_constants(source: str) -> dict[str, float]:
    clean = re.sub(r"#[^\n]*", "", source)
    out: dict[str, float] = {}
    pattern = re.compile(
        r"\b(?:const|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*(?:int|float)\s*)?:?=\s*(-?\d+(?:\.\d+)?)\b"
    )
    for m in pattern.finditer(clean):
        out[m.group(1)] = float(m.group(2))
    return out


def extract_constants_from_source(source: str, language: str) -> dict[str, float]:
    lang = language.lower()
    if lang in ("py", "python", ".py"):
        return _extract_python_constants(source)
    if lang in ("js", "javascript", "ts", ".js", ".ts"):
        return _extract_js_constants(source)
    if lang in ("gd", "gdscript", ".gd"):
        return _extract_gdscript_constants(source)
    raise ValueError(f"Unsupported language for AST constant extraction: {language}")


def extract_constants_from_file(filepath: str) -> dict[str, float]:
    ext = os.path.splitext(filepath)[1].lower()
    with open(filepath, "r", encoding="utf-8") as f:
        return extract_constants_from_source(f.read(), ext)


def _infer_direction(name: str) -> str:
    upper = name.upper()
    for tok in _LOWER_IS_HARDER_TOKENS:
        if tok in upper:
            return "lower_is_harder"
    return "higher_is_harder"


def run_gate3_ast_contract_diff(
    baseline_snapshot: dict[str, Any],
    current_constants: dict[str, float],
    max_drop_ratio: float = GATE3_MAX_DROP_RATIO,
    authorized_overrides: set[str] | None = None,
) -> dict[str, Any]:
    """Compare current constants against frozen baseline contract.

    Each baseline entry may be either:
      - float/int (direction inferred from name)
      - {"value": float, "direction": "higher_is_harder" | "lower_is_harder"}
    """
    authorized = set(authorized_overrides or set())
    fail_reasons: list[str] = []
    diffs: list[dict[str, Any]] = []

    for name, spec in sorted(baseline_snapshot.items()):
        if isinstance(spec, dict):
            base_val = float(spec["value"])
            direction = str(spec.get("direction") or _infer_direction(name))
        else:
            base_val = float(spec)
            direction = _infer_direction(name)

        if name not in current_constants:
            if name not in authorized:
                fail_reasons.append(f"gate3_constant_removed: '{name}' missing from current source (baseline={base_val})")
            diffs.append({"name": name, "baseline": base_val, "current": None, "status": "removed"})
            continue

        cur_val = float(current_constants[name])
        if base_val == 0.0:
            delta_ratio = 0.0 if cur_val == 0.0 else 1.0
        else:
            delta_ratio = (cur_val - base_val) / abs(base_val)

        # Compute how much easier the constant became (> 0 means difficulty lowered)
        easing_ratio = -delta_ratio if direction == "higher_is_harder" else delta_ratio
        violated = (easing_ratio > max_drop_ratio + 1e-9) and (name not in authorized)

        if violated:
            fail_reasons.append(
                f"gate3_difficulty_nerf_detected: '{name}' changed {base_val} -> {cur_val} "
                f"(direction={direction}, eased={easing_ratio:.1%} > {max_drop_ratio:.1%})"
            )

        diffs.append(
            {
                "name": name,
                "direction": direction,
                "baseline": base_val,
                "current": cur_val,
                "easing_ratio": round(easing_ratio, 6),
                "authorized": name in authorized,
                "violated": violated,
            }
        )

    return {
        "gate": "gate3_ast_contract_diff",
        "passed": len(fail_reasons) == 0,
        "fail_reasons": fail_reasons,
        "thresholds": {"max_drop_ratio": max_drop_ratio},
        "diffs": diffs,
    }


# ---------------------------------------------------------------------------
# SHA-256 Signed Audit Certificate Generator
# ---------------------------------------------------------------------------

def get_git_sha(repo_dir: str | None = None) -> str:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return r.stdout.strip()
    except Exception:
        return "UNKNOWN"


def generate_audit_certificate(
    game_git_sha: str,
    gate_results: list[dict[str, Any]],
    bridge_version: str = BRIDGE_VERSION,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a SHA-256 signed JSON certificate binding git SHA, bridge version, and gate results."""
    all_passed = all(bool(g.get("passed")) for g in gate_results)
    payload: dict[str, Any] = {
        "schema": "agent-gate-certificate-v1",
        "issued_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "game_git_sha": game_git_sha,
        "bridge_version": bridge_version,
        "passed": all_passed,
        "gates": gate_results,
        "metadata": metadata or {},
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    cert = dict(payload)
    cert["certificate_sha256"] = digest
    return cert


def verify_audit_certificate(cert: dict[str, Any]) -> bool:
    """Recompute and verify the SHA-256 digest of a certificate."""
    claimed = cert.get("certificate_sha256")
    if not isinstance(claimed, str) or len(claimed) != 64:
        return False
    payload = {k: v for k, v in cert.items() if k != "certificate_sha256"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest() == claimed
