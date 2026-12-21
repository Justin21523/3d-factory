#!/usr/bin/env python3
"""Pure-Python Discord Bot command handlers & strict whitelist guard (P2-5B).

All handlers are unit-testable without discord.py or network access.
Security contracts:
  - Bot accounts are ALWAYS silently ignored.
  - Only Discord User IDs listed in DISCORD_ALLOWED_USER_IDS are allowed.
  - All RTX 5080 generation delegates through dag_orchestrator.py (gpu-lease enforced).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from typing import Any

from src.asset_factory.dag_orchestrator import (
    DEFAULT_ARTIFACTS_ROOT,
    run_asset_dag,
    submit_asset_job,
)
from src.asset_factory.manifest import resolve_category_and_type
from src.mcp_servers.game_server import import_engine_asset

GPU_LEASE_BIN = os.environ.get("GPU_LEASE_BIN", "/home/justin/.local/bin/gpu-lease")


def _safe_slug(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip()).strip("_")
    return clean[:48] or f"asset_{uuid.uuid4().hex[:6]}"


def parse_allowed_user_ids(raw: str | None = None) -> frozenset[int]:
    """Parse comma-separated numeric Discord User IDs from arg or DISCORD_ALLOWED_USER_IDS."""
    src = raw if raw is not None else os.environ.get("DISCORD_ALLOWED_USER_IDS", "")
    ids: set[int] = set()
    for part in str(src).split(","):
        tok = part.strip()
        if tok.isdigit():
            ids.add(int(tok))
    return frozenset(ids)


OWNER_USER_ID = 1398257678689763499   # M18-W2-P2c: the one human this bot ever serves (decided from event fields, never from text)
# chat intents that write / run something; with untrusted content in the message they are NOT executed (use an explicit slash command)
WRITE_INTENTS = frozenset({"gen3d", "variant", "export_stl", "face_vrm", "destructible", "animate", "gen_kit", "gen_world", "repair"})
TEXT_ATTACHMENT_EXT = (".txt", ".md", ".csv", ".json", ".pdf", ".log", ".html", ".htm", ".xml", ".yaml", ".yml", ".py", ".js", ".sh", ".docx")


def is_authorized(
    user_id: int | str,
    *,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    webhook_id: int | None = None,
) -> bool:
    """Return True only if caller is a human user inside the configured whitelist. Bots and webhook posts are always refused."""
    if is_bot or webhook_id is not None:
        return False
    wl = allowed_ids if allowed_ids is not None else parse_allowed_user_ids()
    if not wl:
        return False
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid in wl


def _read_json(path: str) -> dict[str, Any] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _scan_jobs(artifacts_root: str) -> list[dict[str, Any]]:
    root = os.path.abspath(artifacts_root)
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    pub_assets: set[str] = set()

    pub_root = os.path.join(root, "published")
    if os.path.isdir(pub_root):
        for cat in sorted(os.listdir(pub_root)):
            cdir = os.path.join(pub_root, cat)
            if not os.path.isdir(cdir):
                continue
            for aid in sorted(os.listdir(cdir)):
                adir = os.path.join(cdir, aid)
                if not os.path.isdir(adir):
                    continue
                st = _read_json(os.path.join(adir, "job_state.json")) or {
                    "job_id": aid,
                    "asset_id": aid,
                    "category": cat,
                    "profile": "personal_unrestricted",
                    "updated_at": "",
                }
                st["status"] = "PUBLISHED"
                st["published_dir"] = adir
                st["base_dir"] = adir
                seen_ids.add(str(st.get("job_id") or aid))
                pub_assets.add(str(st.get("asset_id") or aid))
                records.append(st)

    stg_root = os.path.join(root, "staging")
    if os.path.isdir(stg_root):
        for jid in sorted(os.listdir(stg_root), reverse=True):
            if jid in seen_ids:
                continue
            sdir = os.path.join(stg_root, jid)
            st = _read_json(os.path.join(sdir, "job_state.json"))
            if not st:
                continue
            if st.get("asset_id") in pub_assets and st.get("status") in ("RUNNING", "QUEUED", "PUBLISHED"):
                continue
            st["base_dir"] = sdir
            seen_ids.add(jid)
            records.append(st)

    return records


def _gpu_lease_brief() -> str:
    if not os.path.isfile(GPU_LEASE_BIN):
        return "gpu-lease unavailable"
    try:
        proc = subprocess.run([GPU_LEASE_BIN, "status"], capture_output=True, text=True, timeout=5)
        lines = [ln.strip() for ln in (proc.stdout or proc.stderr).splitlines() if ln.strip()]
        return " | ".join(lines[:3])[:400]
    except Exception as exc:
        return f"gpu-lease error: {exc}"


def untrusted_reasons(*, reply_to_other: bool = False, embeds: int = 0, attachment_names: list[str] | tuple[str, ...] = (),
                      forwarded: bool = False, has_link: bool = False) -> list[str]:
    """Why the owner's message still carries content from outside (image attachments are reference inputs, not instructions)."""
    r: list[str] = []
    if forwarded:
        r.append("轉發訊息")
    if reply_to_other:
        r.append("引用他人訊息")
    if embeds:
        r.append("embed")
    if any(str(n).lower().endswith(TEXT_ATTACHMENT_EXT) for n in attachment_names):
        r.append("附件文字")
    if has_link:
        r.append("連結")
    return r


def _deny_response() -> dict[str, Any]:
    return {"ok": False, "authorized": False, "ignored": True, "error": "unauthorized"}


def handle_gen3d(
    *,
    user_id: int | str,
    prompt: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    asset_id: str = "",
    reference_images: list[str] | None = None,
    category: str = "prop",
    custom_type: str = "",
    profile: str = "personal_unrestricted",
    mesh_engine: str | None = None,
    target_tris: int = 0,
    tex_size: int = 1024,
    part_split: bool = False,
    enable_rigging: bool = False,
    motion_prompt: str = "",
    mock_vlm: bool = False,
    dry_run_gen: bool = False,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    auto_run: bool = False,
) -> dict[str, Any]:
    """Queue a multimodal 3D generation job through dag_orchestrator."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    if not (prompt and prompt.strip()) and not reference_images:
        return {"ok": False, "authorized": True, "error": "prompt or reference_images is required"}

    canonical_category, asset_type = resolve_category_and_type(category, custom_type)
    slug = _safe_slug(asset_id or prompt[:24] or "discord_asset")
    state = submit_asset_job(
        asset_id=slug,
        category=canonical_category,
        profile=profile,
        prompt=prompt.strip(),
        reference_images=reference_images or None,
        mesh_engine=mesh_engine,
        target_tris=int(target_tris or 0),
        tex_size=int(tex_size or 1024),
        part_split=bool(part_split),
        enable_rigging=bool(enable_rigging),
        motion_prompts=[motion_prompt.strip()] if motion_prompt and motion_prompt.strip() else None,
        mock_vlm=bool(mock_vlm),
        dry_run_gen=bool(dry_run_gen),
        artifacts_root=artifacts_root,
        auto_run=False,
    )
    state["asset_type"] = asset_type
    st_dir = state.get("staging_dir")
    if st_dir and os.path.isdir(st_dir):
        with open(os.path.join(st_dir, "job_state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
    if auto_run:
        state = run_asset_dag(state["job_id"], artifacts_root=artifacts_root)
    return {
        "ok": True,
        "authorized": True,
        "job_id": state["job_id"],
        "asset_id": state["asset_id"],
        "status": state["status"],
        "profile": state["profile"],
        "category": state["category"],
        "asset_type": asset_type,
        "reference_count": len(reference_images or []),
        "state": state,
    }


def handle_status(
    *,
    user_id: int | str,
    job_id: str | None = None,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    limit: int = 5,
) -> dict[str, Any]:
    """Return latest N jobs + gpu-lease brief, or detailed state for a specific job_id."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    jobs = _scan_jobs(artifacts_root)
    if job_id:
        for rec in jobs:
            if rec.get("job_id") == job_id or rec.get("asset_id") == job_id:
                bdir = rec.get("base_dir", "")
                t1 = _read_json(os.path.join(bdir, "tier1_qc_report.json"))
                t2 = _read_json(os.path.join(bdir, "tier2_vlm_audit.json"))
                return {
                    "ok": True,
                    "authorized": True,
                    "job": rec,
                    "tier1_passed": t1.get("passed") if t1 else None,
                    "tier1_tris": (t1.get("metrics") or {}).get("total_tris") if t1 else None,
                    "tier2_passed": t2.get("overall_pass") if t2 else None,
                }
        return {"ok": False, "authorized": True, "error": f"job not found: {job_id}"}

    return {
        "ok": True,
        "authorized": True,
        "count": len(jobs),
        "jobs": [
            {
                "job_id": j.get("job_id"),
                "asset_id": j.get("asset_id"),
                "category": j.get("category"),
                "status": j.get("status"),
                "profile": j.get("profile"),
            }
            for j in jobs[: max(1, int(limit))]
        ],
        "gpu_lease": _gpu_lease_brief(),
    }


def handle_qc(
    *,
    user_id: int | str,
    asset_id: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Return Tier-1 9-gate summary, Tier-2 VLM verdict, and 6-view sheet path for an asset."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    for rec in _scan_jobs(artifacts_root):
        if rec.get("asset_id") == asset_id or rec.get("job_id") == asset_id:
            bdir = rec.get("base_dir", "")
            t1 = _read_json(os.path.join(bdir, "tier1_qc_report.json"))
            t2 = _read_json(os.path.join(bdir, "tier2_vlm_audit.json"))
            sheet = os.path.join(bdir, "qc_sheet.jpg")
            manifest = os.path.join(bdir, "asset_manifest.json")
            return {
                "ok": True,
                "authorized": True,
                "asset_id": rec.get("asset_id"),
                "status": rec.get("status"),
                "base_dir": bdir,
                "qc_sheet_path": sheet if os.path.isfile(sheet) else None,
                "manifest_path": manifest if os.path.isfile(manifest) else None,
                "tier1": (
                    {
                        "passed": bool(t1.get("passed")),
                        "total_tris": (t1.get("metrics") or {}).get("total_tris"),
                        "gates": [{"id": g.get("id"), "status": g.get("status")} for g in (t1.get("gates") or [])],
                    }
                    if t1
                    else None
                ),
                "tier2": (
                    {
                        "overall_pass": bool(t2.get("overall_pass")),
                        "model": t2.get("model"),
                        "verdict": t2.get("verdict"),
                    }
                    if t2
                    else None
                ),
            }
    return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}


def handle_export(
    *,
    user_id: int | str,
    asset_id: str,
    engine: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    dest_root: str | None = None,
) -> dict[str, Any]:
    """Export a published asset GLB to godot / unity / threejs using game_server.import_engine_asset."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec = None
    for item in _scan_jobs(artifacts_root):
        if item.get("asset_id") == asset_id or item.get("job_id") == asset_id:
            rec = item
            break
    if rec is None:
        return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}

    bdir = rec.get("base_dir", "")
    src_glb = next(
        (
            os.path.join(bdir, name)
            for name in ("asset_master.glb", "parts_scene.glb", "asset_parts_raw.glb", "generated_raw.glb")
            if os.path.isfile(os.path.join(bdir, name))
        ),
        None,
    )
    if not src_glb:
        return {"ok": False, "authorized": True, "error": f"no GLB found for asset: {asset_id}"}

    out_root = dest_root or os.path.join(os.path.abspath(artifacts_root), "exports")
    dest_dir = os.path.join(out_root, engine.lower().strip(), _safe_slug(rec.get("asset_id") or asset_id))
    try:
        res = import_engine_asset(asset_path=src_glb, engine=engine, dest_dir=dest_dir)
    except Exception as exc:
        return {"ok": False, "authorized": True, "error": str(exc)}
    return {"ok": True, "authorized": True, **res}


def handle_animate(
    *,
    user_id: int | str,
    asset_id: str,
    motion_prompt: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Attach a motion clip to an existing rigged hero asset via motion_adapter."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    if not motion_prompt or not motion_prompt.strip():
        return {"ok": False, "authorized": True, "error": "motion_prompt is required"}
    rec = next((j for j in _scan_jobs(artifacts_root) if j.get("asset_id") == asset_id or j.get("job_id") == asset_id), None)
    if rec is None:
        return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}
    bdir = rec.get("base_dir", "")
    src_glb = next(
        (os.path.join(bdir, n) for n in ("asset_rigged_hardened.glb", "asset_rigged.glb", "asset_master.glb") if os.path.isfile(os.path.join(bdir, n))),
        None,
    )
    if not src_glb:
        return {"ok": False, "authorized": True, "error": f"no GLB found for asset: {asset_id}"}
    from src.asset_factory.generators.motion_adapter import generate_and_retarget_motion

    out_glb = os.path.join(bdir, "asset_animated.glb")
    res = generate_and_retarget_motion(
        asset_id=asset_id,
        char_glb=src_glb,
        motion_prompt=motion_prompt,
        out_glb=out_glb,
        dry_run=dry_run,
    )
    return {"authorized": True, **res}


def handle_spellcast(
    *,
    user_id: int | str,
    rel_path: str | None = None,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    asset_id: str = "",
    category: str = "prop",
    enable_rigging: bool = False,
    run_retopo_bake: bool = True,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    auto_run: bool = False,
) -> dict[str, Any]:
    """List Spellcast3D exports (when rel_path is empty) or relay-import one into Spoke B DAG."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    from src.asset_factory.spellcast_bridge import import_from_spellcast, list_spellcast_exports

    if not rel_path or not rel_path.strip():
        return {"ok": True, "authorized": True, **list_spellcast_exports()}
    try:
        canonical_category, asset_type = resolve_category_and_type(category)
        state = import_from_spellcast(
            rel_path.strip(),
            asset_id=asset_id or _safe_slug(os.path.splitext(os.path.basename(rel_path))[0]),
            category=canonical_category,
            enable_rigging=bool(enable_rigging),
            run_retopo_bake=bool(run_retopo_bake),
            artifacts_root=artifacts_root,
            auto_run=auto_run,
        )
        return {
            "ok": True,
            "authorized": True,
            "job_id": state["job_id"],
            "asset_id": state["asset_id"],
            "category": state["category"],
            "asset_type": asset_type,
            "status": state["status"],
            "state": state,
        }
    except Exception as exc:
        return {"ok": False, "authorized": True, "error": str(exc)}


def handle_search(
    *,
    user_id: int | str,
    query: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    category: str | None = None,
    max_tris: int | None = None,
    rigged_only: bool = False,
    top_k: int = 5,
) -> dict[str, Any]:
    """Semantic search across the local LanceDB 3D asset RAG store (Module M-F)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    q = (query or "").strip()
    if not q:
        return {"ok": False, "authorized": True, "error": "query is required"}
    from src.asset_factory.asset_rag import search_3d_assets

    canonical_cat = resolve_category_and_type(category)[0] if (category or "").strip() else None
    res = search_3d_assets(
        query=q,
        category=canonical_cat,
        max_tris=max_tris,
        rigged_only=bool(rigged_only),
        top_k=max(1, min(int(top_k or 5), 20)),
    )
    return {"ok": True, "authorized": True, **res}


def handle_face_vrm(
    *,
    user_id: int | str,
    asset_id: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Inject ARKit 52 blendshapes, export VRM 1.0, and render expression sheet (Module M-A)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec = next((j for j in _scan_jobs(artifacts_root) if j.get("asset_id") == asset_id or j.get("job_id") == asset_id), None)
    if rec is None:
        return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}
    bdir = rec.get("base_dir", "")
    src_glb = next(
        (os.path.join(bdir, n) for n in ("asset_master.glb", "asset_rigged_hardened.glb", "asset_rigged.glb") if os.path.isfile(os.path.join(bdir, n))),
        None,
    )
    if not src_glb:
        return {"ok": False, "authorized": True, "error": f"no GLB found for asset: {asset_id}"}

    from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline

    res = run_face_vrm_pipeline(src_glb, bdir, asset_id=rec.get("asset_id") or asset_id)
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def handle_mocap(
    *,
    user_id: int | str,
    asset_id: str,
    video_path: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    clip_name: str = "mocap_clip",
    dry_run: bool = False,
    fallback_motion_glb: str | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Extract 3D motion from video via GVHMR and merge into character NLA tracks (Module M-B)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec = next((j for j in _scan_jobs(artifacts_root) if j.get("asset_id") == asset_id or j.get("job_id") == asset_id), None)
    if rec is None:
        return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}
    bdir = rec.get("base_dir", "")
    src_glb = next(
        (os.path.join(bdir, n) for n in ("asset_master.glb", "asset_rigged_hardened.glb", "asset_rigged.glb") if os.path.isfile(os.path.join(bdir, n))),
        None,
    )
    if not src_glb:
        return {"ok": False, "authorized": True, "error": f"no GLB found for asset: {asset_id}"}

    from src.asset_factory.generators.video_mocap_adapter import extract_video_mocap

    res = extract_video_mocap(
        asset_id=rec.get("asset_id") or asset_id,
        char_glb=src_glb,
        video_path=video_path,
        out_glb=src_glb,
        clip_name=clip_name,
        dry_run=dry_run,
        fallback_motion_glb=fallback_motion_glb,
    )
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def _find_asset_glb(asset_id: str, artifacts_root: str) -> tuple[dict[str, Any] | None, str | None, str | None]:
    rec = next((j for j in _scan_jobs(artifacts_root) if j.get("asset_id") == asset_id or j.get("job_id") == asset_id), None)
    if rec is None:
        return None, None, f"asset not found: {asset_id}"
    bdir = rec.get("base_dir", "")
    src_glb = next(
        (os.path.join(bdir, n) for n in ("asset_master.glb", "asset_rigged_hardened.glb", "asset_rigged.glb", "parts_scene.glb") if os.path.isfile(os.path.join(bdir, n))),
        None,
    )
    if not src_glb:
        return rec, None, f"no GLB found for asset: {asset_id}"
    return rec, src_glb, None


def handle_variant(
    *,
    user_id: int | str,
    asset_id: str,
    style: str = "snow",
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Build a snow/moss/battle_damaged material variant GLB (Module M-E)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    bdir = rec["base_dir"]
    out_glb = os.path.join(bdir, f"variant_{style}.glb")
    compare_jpg = os.path.join(bdir, f"variant_{style}_preview.jpg")
    from src.asset_factory.variant_and_socket import build_material_variant

    res = build_material_variant(src_glb, out_glb, variant=style, compare_jpg=compare_jpg)
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def handle_destructible(
    *,
    user_id: int | str,
    asset_id: str,
    pieces: int = 8,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Generate intact.glb + fractured.glb destructible pair (Module M-C)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    out_dir = os.path.join(rec["base_dir"], "destructible")
    from src.asset_factory.physics_variants import generate_destructible_pair

    res = generate_destructible_pair(src_glb, out_dir, pieces=pieces)
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def handle_attach_socket(
    *,
    user_id: int | str,
    char_id: str,
    prop_id: str,
    socket: str = "back_socket",
    scale: float = 1.0,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Attach a prop GLB to a character skeleton socket (Module M-E)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    crec, char_glb, cerr = _find_asset_glb(char_id, artifacts_root)
    prec, prop_glb, perr = _find_asset_glb(prop_id, artifacts_root)
    if cerr or not crec or not char_glb:
        return {"ok": False, "authorized": True, "error": cerr}
    if perr or not prec or not prop_glb:
        return {"ok": False, "authorized": True, "error": perr}
    out_glb = os.path.join(crec["base_dir"], f"socket_{socket}_{_safe_slug(prop_id)}.glb")
    from src.asset_factory.variant_and_socket import attach_prop_to_socket

    res = attach_prop_to_socket(char_glb, prop_glb, out_glb, socket=socket, scale=scale)
    return {"authorized": True, "char_id": char_id, "prop_id": prop_id, **res}


def handle_export_stl(
    *,
    user_id: int | str,
    asset_id: str,
    height_mm: float = 120.0,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Export a watertight binary .stl scaled to height_mm for 3D printing (Module M-G)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    slug = _safe_slug(rec.get("asset_id") or asset_id)
    out_stl = os.path.join(rec["base_dir"], f"{slug}_{int(round(height_mm))}mm.stl")
    from src.asset_factory.export_presets import export_3d_print

    res = export_3d_print(src_glb, out_stl, target_height_mm=height_mm)
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def handle_diagnose(
    *,
    user_id: int | str,
    asset_id: str,
    use_llm: bool = False,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Run proactive 3D Asset Doctor diagnosis on an asset directory."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec = next((j for j in _scan_jobs(artifacts_root) if j.get("asset_id") == asset_id or j.get("job_id") == asset_id), None)
    if rec is None:
        return {"ok": False, "authorized": True, "error": f"asset not found: {asset_id}"}
    from src.asset_factory.asset_doctor import diagnose_asset

    res = diagnose_asset(rec["base_dir"], use_llm=use_llm)
    return {"authorized": True, **res}


def handle_repair(
    *,
    user_id: int | str,
    asset_id: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Run one-click self-healing auto-repair and re-verify Tier-1 QC."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    from src.asset_factory.asset_doctor import auto_repair_asset
    from src.asset_factory.qc_cli import run_qc

    bdir = rec["base_dir"]
    repaired_glb = os.path.join(bdir, "asset_repaired.glb")
    rep = auto_repair_asset(src_glb, repaired_glb)
    qc_rc, qc_rep, _, _ = run_qc(repaired_glb, os.path.join(bdir, "tier1_qc_repaired.json"), profile=rec.get("category") or "prop")
    return {
        "authorized": True,
        "asset_id": rec.get("asset_id") or asset_id,
        "repair": rep,
        "tier1_passed": bool(qc_rc == 0 and qc_rep and qc_rep.get("passed")),
        "tier1_failed_gates": (qc_rep.get("gate_summary") or {}).get("failed_gates") if qc_rep else None,
        **rep,
    }


def handle_rig_qa(
    *,
    user_id: int | str,
    asset_id: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Inspect skeleton hierarchy and per-clip Motion QA Scorecards."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    from src.asset_factory.rig_motion_studio import inspect_rig_and_motions

    res = inspect_rig_and_motions(src_glb)
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def handle_motion_edit(
    *,
    user_id: int | str,
    asset_id: str,
    motion_prompt: str = "",
    clip_name: str = "",
    speed_scale: float = 1.0,
    arm_spread_deg: float = 0.0,
    mirror_lr: bool = False,
    clean_foot_sliding: bool = True,
    loop_blend_frames: int = 6,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Iteratively add or edit character motion with before/after QA."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    rec, src_glb, err = _find_asset_glb(asset_id, artifacts_root)
    if err or not rec or not src_glb:
        return {"ok": False, "authorized": True, "error": err}
    from src.asset_factory.rig_motion_studio import edit_or_add_motion

    res = edit_or_add_motion(
        src_glb,
        src_glb,
        asset_id=rec.get("asset_id") or asset_id,
        motion_prompt=motion_prompt,
        clip_name=clip_name,
        speed_scale=speed_scale,
        arm_spread_deg=arm_spread_deg,
        mirror_lr=mirror_lr,
        clean_foot_sliding=clean_foot_sliding,
        loop_blend_frames=loop_blend_frames,
    )
    return {"authorized": True, "asset_id": rec.get("asset_id") or asset_id, **res}


def _keyword_route_intent(text: str, has_attachments: bool = False) -> tuple[str, dict[str, Any]]:
    low = text.lower().strip()
    if any(k in low for k in ("大世界", "open world", "world", "gen_world", "城鎮", "村莊")):
        return "gen_world", {"prompt": text}
    if any(k in low for k in ("搜尋", "search", "find", "找資產", "檢索")):
        q = re.sub(r"^(搜尋|search|find|找資產|檢索)[:：\s]*", "", text, flags=re.IGNORECASE).strip() or text
        return "search", {"query": q}
    if any(k in low for k in ("spellcast", "側車")):
        return "spellcast", {}
    if any(k in low for k in ("vrm", "arkit", "表情")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("export", "vrm", "arkit")), "hero_m12d_upgraded")
        return "face_vrm", {"asset_id": aid}
    if any(k in low for k in ("主題包", "套組")) or re.search(r"\bkit\b", low):
        return "gen_kit", {"theme": text, "dry_run": True}
    if any(k in low for k in ("stl", "3d列印", "3d 列印", "列印")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("export", "stl", "3d")), "iron_chest_smoke")
        return "export_stl", {"asset_id": aid}
    if any(k in low for k in ("雪地", "snow", "青苔", "moss", "戰損", "battle_damaged", "變體", "variant")):
        style = "moss" if ("青苔" in low or "moss" in low) else ("battle_damaged" if ("戰損" in low or "battle" in low) else "snow")
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("variant", "snow", "moss", "battle_damaged")), "iron_chest_smoke")
        return "variant", {"asset_id": aid, "style": style}
    if any(k in low for k in ("破碎", "destructible", "fracture")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("destructible", "fracture")), "iron_chest_smoke")
        return "destructible", {"asset_id": aid}
    if any(k in low for k in ("修復", "自癒", "repair", "heal", "fix")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("repair", "heal", "fix")), "chibifox_v23")
        return "repair", {"asset_id": aid}
    if any(k in low for k in ("骨架", "motion qa", "rig_qa", "滑步")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("rig", "rig_qa", "motion")), "hero_m12d_upgraded")
        return "rig_qa", {"asset_id": aid}
    if any(k in low for k in ("診斷", "檢查", "體檢", "diagnose", "doctor")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("diagnose", "doctor")), "iron_chest_smoke")
        return "diagnose", {"asset_id": aid}
    if any(k in low for k in ("qc", "品質", "拼圖")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() != "qc"), "iron_chest_smoke")
        return "qc", {"asset_id": aid}
    if any(k in low for k in ("狀態", "status", "gpu", "佇列", "任務")):
        return "status", {}
    if any(k in low for k in ("動作", "animate", "走路", "跳舞", "揮手")):
        aid = next((t for t in re.findall(r"[A-Za-z0-9_]{3,}", text) if t.lower() not in ("animate",)), "hero_m12d_upgraded")
        return "animate", {"asset_id": aid, "motion_prompt": text}
    if has_attachments or any(k in low for k in ("生成", "製作", "做一個", "generate", "create", "gen3d")):
        cat = "character" if any(k in low for k in ("角色", "人物", "npc", "hero", "character")) else "prop"
        return "gen3d", {"prompt": text, "category": cat, "enable_rigging": cat == "character"}
    return "status", {}


def _llm_route_intent(
    text: str,
    *,
    llm_endpoint: str = "http://127.0.0.1:8082/v1/chat/completions",
    model: str = "llm-local/iq3s",
    timeout: float = 12.0,
) -> tuple[str, dict[str, Any]] | None:
    import urllib.request

    sys_prompt = (
        "You are an intent router for 3D Factory. Map the user message to ONE JSON object: "
        '{"intent":"<search|status|qc|gen3d|animate|variant|export_stl|face_vrm|destructible|spellcast|gen_kit|diagnose|repair|rig_qa|motion_edit>", "args":{...}}. '
        "If an asset_id (e.g. chibifox_v23, wizard_v23, hero_m12d_upgraded, iron_chest_smoke, stone_wall_arch) appears in the message, "
        "always set args.asset_id to that exact token. For ARKit/VRM/expression export requests, ALWAYS use intent 'face_vrm' (never 'gen_kit'). "
        "Return ONLY valid JSON."
    )
    payload = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": text},
            ],
            "temperature": 0.0,
            "max_tokens": 180,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        llm_endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, re.DOTALL)
        if not m:
            return None
        parsed = json.loads(m.group(0))
        intent = str(parsed.get("intent") or "").strip()
        args = parsed.get("args") if isinstance(parsed.get("args"), dict) else {}
        valid = {
            "search", "status", "qc", "gen3d", "animate", "variant", "export_stl",
            "face_vrm", "destructible", "spellcast", "gen_kit",
            "diagnose", "repair", "rig_qa", "motion_edit",
        }
        if intent in valid:
            explicit_aids = [
                tok for tok in re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text)
                if tok not in {"battle_damaged", "motion_qa", "rig_qa", "gen_kit", "export_stl", "face_vrm", "motion_edit"}
            ]
            if explicit_aids and intent in {
                "qc", "animate", "variant", "export_stl", "face_vrm",
                "destructible", "diagnose", "repair", "rig_qa", "motion_edit",
            }:
                args.setdefault("asset_id", explicit_aids[0])
                if not args.get("asset_id"):
                    args["asset_id"] = explicit_aids[0]
            return intent, args
    except Exception:
        return None
    return None


def handle_chat_message(
    *,
    user_id: int | str,
    content: str,
    attachments: list[str] | None = None,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    use_llm: bool = True,
    llm_endpoint: str = "http://127.0.0.1:8082/v1/chat/completions",
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    dry_run_gen: bool = False,
    untrusted: list[str] | None = None,
) -> dict[str, Any]:
    """Natural-language Discord chat router with strict whitelist and keyword fallback.
    P2c: when `untrusted` is non-empty (the message carries content from outside) a write-class intent is NOT executed: the owner must restate it as an explicit slash command (L2)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()

    text = re.sub(r"<@!?\d+>", "", content or "").strip()
    if not text and not attachments:
        return {"ok": True, "authorized": True, "intent": "help", "router": "static", "reply": "請輸入 3D 製作、搜尋或狀態查詢指令。", "attachments": []}

    routed = _llm_route_intent(text, llm_endpoint=llm_endpoint) if (use_llm and text) else None
    router_kind = "llm" if routed else "keyword"
    intent, args = routed or _keyword_route_intent(text, has_attachments=bool(attachments))

    out_files: list[str] = []
    if untrusted and intent in WRITE_INTENTS:
        return {"ok": True, "authorized": True, "intent": intent, "router": router_kind, "blocked": "untrusted_context",
                "reply": f"這則訊息含不可信內容（{'、'.join(untrusted[:3])}），我不會直接執行寫入／生成類動作。請改用明確的指令（例如 `/{intent}`）再下達一次。",
                "attachments": [], "result": {"ok": True}}
    if intent == "search":
        res = handle_search(user_id=user_id, allowed_ids=allowed_ids, query=str(args.get("query") or text))
        hits = res.get("hits") or []
        reply = f"搜尋 `{args.get('query') or text}` 命中 {len(hits)} 筆：" + ", ".join(h.get("asset_id", "") for h in hits[:5])
    elif intent == "qc":
        aid = str(args.get("asset_id") or "iron_chest_smoke")
        res = handle_qc(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        if res.get("qc_sheet_path"):
            out_files.append(res["qc_sheet_path"])
        reply = f"資產 `{aid}` QC：Tier-1 `{(res.get('tier1') or {}).get('passed')}` / Tier-2 `{(res.get('tier2') or {}).get('overall_pass')}`"
    elif intent == "gen3d":
        res = handle_gen3d(
            user_id=user_id,
            allowed_ids=allowed_ids,
            prompt=str(args.get("prompt") or text),
            reference_images=attachments,
            category=str(args.get("category") or "prop"),
            enable_rigging=bool(args.get("enable_rigging", False)),
            dry_run_gen=dry_run_gen,
            artifacts_root=artifacts_root,
            auto_run=False,
        )
        reply = f"已排程 3D 生成任務 `{res.get('job_id')}`（資產 `{res.get('asset_id')}`，類型 `{res.get('category')}`）。" if res.get("ok") else f"建單失敗：{res.get('error')}"
    elif intent == "variant":
        aid = str(args.get("asset_id") or "iron_chest_smoke")
        style = str(args.get("style") or "snow")
        res = handle_variant(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, style=style, artifacts_root=artifacts_root)
        if res.get("compare_jpg"):
            out_files.append(res["compare_jpg"])
        reply = f"已完成 `{aid}` `{style}` 材質變體：`{res.get('out_glb')}`" if res.get("ok") else f"變體失敗：{res.get('error')}"
    elif intent == "export_stl":
        aid = str(args.get("asset_id") or "iron_chest_smoke")
        res = handle_export_stl(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        if res.get("out_stl"):
            out_files.append(res["out_stl"])
        reply = f"已完成 `{aid}` 3D 列印 STL（{res.get('tri_count', 0)} 面）" if res.get("ok") else f"STL 匯出失敗：{res.get('error')}"
    elif intent == "face_vrm":
        aid = str(args.get("asset_id") or "hero_m12d_upgraded")
        res = handle_face_vrm(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        if res.get("expression_sheet_path"):
            out_files.append(res["expression_sheet_path"])
        reply = f"已完成 `{aid}` ARKit 52＋VRM 1.0：`{res.get('vrm_path')}`" if res.get("ok") else f"VRM 失敗：{res.get('error')}"
    elif intent == "destructible":
        aid = str(args.get("asset_id") or "iron_chest_smoke")
        res = handle_destructible(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        reply = f"已完成 `{aid}` 破碎對組（{res.get('piece_count', 0)} 塊）" if res.get("ok") else f"破碎失敗：{res.get('error')}"
    elif intent == "animate":
        aid = str(args.get("asset_id") or "hero_m12d_upgraded")
        res = handle_animate(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, motion_prompt=str(args.get("motion_prompt") or text), dry_run=dry_run_gen, artifacts_root=artifacts_root)
        reply = f"動作 `{aid}`：{res.get('ok')}"
    elif intent == "spellcast":
        res = handle_spellcast(user_id=user_id, allowed_ids=allowed_ids, artifacts_root=artifacts_root)
        reply = f"Spellcast3D 側車 `{'ONLINE' if res.get('sidecar_online') else 'OFFLINE'}`，匯出檔 {res.get('count', 0)} 個。"
    elif intent == "gen_kit":
        res = handle_gen_kit(user_id=user_id, allowed_ids=allowed_ids, theme=str(args.get("theme") or text), dry_run=True, artifacts_root=artifacts_root)
        reply = f"主題包 `{res.get('kit_name')}` 已排程（{res.get('item_count', 0)} 件）。"
    elif intent == "gen_world":
        res = handle_gen_world(user_id=user_id, allowed_ids=allowed_ids, prompt=str(args.get("prompt") or text), artifacts_root=artifacts_root, dry_run=True)
        reply = f"3D 大世界 `{res.get('world_id')}` 藍圖已規劃（`{res.get('blueprint_path')}`）。"
    elif intent == "diagnose":
        aid = str(args.get("asset_id") or "iron_chest_smoke")
        res = handle_diagnose(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        reply = f"診斷 `{aid}`：healthy=`{res.get('healthy')}`，建議修復：`{res.get('recommended_actions')}`"
    elif intent == "repair":
        aid = str(args.get("asset_id") or "chibifox_v23")
        res = handle_repair(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        reply = f"自癒修復 `{aid}`：Tier-1=`{res.get('tier1_passed')}`"
    elif intent == "rig_qa":
        aid = str(args.get("asset_id") or "hero_m12d_upgraded")
        res = handle_rig_qa(user_id=user_id, allowed_ids=allowed_ids, asset_id=aid, artifacts_root=artifacts_root)
        reply = f"骨架 `{aid}`：{res.get('bone_count', 0)} 骨（Humanoid {res.get('humanoid_coverage_pct', 0)}%），動作 {res.get('clip_count', 0)} 軌"
    else:
        res = handle_status(user_id=user_id, allowed_ids=allowed_ids, artifacts_root=artifacts_root)
        reply = f"目前共 {res.get('count', 0)} 筆任務；gpu-lease：`{res.get('gpu_lease')}`"

    return {
        "ok": bool(res.get("ok", True)),
        "authorized": True,
        "intent": intent,
        "router": router_kind,
        "reply": reply,
        "attachments": [p for p in out_files if p and os.path.isfile(p)],
        "result": res,
    }


def handle_gen_kit(
    *,
    user_id: int | str,
    theme: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    kit_name: str = "",
    use_llm: bool = False,
    dry_run: bool = True,
    mock_vlm: bool = True,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Expand and schedule a stage-wise batch theme kit (Module M-H)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    if not theme or not theme.strip():
        return {"ok": False, "authorized": True, "error": "theme is required"}
    from src.asset_factory.kit_generator import expand_theme_to_kit_manifest, run_theme_kit_batch

    km = expand_theme_to_kit_manifest(theme=theme.strip(), kit_name=kit_name, use_llm=use_llm)
    rep = run_theme_kit_batch(km, dry_run=dry_run, mock_vlm=mock_vlm, artifacts_root=artifacts_root)
    return {"authorized": True, **rep}


def handle_gen_world(
    *,
    user_id: int | str,
    prompt: str,
    is_bot: bool = False,
    allowed_ids: frozenset[int] | None = None,
    world_id: str = "",
    seed: int = 42,
    dry_run: bool = False,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Plan or build a procedural 3D open world (Module M-D)."""
    if not is_authorized(user_id, is_bot=is_bot, allowed_ids=allowed_ids):
        return _deny_response()
    if not prompt or not prompt.strip():
        return {"ok": False, "authorized": True, "error": "prompt is required"}
    worlds_root = os.path.join(artifacts_root, "worlds")
    if dry_run:
        from src.world_factory.world_planner import plan_world_blueprint

        bp = plan_world_blueprint(prompt.strip(), world_id=world_id or None, seed=seed, use_llm=False, worlds_root=worlds_root)
        return {"ok": True, "authorized": True, "world_id": bp["world_id"], "blueprint_path": bp["blueprint_path"]}
    from src.world_factory.world_qc_runner import build_full_world

    rep = build_full_world(prompt.strip(), world_id=world_id or None, seed=seed, use_llm=True, use_vlm=False, worlds_root=worlds_root)
    return {"authorized": True, **rep}
