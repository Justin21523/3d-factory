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


MOTION3D_QA_FAIL_RC = 3


def _glb_animation_names(path: str) -> list[str]:
    import struct

    try:
        with open(path, "rb") as f:
            head = f.read(20)
            if len(head) < 20 or head[:4] != b"glTF":
                return []
            doc = json.loads(f.read(struct.unpack("<I", head[12:16])[0]))
        return [str(a.get("name") or "") for a in doc.get("animations") or []]
    except Exception:  # noqa: BLE001
        return []


def _action_in_glb(path: str, name: str) -> bool:
    return any(n == name or n.startswith(name) for n in _glb_animation_names(path))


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

    # motion3d：rc=3 表示動作已寫入角色檔但自家 QA（手部穿插／撕裂等）未過。Q 版／長袍角色常見，
    # 視為可用但標記 qa_warn；其餘非 0 才算真失敗。
    qa_warn = proc.returncode == MOTION3D_QA_FAIL_RC and _action_in_glb(spec["char_glb"], _sanitize_tag(name))
    if proc.returncode != 0 and not qa_warn:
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
    qa_info = {"qa_warn": bool(qa_warn), "returncode": proc.returncode}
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
            **qa_info,
            **spec,
        }
    return {"ok": True, "dry_run": False, "elapsed_s": elapsed_s, "retargeted": False, "out_glb": final_src, **qa_info, **spec}


def generate_and_pack_multi_motion(
    *,
    asset_id: str,
    char_glb: str,
    motion_prompts: list[str],
    out_glb: str,
    engine: str = "hymotion",
    duration: float = 3.0,
    loop: bool = True,
    clean_foot_sliding: bool = True,
    record_preview_mp4: bool = True,
    dry_run: bool = False,
    timeout: int = 900,
) -> dict[str, Any]:
    """Generate multiple motion clips sequentially under gpu-lease and pack all into one NLA GLB."""
    prompts = [p.strip() for p in motion_prompts if p and p.strip()]
    if not prompts:
        raise ValueError("motion_prompts must contain at least one prompt")

    out_dir = os.path.dirname(os.path.abspath(out_glb))
    os.makedirs(out_dir, exist_ok=True)
    clip_results: list[dict[str, Any]] = []
    clip_specs: list[str] = []

    for idx, prompt in enumerate(prompts):
        slug = _sanitize_tag(prompt.lower().replace(" ", "_"))[:24] or f"clip_{idx}"
        if dry_run:
            spec = build_motion_command(
                asset_id=f"{asset_id}_{slug}",
                char_glb=char_glb,
                motion_prompt=prompt,
                name=slug,
                engine=engine,
                duration=duration,
                loop=loop,
            )
            clip_results.append({"ok": True, "dry_run": True, "name": slug, "prompt": prompt, "gpu_lease_tag": spec["gpu_lease_tag"]})
            continue

        res = generate_and_retarget_motion(
            asset_id=f"{asset_id}_{slug}",
            char_glb=char_glb,
            motion_prompt=prompt,
            out_glb=os.path.join(out_dir, f"_clip_{slug}.glb"),
            name=slug,
            engine=engine,
            duration=duration,
            loop=loop,
            retarget=False,
            dry_run=False,
            timeout=timeout,
        )
        clip_results.append({"ok": bool(res.get("ok")), "name": slug, "prompt": prompt, "elapsed_s": res.get("elapsed_s"),
                             "out_glb": res.get("out_glb"), "qa_warn": res.get("qa_warn"), "returncode": res.get("returncode"),
                             "stderr_tail": None if res.get("ok") else str(res.get("stderr_tail") or "")[-300:]})
        if res.get("ok") and res.get("out_glb") and os.path.isfile(res["out_glb"]):
            clip_specs.append(f"{slug}:{res['out_glb']}")

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "asset_id": asset_id,
            "out_glb": os.path.abspath(out_glb),
            "clips": clip_results,
            "clean_foot_sliding": clean_foot_sliding,
        }

    from ..motion_retarget import retarget_motion

    retarget_rep = retarget_motion(
        char_glb,
        out_glb,
        separate_root=True,
        make_loop=loop,
        # motion3d 已把每段動作依序寫進同一個角色檔；再 merge 同一檔會產生 _1/_2 重複軌
        merge_clips=None,
        clean_foot_sliding=clean_foot_sliding,
    )

    preview_mp4_res: dict[str, Any] | None = None
    if record_preview_mp4 and os.path.isfile(out_glb):
        try:
            from ..preview_video import render_preview_video

            preview_mp4_res = render_preview_video(
                out_glb,
                os.path.join(out_dir, "preview.mp4"),
            )
        except Exception as exc:
            preview_mp4_res = {"ok": False, "error": str(exc)}

    packed = _glb_animation_names(out_glb) if os.path.isfile(out_glb) else []
    return {
        # 舊版只看 retarget 是否成功：0 段動作也回報 ok（v25 英雄全是 A-pose）
        "ok": bool(retarget_rep.get("ok")) and bool(clip_specs) and bool(packed),
        "animations": packed,
        "dry_run": False,
        "asset_id": asset_id,
        "out_glb": os.path.abspath(out_glb),
        "clips": clip_results,
        "retarget_report": retarget_rep,
        "preview_mp4": preview_mp4_res,
    }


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
