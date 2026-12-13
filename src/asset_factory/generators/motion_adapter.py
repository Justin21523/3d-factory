#!/usr/bin/env python3
"""Read-only motion3d Wrapper with Mandatory gpu-lease & Godot Humanoid Retargeting (P2-5D).

Contracts:
  1. Never modifies /mnt/c/ai_tools/media/motion3d/.
  2. Every GPU motion generation runs via:
       gpu-lease run --class BATCH --tag 3d-factory:<asset_id>:motion -- ...
  3. Chains `src.asset_factory.motion_retarget.retarget_motion()` to align bones to
     Godot 4.7 SkeletonProfileHumanoid, separate horizontal Root Motion, and blend `-loop`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
MOTION3D_BIN = os.environ.get("MOTION3D_BIN", "/mnt/c/ai_tools/media/motion3d/motion3d.py")


def _sanitize_tag(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip()).strip("_")
    return clean[:48] or "motion"


def build_motion_command(
    *,
    asset_id: str,
    char_glb: str,
    motion_prompt: str,
    name: str = "anim",
    engine: str = "hymotion",
    duration: float = 3.0,
    loop: bool = True,
    lease_class: str = "BATCH",
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Construct the gpu-lease-wrapped motion3d CLI command."""
    if not motion_prompt or not motion_prompt.strip():
        raise ValueError("motion_prompt is required")
    abs_char = os.path.abspath(char_glb)
    tag_core = _sanitize_tag(asset_id)
    lease_tag = f"3d-factory:{tag_core}:motion"

    inner_cmd = [
        sys.executable,
        MOTION3D_BIN,
        "--char",
        abs_char,
        "--text",
        motion_prompt.strip(),
        "--engine",
        engine,
        "--name",
        _sanitize_tag(name),
        "--duration",
        str(float(duration)),
        "--preview",
        "none",
    ]
    if loop:
        inner_cmd.append("--loop")

    cmd = [GPU_LEASE_BIN, "run", "--class", lease_class, "--tag", lease_tag]
    if max_wait_s is not None:
        cmd += ["--max-wait", str(int(max_wait_s))]
    cmd += ["--", *inner_cmd]

    return {
        "asset_id": asset_id,
        "engine": engine,
        "motion_prompt": motion_prompt.strip(),
        "gpu_lease_tag": lease_tag,
        "lease_class": lease_class,
        "char_glb": abs_char,
        "command": cmd,
    }


def generate_and_retarget_motion(
    *,
    asset_id: str,
    char_glb: str,
    motion_prompt: str,
    out_glb: str,
    name: str = "anim",
    engine: str = "hymotion",
    duration: float = 3.0,
    loop: bool = True,
    retarget: bool = True,
    dry_run: bool = False,
    timeout: int = 900,
) -> dict[str, Any]:
    """Run motion3d under gpu-lease and optionally retarget output to Godot SkeletonProfileHumanoid."""
    spec = build_motion_command(
        asset_id=asset_id,
        char_glb=char_glb,
        motion_prompt=motion_prompt,
        name=name,
        engine=engine,
        duration=duration,
        loop=loop,
    )
    if dry_run:
        return {"ok": True, "dry_run": True, "retargeted": bool(retarget), "out_glb": os.path.abspath(out_glb), **spec}

    os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"
    t0 = time.monotonic()
    proc = subprocess.run(spec["command"], capture_output=True, text=True, env=env, timeout=timeout)
    elapsed_s = round(time.monotonic() - t0, 2)

    if proc.returncode != 0:
        return {
            "ok": False,
            "dry_run": False,
            "returncode": proc.returncode,
            "elapsed_s": elapsed_s,
            "stderr_tail": proc.stderr[-1500:],
            "stdout_tail": proc.stdout[-1500:],
            **spec,
        }

    final_src = spec["char_glb"]
    if retarget:
        from ..motion_retarget import retarget_motion

        rep = retarget_motion(final_src, out_glb, separate_root=True, make_loop=loop)
        return {
            "ok": bool(rep.get("ok")),
            "dry_run": False,
            "elapsed_s": elapsed_s,
            "retargeted": True,
            "retarget_report": rep,
            "out_glb": os.path.abspath(out_glb),
            **spec,
        }
    return {"ok": True, "dry_run": False, "elapsed_s": elapsed_s, "retargeted": False, "out_glb": final_src, **spec}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="motion3d gpu-lease adapter with Godot retargeting (P2-5D)")
    ap.add_argument("--asset-id", required=True)
    ap.add_argument("--char", required=True)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engine", default="hymotion")
    ap.add_argument("--duration", type=float, default=3.0)
    ap.add_argument("--no-loop", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    res = generate_and_retarget_motion(
        asset_id=args.asset_id,
        char_glb=args.char,
        motion_prompt=args.prompt,
        out_glb=args.out,
        engine=args.engine,
        duration=args.duration,
        loop=not args.no_loop,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
