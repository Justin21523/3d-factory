#!/usr/bin/env python3
"""Read-only wrapper around legacy 3dgen/asset3d/motion3d CLIs with mandatory gpu-lease scheduling.

Contracts:
  1. Never modifies /mnt/c/ai_tools/ or /mnt/c/ai_models/.
  2. 100% of GPU jobs are wrapped via `gpu-lease run --class BATCH --tag 3d-factory:<job> -- ...`.
  3. Dual profile enforcement:
     - commercial: MIT-only mesh engines (trellis32, pixal3d, pixal3d_mv) and `--split off`
       (blocks CC-BY-NC sonata/p3sam and Tencent/NVIDIA/AGPL non-commercial engines).
     - research: full legacy engine matrix permitted with explicit non-commercial license metadata.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any

ASSET3D_BIN = os.environ.get("ASSET3D_BIN", "/mnt/c/ai_tools/media/asset3d/asset3d.py")
MOTION3D_BIN = os.environ.get("MOTION3D_BIN", "/mnt/c/ai_tools/media/motion3d/motion3d.py")
GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")
DEFAULT_OUT_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "artifacts", "legacy_3dgen")
)

COMMERCIAL_MESH_ENGINES = frozenset({"trellis32", "pixal3d", "pixal3d_mv"})
ALL_MESH_ENGINES = frozenset(
    {
        "trellis32",
        "trellis64",
        "pixal3d",
        "pixal3d_mv",
        "hunyuan21",
        "hunyuan2mv",
        "direct3d_s2",
        "partpacker",
        "partcrafter",
        "xpart",
        "holopart",
    }
)
MOTION_ENGINES = frozenset({"hymotion", "kimodo"})


class CommercialLicenseError(ValueError):
    """Raised when a non-commercial component is requested under the commercial profile."""


def _sanitize_tag(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_.:-]+", "_", name.strip()).strip("_")
    return clean[:48] or "job"


def build_asset3d_command(
    *,
    prompt: str | None = None,
    image: str | None = None,
    name: str | None = None,
    profile: str = "commercial",
    mesh_engine: str = "trellis32",
    split: str | None = None,
    views: str = "front",
    tris: int = 20000,
    out_dir: str = DEFAULT_OUT_ROOT,
    preview: str = "fast",
    motions: str = "",
    cloth: str = "off",
    extra_args: list[str] | None = None,
    job_tag: str | None = None,
    lease_class: str = "BATCH",
    max_wait_s: int | None = None,
) -> dict[str, Any]:
    """Validate profile license policy and construct a gpu-lease-wrapped asset3d command."""
    if profile not in ("commercial", "research"):
        raise ValueError(f"Unknown profile '{profile}'; expected 'commercial' or 'research'")
    if not prompt and not image:
        raise ValueError("asset3d requires either --prompt or --image")
    if mesh_engine not in ALL_MESH_ENGINES:
        raise ValueError(f"Unknown mesh_engine '{mesh_engine}'")

    noncommercial_reasons: list[str] = []
    effective_split = split

    if profile == "commercial":
        if mesh_engine not in COMMERCIAL_MESH_ENGINES:
            raise CommercialLicenseError(
                f"mesh_engine '{mesh_engine}' is blocked under profile='commercial' "
                f"(allowed MIT engines: {sorted(COMMERCIAL_MESH_ENGINES)})"
            )
        if effective_split is None:
            effective_split = "off"
        elif effective_split != "off":
            raise CommercialLicenseError(
                f"--split '{effective_split}' uses facebook/sonata (CC-BY-NC 4.0) and is blocked under profile='commercial'"
            )
        if cloth != "off":
            raise CommercialLicenseError("--cloth requires p3sam/sonata and is blocked under profile='commercial'")
        if motions.strip():
            raise CommercialLicenseError(
                "--motions invokes HY-Motion/Kimodo/GVHMR (non-MIT/territory-restricted) and is blocked under profile='commercial'"
            )
    else:
        if effective_split is None:
            effective_split = "p3sam"
        if mesh_engine not in COMMERCIAL_MESH_ENGINES:
            noncommercial_reasons.append(f"mesh_engine:{mesh_engine}")
        if effective_split != "off":
            noncommercial_reasons.append("split:p3sam+sonata(CC-BY-NC-4.0)")
        if motions.strip():
            noncommercial_reasons.append("motions:hymotion/kimodo")

    inner_cmd: list[str] = [
        sys.executable,
        ASSET3D_BIN,
        "--mesh-engine",
        mesh_engine,
        "--split",
        effective_split,
        "--views",
        views,
        "--tris",
        str(int(tris)),
        "--out",
        os.path.abspath(out_dir),
        "--preview",
        preview,
        "--cloth",
        cloth,
    ]
    if prompt:
        inner_cmd += ["--prompt", prompt]
    if image:
        inner_cmd += ["--image", os.path.abspath(image)]
    if name:
        inner_cmd += ["--name", name]
    if motions.strip():
        inner_cmd += ["--motions", motions]
    if extra_args:
        inner_cmd += list(extra_args)

    tag_core = _sanitize_tag(job_tag or name or prompt or "asset3d")
    full_tag = f"3d-factory:{tag_core}"
    lease_cmd: list[str] = [
        GPU_LEASE_BIN,
        "run",
        "--class",
        lease_class,
        "--tag",
        full_tag,
    ]
    if max_wait_s is not None:
        lease_cmd += ["--max-wait", str(int(max_wait_s))]
    lease_cmd += ["--", *inner_cmd]

    return {
        "tool": "asset3d",
        "profile": profile,
        "mesh_engine": mesh_engine,
        "split": effective_split,
        "commercial_clean": len(noncommercial_reasons) == 0,
        "noncommercial_reasons": noncommercial_reasons,
        "gpu_lease_tag": full_tag,
        "command": lease_cmd,
    }


def build_motion3d_command(
    *,
    char_path: str,
    text: str | None = None,
    video: str | None = None,
    ltx: str | None = None,
    profile: str = "research",
    engine: str = "hymotion",
    name: str | None = None,
    loop: bool = False,
    duration: float = 4.0,
    preview: str = "fast",
    extra_args: list[str] | None = None,
    job_tag: str | None = None,
    lease_class: str = "BATCH",
    max_wait_s: int | None = None,
) -> dict[str, Any]:
    """Validate profile license policy and construct a gpu-lease-wrapped motion3d command."""
    if profile not in ("commercial", "research"):
        raise ValueError(f"Unknown profile '{profile}'; expected 'commercial' or 'research'")
    if sum(1 for x in (text, video, ltx) if x) != 1:
        raise ValueError("motion3d requires exactly one of --text, --video, or --ltx")
    if engine not in MOTION_ENGINES:
        raise ValueError(f"Unknown motion engine '{engine}'")

    if profile == "commercial":
        raise CommercialLicenseError(
            "motion3d engines (HY-Motion Tencent territory license / Kimodo NVIDIA / GVHMR NC / YOLOv8 AGPL) "
            "are blocked under profile='commercial'; use profile='research'"
        )

    noncommercial_reasons = [f"motion_engine:{engine}"]
    if video or ltx:
        noncommercial_reasons.append("video_capture:gvhmr(NC)+yolov8(AGPL-3.0)")

    inner_cmd: list[str] = [
        sys.executable,
        MOTION3D_BIN,
        "--char",
        os.path.abspath(char_path),
        "--engine",
        engine,
        "--duration",
        str(float(duration)),
        "--preview",
        preview,
    ]
    if text:
        inner_cmd += ["--text", text]
    if video:
        inner_cmd += ["--video", os.path.abspath(video)]
    if ltx:
        inner_cmd += ["--ltx", ltx]
    if name:
        inner_cmd += ["--name", name]
    if loop:
        inner_cmd.append("--loop")
    if extra_args:
        inner_cmd += list(extra_args)

    tag_core = _sanitize_tag(job_tag or name or text or "motion3d")
    full_tag = f"3d-factory:{tag_core}"
    lease_cmd: list[str] = [
        GPU_LEASE_BIN,
        "run",
        "--class",
        lease_class,
        "--tag",
        full_tag,
    ]
    if max_wait_s is not None:
        lease_cmd += ["--max-wait", str(int(max_wait_s))]
    lease_cmd += ["--", *inner_cmd]

    return {
        "tool": "motion3d",
        "profile": profile,
        "engine": engine,
        "commercial_clean": False,
        "noncommercial_reasons": noncommercial_reasons,
        "gpu_lease_tag": full_tag,
        "command": lease_cmd,
    }


def execute_wrapped(spec: dict[str, Any], dry_run: bool = False, free_comfy: bool = False) -> dict[str, Any]:
    """Execute a gpu-lease-wrapped command (or return the plan in dry-run mode)."""
    if dry_run:
        return {**spec, "dry_run": True, "returncode": 0}

    if free_comfy and os.path.exists(GPU_LEASE_BIN):
        subprocess.run([GPU_LEASE_BIN, "free-comfy"], check=False, capture_output=True, text=True, timeout=60)

    proc = subprocess.run(spec["command"], capture_output=True, text=True)
    return {
        **spec,
        "dry_run": False,
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-2000:],
        "stderr_tail": proc.stderr[-2000:],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only 3dgen wrapper scheduled via gpu-lease")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pa = sub.add_parser("asset3d", help="Run asset3d via gpu-lease")
    pa.add_argument("--prompt")
    pa.add_argument("--image")
    pa.add_argument("--name")
    pa.add_argument("--profile", choices=["commercial", "research"], default="commercial")
    pa.add_argument("--mesh-engine", default="trellis32")
    pa.add_argument("--split", choices=["p3sam", "off"], default=None)
    pa.add_argument("--views", choices=["front", "multi"], default="front")
    pa.add_argument("--tris", type=int, default=20000)
    pa.add_argument("--out", default=DEFAULT_OUT_ROOT)
    pa.add_argument("--preview", choices=["fast", "hq"], default="fast")
    pa.add_argument("--motions", default="")
    pa.add_argument("--cloth", choices=["auto", "off"], default="off")
    pa.add_argument("--tag")
    pa.add_argument("--free-comfy", action="store_true")
    pa.add_argument("--dry-run", action="store_true")

    pm = sub.add_parser("motion3d", help="Run motion3d via gpu-lease")
    pm.add_argument("--char", required=True)
    mg = pm.add_mutually_exclusive_group(required=True)
    mg.add_argument("--text")
    mg.add_argument("--video")
    mg.add_argument("--ltx")
    pm.add_argument("--profile", choices=["commercial", "research"], default="research")
    pm.add_argument("--engine", choices=sorted(MOTION_ENGINES), default="hymotion")
    pm.add_argument("--name")
    pm.add_argument("--loop", action="store_true")
    pm.add_argument("--duration", type=float, default=4.0)
    pm.add_argument("--preview", choices=["fast", "hq", "none"], default="fast")
    pm.add_argument("--tag")
    pm.add_argument("--free-comfy", action="store_true")
    pm.add_argument("--dry-run", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "asset3d":
            spec = build_asset3d_command(
                prompt=args.prompt,
                image=args.image,
                name=args.name,
                profile=args.profile,
                mesh_engine=args.mesh_engine,
                split=args.split,
                views=args.views,
                tris=args.tris,
                out_dir=args.out,
                preview=args.preview,
                motions=args.motions,
                cloth=args.cloth,
                job_tag=args.tag,
            )
        else:
            spec = build_motion3d_command(
                char_path=args.char,
                text=args.text,
                video=args.video,
                ltx=args.ltx,
                profile=args.profile,
                engine=args.engine,
                name=args.name,
                loop=args.loop,
                duration=args.duration,
                preview=args.preview,
                job_tag=args.tag,
            )
    except (CommercialLicenseError, ValueError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    res = execute_wrapped(spec, dry_run=args.dry_run, free_comfy=args.free_comfy)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return int(res["returncode"])


if __name__ == "__main__":
    sys.exit(main())
