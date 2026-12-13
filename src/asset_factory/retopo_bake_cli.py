#!/usr/bin/env python3
"""CLI wrapper for src/asset_factory/retopo_bake.py with mandatory gpu-lease for GPU bakes.

- GPU bake mode (default): wraps headless Blender inside
  `gpu-lease run --class BATCH --tag 3d-factory:bake -- blender ...`
- `--cpu-fallback`: skips gpu-lease and runs Cycles CPU bake directly (ideal for CI/tests).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
BAKE_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "retopo_bake.py")


def build_retopo_bake_command(
    *,
    input_path: str,
    out_dir: str,
    profile: str = "prop",
    target_tris: int = 0,
    tex_size: int = 1024,
    cpu_fallback: bool = False,
    web_derivative: bool = False,
    report_path: str = "",
    blender_bin: str = DEFAULT_BLENDER,
    gpu_lease_bin: str = GPU_LEASE_BIN,
    lease_tag: str = "3d-factory:bake",
) -> list[str]:
    blender_cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        BAKE_SCRIPT,
        "--",
        "--input",
        os.path.abspath(input_path),
        "--out-dir",
        os.path.abspath(out_dir),
        "--profile",
        profile,
        "--target-tris",
        str(int(target_tris)),
        "--tex-size",
        str(int(tex_size)),
    ]
    if cpu_fallback:
        blender_cmd.append("--cpu-fallback")
    if web_derivative:
        blender_cmd.append("--web-derivative")
    if report_path:
        blender_cmd += ["--report", os.path.abspath(report_path)]

    if cpu_fallback:
        return blender_cmd
    return [gpu_lease_bin, "run", "--class", "BATCH", "--tag", lease_tag, "--", *blender_cmd]


def run_retopo_bake(
    input_path: str,
    out_dir: str,
    *,
    profile: str = "prop",
    target_tris: int = 0,
    tex_size: int = 1024,
    cpu_fallback: bool = False,
    web_derivative: bool = False,
    report_path: str = "",
    blender_bin: str = DEFAULT_BLENDER,
    timeout: int = 600,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any] | None, str, str]:
    cmd = build_retopo_bake_command(
        input_path=input_path,
        out_dir=out_dir,
        profile=profile,
        target_tris=target_tris,
        tex_size=tex_size,
        cpu_fallback=cpu_fallback,
        web_derivative=web_derivative,
        report_path=report_path,
        blender_bin=blender_bin,
    )
    if dry_run:
        return 0, {"dry_run": True, "command": cmd, "uses_gpu_lease": not cpu_fallback}, "", ""

    if not os.path.isfile(input_path):
        return 1, None, "", f"Input asset not found: {input_path}"
    if not os.path.isfile(blender_bin):
        return 1, None, "", f"Blender binary not found: {blender_bin}"

    rep_file = os.path.abspath(report_path) if report_path else os.path.join(os.path.abspath(out_dir), "retopo_bake_report.json")
    os.makedirs(os.path.dirname(rep_file), exist_ok=True)
    if os.path.exists(rep_file):
        os.remove(rep_file)

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 or not os.path.isfile(rep_file):
        return proc.returncode or 1, None, proc.stdout, proc.stderr

    with open(rep_file, "r", encoding="utf-8") as f:
        return 0, json.load(f), proc.stdout, proc.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Retopology, UV, Cycles PBR bake & dual-track GLB CLI")
    ap.add_argument("--input", required=True, help="High-poly input 3D asset")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--profile", choices=["hero", "prop", "modular"], default="prop")
    ap.add_argument("--target-tris", type=int, default=0)
    ap.add_argument("--tex-size", type=int, default=1024)
    ap.add_argument("--cpu-fallback", action="store_true", help="Run Cycles CPU bake without gpu-lease")
    ap.add_argument("--web-derivative", action="store_true", help="Emit .web.glb if @gltf-transform/cli exists")
    ap.add_argument("--report", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--blender", default=DEFAULT_BLENDER)
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args(argv)

    rc, report, stdout, stderr = run_retopo_bake(
        input_path=args.input,
        out_dir=args.out_dir,
        profile=args.profile,
        target_tris=args.target_tris,
        tex_size=args.tex_size,
        cpu_fallback=args.cpu_fallback,
        web_derivative=args.web_derivative,
        report_path=args.report,
        blender_bin=args.blender,
        timeout=args.timeout,
        dry_run=args.dry_run,
    )
    if report is None:
        if stderr:
            print(stderr.strip(), file=sys.stderr)
        elif stdout:
            print(stdout.strip(), file=sys.stderr)
        return rc
    print(json.dumps(report, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
