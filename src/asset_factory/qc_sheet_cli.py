#!/usr/bin/env python3
"""Host CLI wrapper for the Blender 4.5 headless 6-view Tier-2 diagnostic sheet.

Locks the render to the AMD iGPU (default renderD129) with zero X11/Wayland dependency:
  * DISPLAY / WAYLAND_DISPLAY are removed from the child environment
  * MESA_VK_DEVICE_SELECT is set to the requested iGPU render node
  * blender_qc_sheet.py disables every CUDA/OPTIX/HIP/ONEAPI compute device, so the
    RTX 5080 (gpu-lease owned) and the AMD R9700 inference GPU are never used.

Usage:
  python3 src/asset_factory/qc_sheet_cli.py --input model.glb --out qc_sheet.jpg \
      [--report qc_sheet_report.json] [--cell 512] [--quality 90] [--igpu-node renderD129]

Exit codes: 0 sheet written, 1 runtime error.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

DEFAULT_BLENDER = os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender")
SHEET_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "blender_qc_sheet.py")
DEFAULT_IGPU_NODE = os.environ.get("QC_SHEET_IGPU_NODE", "renderD129")


def build_env(igpu_node: str | None) -> dict[str, str]:
    env = os.environ.copy()
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
        env.pop(var, None)
    if igpu_node:
        env["MESA_VK_DEVICE_SELECT"] = igpu_node
    return env


def render_sheet(
    input_path: str,
    out_path: str,
    report_path: str | None = None,
    cell: int = 512,
    quality: int = 90,
    blender_bin: str = DEFAULT_BLENDER,
    igpu_node: str | None = DEFAULT_IGPU_NODE,
    gpu_backend: str | None = None,
    diagnostic_pose: bool = True,
    timeout: int = 600,
) -> tuple[int, dict[str, Any] | None, str, str]:
    """Render the 6-view contact sheet headlessly. Returns (rc, report, stdout, stderr)."""
    if not os.path.isfile(blender_bin):
        return 1, None, "", f"Blender binary not found: {blender_bin}"
    if not os.path.isfile(input_path):
        return 1, None, "", f"Input 3D asset not found: {input_path}"

    abs_in = os.path.abspath(input_path)
    abs_out = os.path.abspath(out_path)
    abs_rep = os.path.abspath(report_path) if report_path else os.path.splitext(abs_out)[0] + "_report.json"
    os.makedirs(os.path.dirname(abs_out) or ".", exist_ok=True)
    for stale in (abs_out, abs_rep):
        if os.path.exists(stale):
            os.remove(stale)

    cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
    ]
    if gpu_backend:
        cmd += ["--gpu-backend", gpu_backend]
    cmd += [
        "--python",
        SHEET_SCRIPT,
        "--",
        "--input",
        abs_in,
        "--out",
        abs_out,
        "--report",
        abs_rep,
        "--cell",
        str(int(cell)),
        "--quality",
        str(int(quality)),
        "--igpu-node",
        igpu_node or "none",
    ]
    if not diagnostic_pose:
        cmd += ["--no-diagnostic-pose"]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=build_env(igpu_node))

    report: dict[str, Any] | None = None
    if os.path.isfile(abs_rep):
        try:
            with open(abs_rep, "r", encoding="utf-8") as f:
                report = json.load(f)
        except Exception:  # noqa: BLE001
            report = None

    if proc.returncode != 0 or not os.path.isfile(abs_out):
        rc = proc.returncode if proc.returncode != 0 else 1
        return rc, report, proc.stdout, proc.stderr
    return 0, report, proc.stdout, proc.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tier-2 6-view diagnostic contact sheet renderer (Blender 4.5 headless, AMD iGPU)")
    ap.add_argument("--input", required=True, help="Path to 3D asset (.glb, .gltf, .obj, .fbx)")
    ap.add_argument("--out", required=True, help="Output JPEG contact sheet path")
    ap.add_argument("--report", help="JSON report path (default: <out>_report.json)")
    ap.add_argument("--cell", type=int, default=512, help="Cell edge px (default 512 -> 1536x1024)")
    ap.add_argument("--quality", type=int, default=90, help="JPEG quality (default 90)")
    ap.add_argument("--blender", default=DEFAULT_BLENDER, help="Blender executable")
    ap.add_argument("--igpu-node", default=DEFAULT_IGPU_NODE, help="AMD iGPU render node (default renderD129; 'none' to leave env alone)")
    ap.add_argument("--gpu-backend", default=None, help="Optional Blender GPU backend: opengl | vulkan")
    ap.add_argument("--no-diagnostic-pose", action="store_true", help="Skip the rig stress pose")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args(argv)

    rc, report, stdout, stderr = render_sheet(
        input_path=args.input,
        out_path=args.out,
        report_path=args.report,
        cell=args.cell,
        quality=args.quality,
        blender_bin=args.blender,
        igpu_node=None if args.igpu_node in ("", "none") else args.igpu_node,
        gpu_backend=args.gpu_backend,
        diagnostic_pose=not args.no_diagnostic_pose,
        timeout=args.timeout,
    )
    if report is None:
        detail = (stderr or stdout).strip()
        print(detail[:2000] if detail else f"sheet render failed rc={rc}", file=sys.stderr)
        return rc or 1

    summary = {
        "ok": bool(report.get("ok")),
        "sheet": report.get("sheet"),
        "sheet_px": report.get("layout", {}).get("sheet_px"),
        "engine": report.get("render", {}).get("engine"),
        "render_seconds": report.get("render", {}).get("total_seconds"),
        "overall_variance": report.get("sheet_stats", {}).get("overall", {}).get("variance"),
        "cells": report.get("sheet_stats", {}).get("cells"),
        "device_policy": report.get("device_policy"),
        "report": os.path.abspath(args.report) if args.report else os.path.splitext(args.out)[0] + "_report.json",
    }
    print(json.dumps(summary, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
