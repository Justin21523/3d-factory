#!/usr/bin/env python3
"""CLI wrapper for Blender 4.5 LTS headless Tier-1 deterministic 3D QC Gate (9 hard gates).

Usage:
  python3 src/asset_factory/qc_cli.py --input model.glb --profile prop --out report.json [--config cfg.json]

Exit codes:
  0  QC passed
  2  QC failed (deterministic gate violation)
  1  Runtime / usage / Blender error
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
GATE_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "blender_qc_gate.py")


PROFILES = ("hero", "prop", "modular", "env")


def run_qc(
    input_path: str,
    out_path: str,
    profile: str = "prop",
    config_path: str | None = None,
    blender_bin: str = DEFAULT_BLENDER,
    timeout: int = 300,
    asset_class: str = "master",
    rig_type: str = "humanoid",
    allow_open_surface: bool = False,
) -> tuple[int, dict[str, Any] | None, str, str]:
    """Run headless Blender QC gate and return (exit_code, report_dict, stdout, stderr)."""
    if not os.path.isfile(blender_bin):
        return 1, None, "", f"Blender binary not found: {blender_bin}"
    if not os.path.isfile(input_path):
        return 1, None, "", f"Input 3D asset not found: {input_path}"
    if config_path and not os.path.isfile(config_path):
        return 1, None, "", f"Config JSON not found: {config_path}"

    abs_in = os.path.abspath(input_path)
    abs_out = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)

    # Remove stale report so we never mistake an old run for current results
    if os.path.exists(abs_out):
        os.remove(abs_out)

    cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        GATE_SCRIPT,
        "--",
        "--input",
        abs_in,
        "--profile",
        profile,
        "--out",
        abs_out,
        "--asset-class",
        asset_class,
        "--rig-type",
        rig_type,
    ]
    if allow_open_surface:
        cmd.append("--allow-open-surface")
    if config_path:
        cmd += ["--config", os.path.abspath(config_path)]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

    if not os.path.isfile(abs_out):
        rc = proc.returncode if proc.returncode != 0 else 1
        return rc, None, proc.stdout, proc.stderr

    with open(abs_out, "r", encoding="utf-8") as f:
        report = json.load(f)

    passed = bool(report.get("passed"))
    return (0 if passed else 2), report, proc.stdout, proc.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tier-1 deterministic 3D geometry QC gate CLI (Blender 4.5 headless)")
    ap.add_argument("--input", required=True, help="Path to 3D asset (.glb, .gltf, .obj, .fbx)")
    ap.add_argument(
        "--profile",
        choices=list(PROFILES),
        default="prop",
        help="Budget profile: hero <=35000 (cap 50000), prop <=10000, modular <=4000 (env = legacy alias) (default: prop)",
    )
    ap.add_argument("--out", required=True, help="Path to write JSON QC report")
    ap.add_argument("--config", help="Optional JSON config overriding profile thresholds")
    ap.add_argument(
        "--asset-class",
        choices=["master", "web"],
        default="master",
        help="master: forbid Draco/Meshopt/Quantization extensions (Godot/Unity safe). web: allow.",
    )
    ap.add_argument(
        "--rig-type",
        choices=["humanoid", "generic"],
        default="humanoid",
        help="humanoid (default) or generic (non-humanoid arbitrary bone count/names, still enforces G7 <=4 influences)",
    )
    ap.add_argument(
        "--allow-open-surface",
        action="store_true",
        help="Allow clean open boundary edges (foliage/trees/coral) while still rejecting >2-face non-manifold edges.",
    )
    ap.add_argument("--blender", default=DEFAULT_BLENDER, help=f"Blender executable (default: {DEFAULT_BLENDER})")
    ap.add_argument("--timeout", type=int, default=300, help="Subprocess timeout in seconds (default: 300)")
    args = ap.parse_args(argv)

    rc, report, stdout, stderr = run_qc(
        input_path=args.input,
        out_path=args.out,
        profile=args.profile,
        config_path=args.config,
        blender_bin=args.blender,
        timeout=args.timeout,
        asset_class=args.asset_class,
        rig_type=args.rig_type,
        allow_open_surface=args.allow_open_surface,
    )

    if report is None:
        if stderr:
            print(stderr.strip(), file=sys.stderr)
        elif stdout:
            print(stdout.strip(), file=sys.stderr)
        return rc

    summary = {
        "passed": report["passed"],
        "profile": report["profile"],
        "profile_resolved": report.get("profile_resolved", report["profile"]),
        "asset_class": report.get("asset_class", "master"),
        "tris": report["metrics"]["total_tris"],
        "gate_summary": report.get("gate_summary"),
        "fail_reasons": report["fail_reasons"],
        "warnings": report["warnings"],
        "report": os.path.abspath(args.out),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
