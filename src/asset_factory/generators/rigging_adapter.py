#!/usr/bin/env python3
"""Read-only SkinTokens Auto-Rigging Adapter with gpu-lease & LBS Hardening (P2-4B).

Contracts:
  1. Never modifies /mnt/c/ai_models/ or /mnt/c/ai_tools/media/asset3d/.
  2. Runs ComfyUI `wf_rig` (SkinTokensLoader + SkinTokensRig) inside a short-lived
     subprocess wrapped with `gpu-lease run --class HIGH --tag 3d-factory:<asset_id>:rig -- ...`
     (HIGH prevents gpu-lease self-preemption on `comfy_queue_nonempty`).
  3. Automatically chains `skinning_harden.harden_skinning()` so the output GLB satisfies
     LBS <= 4 bone influences/vertex, normalized weights, and `use_deform_preserve_volume=False`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any

GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
ASSET3D_PATH = os.environ.get("ASSET3D_BIN", "/mnt/c/ai_tools/media/asset3d/asset3d.py")


def _sanitize_tag(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip()).strip("_")
    return clean[:48] or "hero"


def build_rigging_command(
    *,
    asset_id: str,
    input_glb: str,
    out_glb: str,
    work_dir: str,
    lease_class: str = "HIGH",
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Construct the gpu-lease-wrapped SkinTokens worker command."""
    abs_in = os.path.abspath(input_glb)
    abs_out = os.path.abspath(out_glb)
    abs_work = os.path.abspath(work_dir)
    tag_core = _sanitize_tag(asset_id)
    lease_tag = f"3d-factory:{tag_core}:rig"

    inner_cmd = [
        sys.executable,
        os.path.realpath(__file__),
        "--_worker-rig",
        "--input",
        abs_in,
        "--out",
        abs_out,
        "--work-dir",
        abs_work,
        "--tag",
        tag_core,
    ]
    cmd = [
        GPU_LEASE_BIN,
        "run",
        "--class",
        lease_class,
        "--tag",
        lease_tag,
    ]
    if max_wait_s is not None:
        cmd += ["--max-wait", str(int(max_wait_s))]
    cmd += ["--", *inner_cmd]

    return {
        "asset_id": asset_id,
        "engine": "skintokens",
        "gpu_lease_tag": lease_tag,
        "lease_class": lease_class,
        "input_glb": abs_in,
        "out_glb": abs_out,
        "work_dir": abs_work,
        "command": cmd,
    }


def run_skintokens_rig(
    *,
    asset_id: str,
    input_glb: str,
    out_glb: str,
    work_dir: str,
    harden: bool = True,
    dry_run: bool = False,
    timeout: int = 1200,
) -> dict[str, Any]:
    """Run SkinTokens auto-rigging via gpu-lease and optionally chain skinning_harden."""
    spec = build_rigging_command(
        asset_id=asset_id,
        input_glb=input_glb,
        out_glb=out_glb,
        work_dir=work_dir,
    )
    if dry_run:
        return {"ok": True, "dry_run": True, "hardened": bool(harden), **spec}

    os.makedirs(spec["work_dir"], exist_ok=True)
    os.makedirs(os.path.dirname(spec["out_glb"]), exist_ok=True)
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"

    t0 = time.monotonic()
    proc = subprocess.run(spec["command"], capture_output=True, text=True, env=env, timeout=timeout)
    elapsed_s = round(time.monotonic() - t0, 2)

    if proc.returncode != 0 or not os.path.isfile(spec["out_glb"]):
        return {
            "ok": False,
            "dry_run": False,
            "returncode": proc.returncode,
            "elapsed_s": elapsed_s,
            "stderr_tail": proc.stderr[-1500:],
            "stdout_tail": proc.stdout[-1500:],
            **spec,
        }

    harden_report: dict[str, Any] | None = None
    final_glb = spec["out_glb"]
    if harden:
        from ..skinning_harden import harden_skinning

        hardened_path = os.path.splitext(spec["out_glb"])[0] + "_hardened.glb"
        harden_report = harden_skinning(spec["out_glb"], hardened_path)
        if os.path.isfile(hardened_path):
            final_glb = hardened_path

    return {
        "ok": True,
        "dry_run": False,
        "returncode": 0,
        "elapsed_s": elapsed_s,
        "final_glb": final_glb,
        "hardened": bool(harden and harden_report is not None),
        "harden_report": harden_report,
        **spec,
    }


def _load_asset3d_module() -> Any:
    spec = importlib.util.spec_from_file_location("legacy_asset3d_rig_ro", ASSET3D_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load read-only asset3d module from {ASSET3D_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _worker_rig(args: argparse.Namespace) -> int:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.makedirs(args.work_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)

    ns = _load_asset3d_module()
    try:
        ns.comfy_free()
    except Exception:
        pass

    in_3d_dir = os.path.join(ns.C_IN, "3d")
    os.makedirs(in_3d_dir, exist_ok=True)
    rel_name = f"p24b_{args.tag}.glb"
    shutil.copy2(args.input, os.path.join(in_3d_dir, rel_name))

    # SkinTokens 節點以 pygltflib 直接寫 <output>/p24b/<tag>_rigtmp.glb，不會自行建立子資料夾；
    # 資料夾不存在時每次都 FileNotFoundError，英雄角色只能退回 cage_fallback（無動作）。
    os.makedirs(os.path.join(ns.C_OUT, "p24b"), exist_ok=True)
    g = ns.wf_rig(f"3d/{rel_name}", f"p24b/{args.tag}")
    outs = ns.comfy_run(g, f"{args.tag}_skintokens", timeout=900)
    glb = ns.newest_with_ext(ns.out_files(outs), ".glb")
    if not glb:
        raise RuntimeError("SkinTokens ComfyUI workflow produced no .glb output")
    shutil.copy2(glb, args.out)
    try:
        ns.comfy_free()
    except Exception:
        pass
    print("SKINTOKENS_RIG_OK " + json.dumps({"out_glb": os.path.abspath(args.out)}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SkinTokens auto-rigging adapter (P2-4B)")
    ap.add_argument("--_worker-rig", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--asset-id", default="hero")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--work-dir", default="/tmp/3d_factory_rig")
    ap.add_argument("--tag", default="hero")
    ap.add_argument("--no-harden", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args._worker_rig:
        return _worker_rig(args)

    res = run_skintokens_rig(
        asset_id=args.asset_id,
        input_glb=args.input,
        out_glb=args.out,
        work_dir=args.work_dir,
        harden=not args.no_harden,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
