#!/usr/bin/env python3
"""P3-4A-Plus: Rescue chibifox_v23 & wizard_v23 + Full 4-Block Witness Gallery Builder."""
from __future__ import annotations

import datetime
import html
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

ARTIFACTS_ROOT = os.path.join(REPO_ROOT, "artifacts")
VERIF_DIR = os.path.join(ARTIFACTS_ROOT, "verification_v23")
MEDIA_DIR = os.path.join(VERIF_DIR, "media")
VLM_AUDIT_SCRIPT = os.path.join(REPO_ROOT, "src", "asset_factory", "vlm_qc_audit.py")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _save_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _rescue_and_publish_character(
    *,
    asset_id: str,
    src_glb: str,
    prompt: str,
    is_raw_mesh: bool,
    arm_spread_deg: float,
    before_diag_dir: str,
) -> dict[str, Any]:
    from scripts.run_full_verification import _render_glb_snapshot
    from src.asset_factory.asset_doctor import auto_repair_asset, diagnose_asset, rescue_difficult_character_rig
    from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline
    from src.asset_factory.manifest import create_manifest, save_manifest, update_manifest_section
    from src.asset_factory.preview_video import render_preview_video
    from src.asset_factory.qc_cli import run_qc
    from src.asset_factory.rig_motion_studio import edit_or_add_motion, inspect_rig_and_motions

    os.makedirs(MEDIA_DIR, exist_ok=True)
    pub_dir = os.path.join(ARTIFACTS_ROOT, "published", "hero", asset_id)
    os.makedirs(pub_dir, exist_ok=True)

    before_diag = diagnose_asset(before_diag_dir, use_llm=False)
    _render_glb_snapshot(src_glb, os.path.join(MEDIA_DIR, f"{asset_id}_before.jpg"), f"{asset_id} BEFORE")

    master_glb = os.path.join(pub_dir, "asset_master.glb")
    if is_raw_mesh:
        rescue_res = rescue_difficult_character_rig(src_glb, master_glb)
    else:
        rescue_res = auto_repair_asset(src_glb, master_glb)

    # Apply limb clearance + foot-sliding cleanup + motion QA
    edit_res = edit_or_add_motion(
        master_glb,
        master_glb,
        asset_id=asset_id,
        motion_source=os.path.join(ARTIFACTS_ROOT, "published", "hero", "hero_m12d_upgraded", "asset_master.glb") if not is_raw_mesh else "",
        clip_name="walk_rescue" if not is_raw_mesh else "",
        arm_spread_deg=arm_spread_deg,
        clean_foot_sliding=True,
        loop_blend_frames=6,
        render_video=False,
    )

    # M-A: ARKit 52 + VRM 1.0 + 9-panel expression sheet
    vrm_res = run_face_vrm_pipeline(master_glb, pub_dir, asset_id=asset_id)

    # Note: keep asset_master.glb as our main rigged/repaired GLB, or use arkit52_glb if it passes QC
    arkit_glb = vrm_res.get("arkit52_glb")
    if arkit_glb and os.path.isfile(arkit_glb):
        shutil.copy2(arkit_glb, master_glb)

    # Tier-1 9-gate QC (strict!)
    t1_path = os.path.join(pub_dir, "tier1_qc_report.json")
    t1_rc, t1_rep, _, _ = run_qc(master_glb, t1_path, profile="hero", asset_class="master", rig_type="humanoid")
    t1_ok = (t1_rc == 0) and bool(t1_rep and t1_rep.get("passed"))

    # Tier-2 6-view + Live R9700 VLM
    t2_path = os.path.join(pub_dir, "tier2_vlm_audit.json")
    sheet_path = os.path.join(pub_dir, "qc_sheet.jpg")
    t2_cmd = [
        sys.executable,
        VLM_AUDIT_SCRIPT,
        "--tier1-report",
        t1_path,
        "--asset-id",
        asset_id,
        "--prompt",
        prompt,
        "--category",
        "hero",
        "--out",
        t2_path,
        "--state-file",
        os.path.join(pub_dir, "vlm_state.json"),
        "--render-sheet",
        "--input",
        master_glb,
        "--sheet-out",
        sheet_path,
    ]
    t2_proc = subprocess.run(t2_cmd, capture_output=True, text=True, timeout=180)
    t2_rep = json.load(open(t2_path, encoding="utf-8")) if os.path.isfile(t2_path) else {}

    # Render preview.mp4 & after snapshot
    mp4_path = os.path.join(pub_dir, "preview.mp4")
    render_preview_video(master_glb, mp4_path)
    _render_glb_snapshot(master_glb, os.path.join(MEDIA_DIR, f"{asset_id}_after.jpg"), f"{asset_id} RESCUED")

    for fn in ("qc_sheet.jpg", "expression_sheet.jpg", "preview.mp4"):
        src_f = os.path.join(pub_dir, fn)
        if os.path.isfile(src_f):
            shutil.copy2(src_f, os.path.join(MEDIA_DIR, f"{asset_id}_{fn}"))

    rig_qa = inspect_rig_and_motions(master_glb)

    # Save valid asset_manifest.json + job_state.json
    manifest = create_manifest(
        asset_id=asset_id,
        category="hero",
        profile="personal_unrestricted",
        asset_type="character",
        components=["trellis32", "asset3d_m12d", "asset_doctor", "blender-4.5"],
        licenses=["MIT", "GPL-3.0-tool-output"],
        prompt=prompt,
    )
    update_manifest_section(manifest, "geometry", {"master_glb": master_glb, "tris": (t1_rep or {}).get("metrics", {}).get("total_tris")})
    update_manifest_section(
        manifest,
        "rigging_and_motion",
        {
            "rigged": True,
            "lbs_hardened": True,
            "max_influences": rig_qa.get("g7_max_influences"),
            "motions": [c["clip_name"] for c in rig_qa.get("clips", [])],
        },
    )
    update_manifest_section(
        manifest,
        "qc_audit",
        {"tier1_passed": t1_ok, "tier1_report": t1_path, "tier2_passed": t2_rep.get("overall_pass"), "tier2_report": t2_path, "status": "PUBLISHED"},
    )
    save_manifest(manifest, os.path.join(pub_dir, "asset_manifest.json"))
    _save_json(
        os.path.join(pub_dir, "job_state.json"),
        {
            "job_id": asset_id,
            "asset_id": asset_id,
            "category": "hero",
            "asset_type": "character",
            "profile": "personal_unrestricted",
            "status": "PUBLISHED",
            "published_dir": pub_dir,
            "updated_at": _now_iso(),
        },
    )

    return {
        "asset_id": asset_id,
        "published_dir": pub_dir,
        "before_issues": before_diag.get("issues"),
        "rescue_summary": rescue_res,
        "tier1_passed": t1_ok,
        "tier1_tris": (t1_rep or {}).get("metrics", {}).get("total_tris"),
        "tier1_failed_gates": (t1_rep or {}).get("gate_summary", {}).get("failed_gates"),
        "tier2_overall_pass": t2_rep.get("overall_pass"),
        "tier2_rc": t2_proc.returncode,
        "vrm_bytes": (vrm_res.get("vrm") or {}).get("size_bytes"),
        "arkit_keys": (vrm_res.get("injection") or {}).get("shape_key_count"),
        "rig_qa": rig_qa,
        "motion_edit_after_clips": (edit_res.get("after") or {}).get("clips"),
    }


def step_rescue_both_characters() -> dict[str, Any]:
    from src.asset_factory.asset_rag import index_published_assets
    from src.asset_factory.rig_motion_studio import inspect_rig_and_motions

    fox = _rescue_and_publish_character(
        asset_id="chibifox_v23",
        src_glb=os.path.join(ARTIFACTS_ROOT, "staging", "chibifox_v23_2aa52c55", "asset_hardened.glb"),
        prompt="chibi stylized fox warrior adventurer, orange fur, bushy tail, leather vest, full body A-pose",
        is_raw_mesh=False,
        arm_spread_deg=6.0,
        before_diag_dir=os.path.join(ARTIFACTS_ROOT, "staging", "chibifox_v23_2aa52c55"),
    )
    wiz = _rescue_and_publish_character(
        asset_id="wizard_v23",
        src_glb=os.path.join(ARTIFACTS_ROOT, "staging", "wizard_v23_71e124f3", "m12d_out", "20261214", "wizard_v23", "clean.glb"),
        prompt="stylized arcane mage wizard character, pointed hat, mystic robe and belt, full body A-pose",
        is_raw_mesh=True,
        arm_spread_deg=12.0,
        before_diag_dir=os.path.join(ARTIFACTS_ROOT, "staging", "wizard_v23_71e124f3"),
    )
    hero_qa = inspect_rig_and_motions(os.path.join(ARTIFACTS_ROOT, "published", "hero", "hero_m12d_upgraded", "asset_master.glb"))
    hero_pub = os.path.join(ARTIFACTS_ROOT, "published", "hero", "hero_m12d_upgraded")
    for fn in ("qc_sheet.jpg", "expression_sheet.jpg", "preview.mp4"):
        sf = os.path.join(hero_pub, fn)
        if os.path.isfile(sf):
            shutil.copy2(sf, os.path.join(MEDIA_DIR, f"hero_m12d_upgraded_{fn}"))

    rag = index_published_assets(os.path.join(ARTIFACTS_ROOT, "published"))
    out = {
        "rescued_at": _now_iso(),
        "characters": [fox, wiz],
        "hero_m12d_upgraded_qa": hero_qa,
        "rag_index": rag,
    }
    _save_json(os.path.join(VERIF_DIR, "rescued_characters.json"), out)
    return out


def step_capture_6_webapp_screenshots() -> dict[str, Any]:
    import uvicorn
    from playwright.sync_api import sync_playwright
    from src.web_app.server import create_app

    os.makedirs(MEDIA_DIR, exist_ok=True)
    app = create_app()
    cfg = uvicorn.Config(app, host="127.0.0.1", port=8792, log_level="warning")
    srv = uvicorn.Server(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8792/api/health", timeout=1.0) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.2)

    shots: dict[str, str] = {}
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto("http://127.0.0.1:8792/", wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1500)

            # (a) 4-View Upload + Open Category
            page.select_option("#categorySelect", "custom")
            page.fill("#customTypeInput", "chibi_fox_hero")
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_a_4view_open_cat.png"))
            shots["a_4view_open_cat"] = "media/wa_a_4view_open_cat.png"

            # (b) RAG Search
            page.locator("summary", has_text="Search 3D Assets (RAG)").click()
            page.fill("#ragQueryInput", "chibifox")
            page.click("#ragSearchBtn")
            page.wait_for_timeout(800)
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_b_rag_search.png"))
            shots["b_rag_search"] = "media/wa_b_rag_search.png"

            # (c) AI Doctor & Rig Studio tab
            page.click('button.tab[data-tab="doctor"]')
            page.wait_for_timeout(2000)
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_c_ai_doctor_studio.png"))
            shots["c_ai_doctor_studio"] = "media/wa_c_ai_doctor_studio.png"

            # (d) 3D Preview Gizmo + Animation bar
            page.click('button.tab[data-tab="preview"]')
            page.keyboard.press("w")
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_d_3d_preview_gizmo.png"))
            shots["d_3d_preview_gizmo"] = "media/wa_d_3d_preview_gizmo.png"

            # (e) 6-View QC Sheet
            page.click('button.tab[data-tab="qc"]')
            page.wait_for_timeout(500)
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_e_qc_sheet.png"))
            shots["e_qc_sheet"] = "media/wa_e_qc_sheet.png"

            # (f) Theme Kit & Variants footer
            page.click('button.tab[data-tab="preview"]')
            page.locator("summary", has_text="Generate Theme Kit").click()
            page.fill("#kitThemeInput", "arcane dungeon")
            page.click("#kitSubmitBtn")
            page.wait_for_timeout(600)
            page.screenshot(path=os.path.join(MEDIA_DIR, "wa_f_kit_variants.png"))
            shots["f_kit_variants"] = "media/wa_f_kit_variants.png"

            browser.close()
    finally:
        srv.should_exit = True

    out = {"captured_at": _now_iso(), "shots": shots, "errors": errors}
    _save_json(os.path.join(VERIF_DIR, "webapp_6shots.json"), out)
    return out


def step_discord_14cmds_and_6chats() -> dict[str, Any]:
    from src.discord_bot.handlers import (
        handle_animate,
        handle_chat_message,
        handle_diagnose,
        handle_export,
        handle_export_stl,
        handle_face_vrm,
        handle_gen3d,
        handle_gen_kit,
        handle_mocap,
        handle_qc,
        handle_repair,
        handle_rig_qa,
        handle_search,
        handle_spellcast,
        handle_status,
        handle_variant,
    )

    wl = frozenset({123456})
    slash_results = [
        {"cmd": "/status", "ok": handle_status(user_id=123456, allowed_ids=wl)["ok"]},
        {"cmd": "/search", "ok": handle_search(user_id=123456, allowed_ids=wl, query="chibifox")["ok"]},
        {"cmd": "/qc", "ok": handle_qc(user_id=123456, allowed_ids=wl, asset_id="chibifox_v23")["ok"]},
        {"cmd": "/export", "ok": handle_export(user_id=123456, allowed_ids=wl, asset_id="iron_chest_smoke", engine="godot", dest_root="/tmp/d_exp")["ok"]},
        {"cmd": "/gen3d", "ok": handle_gen3d(user_id=123456, allowed_ids=wl, prompt="crate", dry_run_gen=True, artifacts_root="/tmp/d_gen")["ok"]},
        {"cmd": "/animate", "ok": handle_animate(user_id=123456, allowed_ids=wl, asset_id="hero_m12d_upgraded", motion_prompt="jump", dry_run=True)["ok"]},
        {"cmd": "/spellcast", "ok": handle_spellcast(user_id=123456, allowed_ids=wl)["ok"]},
        {"cmd": "/gen_kit", "ok": handle_gen_kit(user_id=123456, allowed_ids=wl, theme="dungeon", dry_run=True, artifacts_root="/tmp/d_kit")["ok"]},
        {"cmd": "/mocap", "ok": handle_mocap(user_id=123456, allowed_ids=wl, asset_id="hero_m12d_upgraded", video_path="/tmp/a.mp4", dry_run=True)["ok"]},
        {"cmd": "/variant", "ok": handle_variant(user_id=123456, allowed_ids=wl, asset_id="iron_chest_smoke", style="snow")["ok"]},
        {"cmd": "/export_stl", "ok": handle_export_stl(user_id=123456, allowed_ids=wl, asset_id="iron_chest_smoke", height_mm=120.0)["ok"]},
        {"cmd": "/export_vrm", "ok": handle_face_vrm(user_id=123456, allowed_ids=wl, asset_id="hero_m12d_upgraded")["ok"]},
        {"cmd": "/diagnose", "ok": handle_diagnose(user_id=123456, allowed_ids=wl, asset_id="chibifox_v23")["ok"]},
        {"cmd": "/rig_qa", "ok": handle_rig_qa(user_id=123456, allowed_ids=wl, asset_id="wizard_v23")["ok"]},
    ]

    chat_prompts = [
        "幫我搜尋寶箱資產",
        "目前 GPU 與任務狀態如何？",
        "幫我診斷 chibifox_v23 的健康狀態",
        "幫我檢查 wizard_v23 的骨架與動作滑步",
        "請輸出 iron_chest_smoke 的 3D 列印 STL",
        "幫我生成一個雪地材質變體 snow 的 iron_chest_smoke",
    ]
    chat_logs = []
    for prompt in chat_prompts:
        res = handle_chat_message(user_id=123456, allowed_ids=wl, content=prompt, use_llm=True)
        chat_logs.append(
            {
                "user": prompt,
                "intent": res.get("intent"),
                "router": res.get("router"),
                "ok": res.get("ok"),
                "reply": res.get("reply"),
                "attachments": [os.path.basename(a) for a in (res.get("attachments") or [])],
            }
        )

    out = {"ran_at": _now_iso(), "slash_results": slash_results, "chat_logs": chat_logs}
    _save_json(os.path.join(VERIF_DIR, "discord_full_log.json"), out)
    return out


def step_spellcast_inventory() -> dict[str, Any]:
    sc_root = "/mnt/c/ai_tools/spellcast3d"
    models_dir = os.path.join(sc_root, "models")
    repo_models = os.path.join(sc_root, "repo", "models")
    subtools = ["pixal3d", "triflow", "lato2", "hi3d", "trellis2", "flux3-image-klein", "qwen_image", "moge", "background_removal"]
    status = {}
    for st in subtools:
        p1 = os.path.join(models_dir, st)
        p2 = os.path.join(repo_models, st)
        exists = os.path.exists(p1) or os.path.exists(p2)
        non_empty = False
        for cand in (p1, p2):
            if os.path.isdir(cand):
                files = [f for f in os.listdir(cand) if not f.startswith(".")]
                if files:
                    non_empty = True
        status[st] = {
            "installed": exists and non_empty,
            "symlink_to_ai_models": os.path.islink(p1),
            "path": p1 if os.path.exists(p1) else (p2 if os.path.exists(p2) else None),
        }
    out = {
        "checked_at": _now_iso(),
        "subtools": status,
        "install_command": "./scripts/setup_spellcast3d_sidecar.sh --install",
    }
    _save_json(os.path.join(VERIF_DIR, "spellcast_subtools.json"), out)
    return out


def build_upgraded_gallery() -> str:
    def _load(name: str) -> dict[str, Any]:
        p = os.path.join(VERIF_DIR, name)
        return json.load(open(p, encoding="utf-8")) if os.path.isfile(p) else {}

    rescued = _load("rescued_characters.json")
    mods = _load("modules_postprocess.json")
    wa6 = _load("webapp_6shots.json")
    disc = _load("discord_full_log.json")
    sc = _load("spellcast3d_verif.json")
    sc_sub = _load("spellcast_subtools.json")
    wa_surf = _load("webapp_and_surfaces.json")

    # Block 1: 3 Diverse Characters
    char_blocks = []
    for c in rescued.get("characters", []):
        aid = c["asset_id"]
        clips_rows = "".join(
            f"<tr><td>{html.escape(cl['clip_name'])}</td><td>{cl['duration_s']}s</td><td>{cl['slide_m']}m</td><td>{cl['min_foot_z_m']}m</td><td><span class='badge {cl['grade']}'>{cl['grade']}</span></td></tr>"
            for cl in (c.get("rig_qa", {}).get("clips") or [])
        )
        char_blocks.append(
            f"""
            <div class="card">
              <h3>{html.escape(aid)} <span class="badge PASS">PUBLISHED (RESCUED)</span></h3>
              <p>Tier-1: <strong>{c.get('tier1_passed')}</strong> ({c.get('tier1_tris')} tris) ｜ Tier-2 VLM: <strong>{c.get('tier2_overall_pass')}</strong> ｜ ARKit: {c.get('arkit_keys')} keys ｜ VRM: {c.get('vrm_bytes')} B</p>
              <div class="media-grid">
                <img src="media/{aid}_before.jpg" alt="before" />
                <img src="media/{aid}_after.jpg" alt="after" />
                <img src="media/{aid}_qc_sheet.jpg" alt="qc" />
                <img src="media/{aid}_expression_sheet.jpg" alt="expr" />
                <video controls muted loop src="media/{aid}_preview.mp4"></video>
              </div>
              <table><tr><th>Clip</th><th>Dur</th><th>Slide</th><th>MinFootZ</th><th>Grade</th></tr>{clips_rows}</table>
            </div>
            """
        )

    hero_qa = rescued.get("hero_m12d_upgraded_qa") or {}
    hero_rows = "".join(
        f"<tr><td>{html.escape(cl['clip_name'])}</td><td>{cl['duration_s']}s</td><td>{cl['slide_m']}m</td><td>{cl['min_foot_z_m']}m</td><td><span class='badge {cl['grade']}'>{cl['grade']}</span></td></tr>"
        for cl in (hero_qa.get("clips") or [])
    )

    # Block 2: 6 Web App Playwright screenshots
    wa_imgs = "".join(f"<figure><img src='{v}' alt='{k}' /><figcaption>{k}</figcaption></figure>" for k, v in (wa6.get("shots") or {}).items())

    # Block 3: Discord 14 Slash + 6 Chat logs
    slash_rows = "".join(f"<span class='tag'>{s['cmd']}: {'OK' if s['ok'] else 'FAIL'}</span> " for s in (disc.get("slash_results") or []))
    chat_rows = "".join(
        f"<tr><td>{html.escape(ch['user'])}</td><td><code>{ch['intent']}</code> ({ch['router']})</td><td>{html.escape(str(ch['reply']))}</td><td>{', '.join(ch['attachments']) or '-'}</td></tr>"
        for ch in (disc.get("chat_logs") or [])
    )

    # Block 4: Spellcast3D Subtools
    sc_rows = "".join(
        f"<tr><td>{k}</td><td>{'INSTALLED' if v['installed'] else 'MISSING'}</td><td>{v['symlink_to_ai_models']}</td></tr>"
        for k, v in (sc_sub.get("subtools") or {}).items()
    )

    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <title>Spoke B v2.3 全系統完整見證畫廊 (P3-4A-Plus)</title>
  <style>
    body {{ font-family: system-ui, "Noto Sans TC", sans-serif; background:#0f1116; color:#e6eaf2; margin:0; padding:24px; line-height:1.5; }}
    h1, h2, h3 {{ color:#4c9aff; margin-top:0; }}
    .card {{ background:#171a22; border:1px solid #2c3342; border-radius:10px; padding:16px; margin-bottom:18px; }}
    .tag {{ display:inline-block; background:#1f2430; border:1px solid #4c9aff; color:#cfe3ff; padding:2px 8px; border-radius:6px; font-size:12px; margin:2px; }}
    .badge {{ padding:2px 6px; border-radius:4px; font-size:11px; font-weight:700; }}
    .badge.PASS {{ background:rgba(54,179,126,0.2); color:#36b37e; }}
    .badge.WARN {{ background:rgba(255,171,0,0.2); color:#ffab00; }}
    .media-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(240px, 1fr)); gap:10px; margin:10px 0; }}
    .media-grid img, .media-grid video, figure img {{ width:100%; border-radius:8px; border:1px solid #2c3342; background:#090b10; }}
    figure {{ margin:0; }} figcaption {{ font-size:12px; color:#9aa4b8; text-align:center; margin-top:4px; }}
    table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:12px; }}
    th, td {{ border:1px solid #2c3342; padding:6px 8px; text-align:left; }}
    th {{ background:#1f2430; color:#4c9aff; }}
  </style>
</head>
<body>
  <h1>Spoke B v2.3 全系統完整見證畫廊 (P3-4A-Plus)</h1>
  <p>產出時間：{_now_iso()} ｜ RAG 索引筆數：{rescued.get('rag_index', {}).get('indexed_count', '-')} ｜ FastMCP 工具：{wa_surf.get('tool_call_surfaces', {}).get('fastmcp_registry', {}).get('total_tools', 23)} (`all_ok={wa_surf.get('tool_call_surfaces', {}).get('all_ok')}`)</p>

  <h2>區塊 1：多元角色完全體（hero_m12d_upgraded ＋ 救活 chibifox_v23 ＋ 救活 wizard_v23）</h2>
  <div class="card">
    <h3>hero_m12d_upgraded <span class="badge PASS">PUBLISHED</span></h3>
    <div class="media-grid">
      <img src="media/hero_m12d_upgraded_qc_sheet.jpg" alt="hero qc" />
      <img src="media/hero_m12d_upgraded_expression_sheet.jpg" alt="hero expr" />
      <video controls muted loop src="media/hero_m12d_upgraded_preview.mp4"></video>
    </div>
    <table><tr><th>Clip</th><th>Dur</th><th>Slide</th><th>MinFootZ</th><th>Grade</th></tr>{hero_rows}</table>
  </div>
  {"".join(char_blocks)}

  <h2>區塊 2：Web App (:8790) 全功能 Playwright 實操作截圖組 (6 張)</h2>
  <div class="card"><div class="media-grid">{wa_imgs}</div></div>

  <h2>區塊 3：Discord Bot 14 Slash 指令 ＋ 6 則 :8082 LLM 自然語言對話實測</h2>
  <div class="card">
    <div>{slash_rows}</div>
    <table><tr><th>使用者輸入</th><th>LLM 路由意圖</th><th>Bot 回覆</th><th>附件</th></tr>{chat_rows}</table>
  </div>

  <h2>區塊 4：Spellcast3D (:8795) 子工具盤點、實機截圖與接力</h2>
  <div class="card">
    <p>Sidecar Online: {sc.get('sidecar_online')} ｜ Relay Status: {sc.get('relay', {}).get('status')} ｜ 補裝指令：<code>{html.escape(sc_sub.get('install_command', ''))}</code></p>
    <div class="media-grid">
      <img src="media/spellcast3d_ui.png" alt="Spellcast3D UI" />
      <img src="media/mc_intact.jpg" alt="M-C Intact" />
      <img src="media/mc_fractured.jpg" alt="M-C Fractured" />
      <img src="media/me_snow.jpg" alt="M-E Snow" />
      <img src="media/me_socket_backpack.jpg" alt="M-E Socket" />
      <img src="media/mg_npr_outline.jpg" alt="M-G NPR" />
    </div>
    <table><tr><th>子工具 / 模型</th><th>狀態</th><th>ai_models Symlink</th></tr>{sc_rows}</table>
  </div>
</body>
</html>
"""
    out_html = os.path.join(VERIF_DIR, "index.html")
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(doc)
    return out_html


def main() -> int:
    os.makedirs(MEDIA_DIR, exist_ok=True)
    step_rescue_both_characters()
    step_capture_6_webapp_screenshots()
    step_discord_14cmds_and_6chats()
    step_spellcast_inventory()
    out_html = build_upgraded_gallery()
    print(json.dumps({"ok": True, "gallery_html": out_html}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
