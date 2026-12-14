#!/usr/bin/env python3
"""Module M-B: Video-to-3D Motion Capture Adapter (GVHMR + Godot Humanoid NLA Retarget, P3-2).

Safety & Scheduling Contracts:
  1. Never modifies /mnt/c/ai_models/motion/gvhmr/ or /mnt/c/ai_tools/3dgen/.
  2. Every GPU GVHMR inference runs via:
       gpu-lease run --class BATCH --tag 3d-factory:<asset_id>:mocap -- ...
  3. Chains `motion_retarget.retarget_motion(..., clean_foot_sliding=True)` and
     `merge_animation_clips(...)` into the character's NLA tracks, then refreshes `preview.mp4`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
GVHMR_MODELS_DIR = os.environ.get("GVHMR_MODELS_DIR", "/mnt/c/ai_models/motion/gvhmr")
GVHMR_VENV_PY = os.environ.get("GVHMR_VENV_PY", "/mnt/c/ai_tools/gvhmr/venv/bin/python")
GVHMR_RUNNER = os.environ.get("GVHMR_RUNNER", "/mnt/c/ai_tools/gvhmr/repo/tools/demo/demo.py")
SUPPORTED_VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi")


def _sanitize_tag(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip()).strip("_")
    return clean[:48] or "mocap"


def probe_gvhmr_environment() -> dict[str, Any]:
    """Read-only inventory of local GVHMR weights and runner/venv availability."""
    ckpt = os.path.join(GVHMR_MODELS_DIR, "gvhmr", "gvhmr_siga24_release.ckpt")
    subdirs = {
        name: os.path.isdir(os.path.join(GVHMR_MODELS_DIR, name))
        for name in ("gvhmr", "hmr2", "vitpose", "yolo")
    }
    weights_ready = os.path.isfile(ckpt) and all(subdirs.values())
    venv_ready = os.path.isfile(GVHMR_VENV_PY) and os.path.isfile(GVHMR_RUNNER)
    return {
        "models_dir": GVHMR_MODELS_DIR,
        "checkpoint": ckpt,
        "checkpoint_exists": os.path.isfile(ckpt),
        "subdirs": subdirs,
        "weights_ready": weights_ready,
        "venv_py": GVHMR_VENV_PY,
        "runner": GVHMR_RUNNER,
        "venv_ready": venv_ready,
        "offline_ready": weights_ready and venv_ready,
        "install_hint": (
            "GVHMR weights ready; install isolated venv at /mnt/c/ai_tools/gvhmr/venv to enable live video inference."
            if weights_ready and not venv_ready
            else "Ready" if (weights_ready and venv_ready) else f"Missing weights under {GVHMR_MODELS_DIR}"
        ),
    }


def build_mocap_command(
    *,
    asset_id: str,
    video_path: str,
    out_dir: str,
    static_cam: bool = True,
    lease_class: str = "BATCH",
    max_wait_s: int | None = 180,
) -> dict[str, Any]:
    """Construct the gpu-lease-wrapped GVHMR inference command."""
    if not video_path or not str(video_path).strip():
        raise ValueError("video_path is required")
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in SUPPORTED_VIDEO_EXTS:
        raise ValueError(f"Unsupported video extension '{ext}'; allowed: {SUPPORTED_VIDEO_EXTS}")

    tag_core = _sanitize_tag(asset_id)
    lease_tag = f"3d-factory:{tag_core}:mocap"
    abs_video = os.path.abspath(video_path)
    abs_out = os.path.abspath(out_dir)

    inner_cmd = [
        GVHMR_VENV_PY,
        GVHMR_RUNNER,
        "--video",
        abs_video,
        "--output_root",
        abs_out,
    ]
    if static_cam:
        inner_cmd.append("-s")

    cmd = [GPU_LEASE_BIN, "run", "--class", lease_class, "--tag", lease_tag]
    if max_wait_s is not None:
        cmd += ["--max-wait", str(int(max_wait_s))]
    cmd += ["--", *inner_cmd]

    return {
        "asset_id": asset_id,
        "video_path": abs_video,
        "out_dir": abs_out,
        "gpu_lease_tag": lease_tag,
        "lease_class": lease_class,
        "command": cmd,
    }


def extract_video_mocap(
    *,
    asset_id: str,
    char_glb: str,
    video_path: str,
    out_glb: str,
    clip_name: str = "mocap_clip",
    static_cam: bool = True,
    clean_foot_sliding: bool = True,
    dry_run: bool = False,
    fallback_motion_glb: str | None = None,
    timeout: int = 900,
) -> dict[str, Any]:
    """Extract 3D motion from video via GVHMR (or offline fallback) and pack into character NLA tracks."""
    if not os.path.isfile(char_glb):
        raise FileNotFoundError(f"Character GLB not found: {char_glb}")

    env_info = probe_gvhmr_environment()
    safe_clip = _sanitize_tag(clip_name or "mocap_clip")

    with tempfile.TemporaryDirectory(prefix="mocap_") as tmp:
        spec = build_mocap_command(
            asset_id=asset_id,
            video_path=video_path,
            out_dir=tmp,
            static_cam=static_cam,
        )
        if dry_run and not fallback_motion_glb:
            return {
                "ok": True,
                "dry_run": True,
                "clip_name": safe_clip,
                "env": env_info,
                **spec,
            }

        motion_source = fallback_motion_glb
        elapsed_s = 0.0
        if not motion_source:
            if not env_info["offline_ready"]:
                return {
                    "ok": False,
                    "dry_run": False,
                    "error": env_info["install_hint"],
                    "env": env_info,
                    **spec,
                }
            t0 = time.monotonic()
            proc = subprocess.run(spec["command"], capture_output=True, text=True, timeout=timeout)
            elapsed_s = round(time.monotonic() - t0, 2)
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "dry_run": False,
                    "returncode": proc.returncode,
                    "elapsed_s": elapsed_s,
                    "stderr_tail": (proc.stderr or proc.stdout)[-800:],
                    "env": env_info,
                    **spec,
                }
            for dp, _dns, fns in os.walk(tmp):
                for fn in sorted(fns):
                    if fn.lower().endswith((".glb", ".fbx", ".bvh")):
                        motion_source = os.path.join(dp, fn)
                        break
                if motion_source:
                    break
            if not motion_source:
                return {
                    "ok": False,
                    "dry_run": False,
                    "error": "GVHMR completed without producing a .glb/.fbx/.bvh motion file",
                    "env": env_info,
                    **spec,
                }

        from src.asset_factory.motion_retarget import retarget_motion
        from src.asset_factory.preview_video import render_preview_video

        merged_tmp = os.path.join(tmp, "merged_nla.glb")
        ret = retarget_motion(
            input_path=os.path.abspath(char_glb),
            out_glb=merged_tmp,
            make_loop=True,
            merge_clips=[f"{safe_clip}={os.path.abspath(motion_source)}"],
            clean_foot_sliding=clean_foot_sliding,
        )
        if not ret.get("ok") or not os.path.isfile(merged_tmp):
            return {"ok": False, "error": "motion_retarget failed", "retarget": ret, **spec}

        os.makedirs(os.path.dirname(os.path.abspath(out_glb)), exist_ok=True)
        shutil.copy2(merged_tmp, out_glb)

        preview_mp4 = os.path.join(os.path.dirname(os.path.abspath(out_glb)), "preview.mp4")
        preview_res = None
        try:
            preview_res = render_preview_video(out_glb, preview_mp4, mode="animate")
        except Exception as exc:
            preview_res = {"ok": False, "error": str(exc)}

        return {
            "ok": True,
            "dry_run": False,
            "clip_name": safe_clip,
            "out_glb": os.path.abspath(out_glb),
            "preview_mp4": preview_mp4 if (preview_res and preview_res.get("ok")) else None,
            "elapsed_s": elapsed_s,
            "retarget": ret,
            "preview": preview_res,
            "env": env_info,
            **spec,
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Module M-B: Video Mocap Adapter (GVHMR + NLA)")
    ap.add_argument("--probe", action="store_true", help="Print local GVHMR environment probe and exit")
    ap.add_argument("--asset-id", default="hero")
    ap.add_argument("--char-glb", default="")
    ap.add_argument("--video", default="")
    ap.add_argument("--out-glb", default="")
    ap.add_argument("--clip-name", default="mocap_clip")
    ap.add_argument("--fallback-motion", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.probe:
        print(json.dumps(probe_gvhmr_environment(), indent=2, ensure_ascii=False))
        return 0

    if not args.char_glb or not args.video or not args.out_glb:
        ap.error("--char-glb, --video, and --out-glb are required unless --probe is set")

    res = extract_video_mocap(
        asset_id=args.asset_id,
        char_glb=args.char_glb,
        video_path=args.video,
        out_glb=args.out_glb,
        clip_name=args.clip_name,
        dry_run=args.dry_run,
        fallback_motion_glb=args.fallback_motion,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
