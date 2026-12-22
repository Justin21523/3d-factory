#!/usr/bin/env python3
"""Standard CLI / JSON Delegation Interface for Hub Hermes Main Brain (P2-5B).

Usage:
  python3 -m src.discord_bot.hermes_bridge list [--limit 20]      (newest first, with updated_at/created_at)
  python3 -m src.discord_bot.hermes_bridge status [--job-id <id>]
  python3 -m src.discord_bot.hermes_bridge qc --asset-id <id>
  python3 -m src.discord_bot.hermes_bridge submit --json '{"prompt":"...","category":"prop"}' [--dry-run]
  python3 -m src.discord_bot.hermes_bridge export --asset-id <id> --engine godot
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.dag_orchestrator import DEFAULT_ARTIFACTS_ROOT
from src.discord_bot.handlers import (
    handle_attach_socket,
    handle_destructible,
    handle_diagnose,
    handle_export,
    handle_export_stl,
    handle_face_vrm,
    handle_gen3d,
    handle_mocap,
    handle_motion_edit,
    handle_qc,
    handle_repair,
    handle_rig_qa,
    handle_status,
    handle_variant,
)

# Internal trusted caller ID used only by local CLI bridge (never exposed to Discord)
_LOCAL_HERMES_UID = 1
_LOCAL_HERMES_WL = frozenset({_LOCAL_HERMES_UID})


def _job_time(rec: dict[str, Any]) -> tuple[float, str, str]:
    """(sort key epoch, updated_at, created_at): job_state timestamps; the asset dir mtime when job_state has none."""
    from datetime import datetime
    upd, cre = str(rec.get("updated_at") or ""), str(rec.get("created_at") or "")
    for val in (upd, cre):
        if val:
            try:
                return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp(), upd, cre
            except ValueError:
                pass
    try:
        mt = os.path.getmtime(rec.get("base_dir") or "")
    except OSError:
        return 0.0, upd, cre
    return mt, upd or datetime.fromtimestamp(mt).astimezone().isoformat(timespec="seconds"), cre


def list_recent(artifacts_root: str, limit: int = 20) -> dict[str, Any]:
    """M18-W3-00B: newest first with time fields, so "list the recent 3D assets" is ONE call (no per-job status polling)."""
    from src.discord_bot.handlers import _gpu_lease_brief, _scan_jobs
    limit = max(1, min(int(limit), 500))
    rows = []
    for rec in _scan_jobs(artifacts_root):
        key, upd, cre = _job_time(rec)
        rows.append((key, {"job_id": rec.get("job_id"), "asset_id": rec.get("asset_id"), "category": rec.get("category"),
                           "status": rec.get("status"), "profile": rec.get("profile"), "updated_at": upd, "created_at": cre,
                           "dir": rec.get("published_dir") or rec.get("base_dir")}))
    rows.sort(key=lambda kv: kv[0], reverse=True)
    return {"ok": True, "authorized": True, "count": len(rows), "returned": min(limit, len(rows)), "order": "updated_at desc",
            "jobs": [r for _, r in rows[:limit]], "gpu_lease": _gpu_lease_brief()}


def run_cli(argv: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    ap = argparse.ArgumentParser(description="Hub Hermes -> Spoke B (3d-factory) JSON delegation CLI")
    ap.add_argument("--artifacts-root", default=os.environ.get("FACTORY_ARTIFACTS_ROOT", DEFAULT_ARTIFACTS_ROOT))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ls = sub.add_parser("list", help="List the most recent jobs / published assets (newest first) as JSON")
    p_ls.add_argument("--limit", type=int, default=20, help="how many to return, newest first (default 20, max 500)")

    p_st = sub.add_parser("status", help="Show job status and gpu-lease summary")
    p_st.add_argument("--job-id", default=None)
    p_st.add_argument("--limit", type=int, default=10)

    p_qc = sub.add_parser("qc", help="Return Tier-1/Tier-2 QC report, sheet path & manifest path")
    p_qc.add_argument("--asset-id", required=True)

    p_sub = sub.add_parser("submit", help="Submit a 3D generation job from JSON spec")
    p_sub.add_argument("--json", required=True, help="JSON payload with prompt/reference_images/category/profile")
    p_sub.add_argument("--dry-run", action="store_true", help="Do not invoke GPU generation (returns queued spec)")

    p_exp = sub.add_parser("export", help="Export a published asset to godot / unity / threejs")
    p_exp.add_argument("--asset-id", required=True)
    p_exp.add_argument("--engine", required=True, choices=["godot", "unity", "threejs"])
    p_exp.add_argument("--dest-root", default=None)

    p_vrm = sub.add_parser("face-vrm", help="Inject ARKit 52 blendshapes, export VRM 1.0 & expression sheet")
    p_vrm.add_argument("--asset-id", required=True)

    p_mocap = sub.add_parser("mocap", help="Extract 3D motion from video via GVHMR and merge into NLA")
    p_mocap.add_argument("--asset-id", required=True)
    p_mocap.add_argument("--video", required=True)
    p_mocap.add_argument("--clip-name", default="mocap_clip")
    p_mocap.add_argument("--dry-run", action="store_true")

    p_var = sub.add_parser("variant", help="Build a snow/moss/battle_damaged material variant GLB")
    p_var.add_argument("--asset-id", required=True)
    p_var.add_argument("--style", default="snow", choices=["snow", "moss", "battle_damaged"])

    p_dest = sub.add_parser("destructible", help="Generate intact.glb + fractured.glb destructible pair")
    p_dest.add_argument("--asset-id", required=True)
    p_dest.add_argument("--pieces", type=int, default=8)

    p_sock = sub.add_parser("attach-socket", help="Attach a prop GLB to a character skeleton socket")
    p_sock.add_argument("--char-id", required=True)
    p_sock.add_argument("--prop-id", required=True)
    p_sock.add_argument("--socket", default="back_socket")
    p_sock.add_argument("--scale", type=float, default=1.0)

    p_stl = sub.add_parser("export-stl", help="Export watertight 3D-printable binary .stl")
    p_stl.add_argument("--asset-id", required=True)
    p_stl.add_argument("--height-mm", type=float, default=120.0)

    p_diag = sub.add_parser("diagnose", help="Run proactive Asset Doctor diagnosis")
    p_diag.add_argument("--asset-id", required=True)

    p_rep = sub.add_parser("repair", help="Run one-click self-healing auto repair + Tier-1 QC")
    p_rep.add_argument("--asset-id", required=True)

    p_rqa = sub.add_parser("rig-qa", help="Inspect rig hierarchy and per-clip Motion QA Scorecards")
    p_rqa.add_argument("--asset-id", required=True)

    p_med = sub.add_parser("motion-edit", help="Edit or add character motion with QA comparison")
    p_med.add_argument("--asset-id", required=True)
    p_med.add_argument("--clip-name", default="")
    p_med.add_argument("--speed-scale", type=float, default=1.0)
    p_med.add_argument("--arm-spread", type=float, default=0.0)

    p_wb = sub.add_parser("world-build", help="Generate procedural 3D open world (M-D)")
    p_wb.add_argument("--prompt", required=True)
    p_wb.add_argument("--world-id", default=None)
    p_wb.add_argument("--seed", type=int, default=42)
    p_wb.add_argument("--no-video", action="store_true")

    p_wv = sub.add_parser("world-verify", help="Run W1-W6 world QC gates & 1080p walkthrough")
    p_wv.add_argument("--world-dir", required=True)
    p_wv.add_argument("--no-video", action="store_true")

    args = ap.parse_args(argv)
    root = args.artifacts_root

    if args.cmd == "list":
        return 0, list_recent(root, args.limit)

    if args.cmd == "status":
        res = handle_status(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            job_id=args.job_id,
            artifacts_root=root,
            limit=args.limit,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "qc":
        res = handle_qc(user_id=_LOCAL_HERMES_UID, allowed_ids=_LOCAL_HERMES_WL, asset_id=args.asset_id, artifacts_root=root)
        return (0 if res.get("ok") else 1), res

    if args.cmd == "submit":
        try:
            payload = json.loads(args.json)
        except json.JSONDecodeError as exc:
            return 2, {"ok": False, "error": f"invalid JSON: {exc}"}
        dry_run = bool(args.dry_run or payload.get("dry_run_gen", False))
        res = handle_gen3d(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=str(payload.get("asset_id", "")),
            prompt=str(payload.get("prompt", "")),
            reference_images=payload.get("reference_images"),
            category=str(payload.get("category", "prop")),
            profile=str(payload.get("profile", "personal_unrestricted")),
            part_split=bool(payload.get("part_split", False)),
            enable_rigging=bool(payload.get("enable_rigging", False)),
            mock_vlm=bool(payload.get("mock_vlm", dry_run)),
            dry_run_gen=dry_run,
            artifacts_root=root,
            auto_run=bool(payload.get("auto_run", dry_run)),
        )
        if res.get("ok") and not dry_run:
            # P2c: the real run is a transient service under ai.slice (exam mode refuses, at most one heavy job); this CLI returns at once
            from src.discord_bot import heavy_job
            lz = heavy_job.launch(res["job_id"], root)
            res["launch"] = {k: lz.get(k) for k in ("ok", "unit", "slice", "reason", "message")}
            if not lz.get("ok"):
                return 1, {**res, "ok": False, "error": lz.get("message")}
        return (0 if res.get("ok") else 1), res

    if args.cmd == "export":
        res = handle_export(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            engine=args.engine,
            artifacts_root=root,
            dest_root=args.dest_root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "face-vrm":
        res = handle_face_vrm(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "mocap":
        res = handle_mocap(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            video_path=args.video,
            clip_name=args.clip_name,
            dry_run=bool(args.dry_run),
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "variant":
        res = handle_variant(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            style=args.style,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "destructible":
        res = handle_destructible(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            pieces=args.pieces,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "attach-socket":
        res = handle_attach_socket(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            char_id=args.char_id,
            prop_id=args.prop_id,
            socket=args.socket,
            scale=args.scale,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "export-stl":
        res = handle_export_stl(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            height_mm=args.height_mm,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "diagnose":
        res = handle_diagnose(user_id=_LOCAL_HERMES_UID, allowed_ids=_LOCAL_HERMES_WL, asset_id=args.asset_id, artifacts_root=root)
        return (0 if res.get("ok") else 1), res

    if args.cmd == "repair":
        res = handle_repair(user_id=_LOCAL_HERMES_UID, allowed_ids=_LOCAL_HERMES_WL, asset_id=args.asset_id, artifacts_root=root)
        return (0 if res.get("ok") else 1), res

    if args.cmd == "rig-qa":
        res = handle_rig_qa(user_id=_LOCAL_HERMES_UID, allowed_ids=_LOCAL_HERMES_WL, asset_id=args.asset_id, artifacts_root=root)
        return (0 if res.get("ok") else 1), res

    if args.cmd == "motion-edit":
        res = handle_motion_edit(
            user_id=_LOCAL_HERMES_UID,
            allowed_ids=_LOCAL_HERMES_WL,
            asset_id=args.asset_id,
            clip_name=args.clip_name,
            speed_scale=args.speed_scale,
            arm_spread_deg=args.arm_spread,
            artifacts_root=root,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "world-build":
        from src.world_factory.world_qc_runner import build_full_world

        res = build_full_world(
            args.prompt,
            world_id=args.world_id,
            seed=args.seed,
            record_video=not args.no_video,
            use_llm=False,
            use_vlm=False,
        )
        return (0 if res.get("ok") else 1), res

    if args.cmd == "world-verify":
        from src.world_factory.world_qc_runner import run_world_qc_and_walkthrough

        res = run_world_qc_and_walkthrough(
            args.world_dir, record_video=not args.no_video, use_vlm=False
        )
        return (0 if res.get("passed") else 1), res

    return 2, {"ok": False, "error": f"unknown command: {args.cmd}"}


def main(argv: list[str] | None = None) -> int:
    rc, res = run_cli(argv)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
