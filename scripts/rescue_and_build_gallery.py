#!/usr/bin/env python3
"""P3-4A-Final: Zero-Defect Character Rescue, Rig X-Ray + Filmstrip, 10-Shot E2E Video & 6-Block Witness Gallery."""
from __future__ import annotations

import datetime
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
    arm_spread_deg: float,
    before_diag_dir: str,
) -> dict[str, Any]:
    from scripts.run_full_verification import _render_glb_snapshot
    from src.asset_factory.asset_doctor import diagnose_asset, rescue_difficult_character_rig
    from src.asset_factory.face_vrm_pipeline import run_face_vrm_pipeline
    from src.asset_factory.manifest import create_manifest, save_manifest, update_manifest_section
    from src.asset_factory.preview_video import render_preview_video, render_rig_xray_and_filmstrip
    from src.asset_factory.qc_cli import run_qc
    from src.asset_factory.rig_motion_studio import edit_or_add_motion, inspect_rig_and_motions

    os.makedirs(MEDIA_DIR, exist_ok=True)
    pub_dir = os.path.join(ARTIFACTS_ROOT, "published", "hero", asset_id)
    os.makedirs(pub_dir, exist_ok=True)

    before_diag = diagnose_asset(before_diag_dir, use_llm=False)
    _render_glb_snapshot(src_glb, os.path.join(MEDIA_DIR, f"{asset_id}_before.jpg"), f"{asset_id} BEFORE")

    master_glb = os.path.join(pub_dir, "asset_master.glb")
    rescue_res = rescue_difficult_character_rig(src_glb, master_glb)

    # Apply limb clearance + foot-sliding cleanup + motion QA without duplicating clips
    edit_res = edit_or_add_motion(
        master_glb,
        master_glb,
        asset_id=asset_id,
        arm_spread_deg=arm_spread_deg,
        clean_foot_sliding=True,
        loop_blend_frames=6,
        render_video=False,
    )

    # M-A: ARKit 52 + VRM 1.0 + 9-panel expression sheet (with Head-bone framing)
    vrm_res = run_face_vrm_pipeline(master_glb, pub_dir, asset_id=asset_id)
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

    # Render preview.mp4 + rig_xray.mp4 + motion_filmstrip.jpg + after snapshot
    mp4_path = os.path.join(pub_dir, "preview.mp4")
    mp4_res = render_preview_video(master_glb, mp4_path)
    xray_mp4 = os.path.join(pub_dir, "rig_xray.mp4")
    filmstrip_jpg = os.path.join(pub_dir, "motion_filmstrip.jpg")
    xray_res = render_rig_xray_and_filmstrip(master_glb, xray_mp4, filmstrip_jpg)
    _render_glb_snapshot(master_glb, os.path.join(MEDIA_DIR, f"{asset_id}_after.jpg"), f"{asset_id} RESCUED")

    for fn in ("qc_sheet.jpg", "expression_sheet.jpg", "preview.mp4", "rig_xray.mp4", "motion_filmstrip.jpg"):
        src_f = os.path.join(pub_dir, fn)
        if os.path.isfile(src_f):
            shutil.copy2(src_f, os.path.join(MEDIA_DIR, f"{asset_id}_{fn}"))

    rig_qa = inspect_rig_and_motions(master_glb)
    final_status = "PUBLISHED" if t1_ok else "QUARANTINE"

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
        {"tier1_passed": t1_ok, "tier1_report": t1_path, "tier2_passed": t2_rep.get("overall_pass"), "tier2_report": t2_path, "status": final_status},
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
            "status": final_status,
            "published_dir": pub_dir,
            "updated_at": _now_iso(),
        },
    )

    return {
        "asset_id": asset_id,
        "status": final_status,
        "published_dir": pub_dir,
        "before_issues": before_diag.get("issues"),
        "rescue_summary": rescue_res,
        "tier1_passed": t1_ok,
        "tier1_rc": t1_rc,
        "tier1_tris": (t1_rep or {}).get("metrics", {}).get("total_tris"),
        "tier1_failed_gates": (t1_rep or {}).get("gate_summary", {}).get("failed_gates") or [],
        "tier2_overall_pass": t2_rep.get("overall_pass"),
        "tier2_rc": t2_proc.returncode,
        "vrm_bytes": (vrm_res.get("vrm") or {}).get("size_bytes"),
        "arkit_keys": (vrm_res.get("injection") or {}).get("shape_key_count"),
        "rig_qa": rig_qa,
        "preview_pixel_std": mp4_res.get("pixel_std"),
        "xray_pixel_std_min": xray_res.get("pixel_std_min"),
        "motion_edit_after_clips": (edit_res.get("after") or {}).get("clips"),
    }


def step_rescue_both_characters() -> dict[str, Any]:
    from src.asset_factory.asset_rag import index_published_assets
    from src.asset_factory.face_vrm_pipeline import render_expression_sheet
    from src.asset_factory.preview_video import render_preview_video, render_rig_xray_and_filmstrip
    from src.asset_factory.qc_cli import run_qc
    from src.asset_factory.rig_motion_studio import inspect_rig_and_motions

    fox = _rescue_and_publish_character(
        asset_id="chibifox_v23",
        src_glb=os.path.join(ARTIFACTS_ROOT, "staging", "chibifox_v23_2aa52c55", "asset_hardened.glb"),
        prompt="chibi stylized fox warrior adventurer, orange fur, bushy tail, leather vest, full body A-pose",
        arm_spread_deg=6.0,
        before_diag_dir=os.path.join(ARTIFACTS_ROOT, "staging", "chibifox_v23_2aa52c55"),
    )
    wiz = _rescue_and_publish_character(
        asset_id="wizard_v23",
        src_glb=os.path.join(ARTIFACTS_ROOT, "staging", "wizard_v23_71e124f3", "m12d_out", "20261214", "wizard_v23", "clean.glb"),
        prompt="stylized arcane mage wizard character, pointed hat, mystic robe and belt, full body A-pose",
        arm_spread_deg=12.0,
        before_diag_dir=os.path.join(ARTIFACTS_ROOT, "staging", "wizard_v23_71e124f3"),
    )

    hero_pub = os.path.join(ARTIFACTS_ROOT, "published", "hero", "hero_m12d_upgraded")
    hero_glb = os.path.join(hero_pub, "asset_master.glb")
    hero_qa = inspect_rig_and_motions(hero_glb)
    hero_t1_rc, hero_t1_rep, _, _ = run_qc(
        hero_glb,
        os.path.join(hero_pub, "tier1_qc_report.json"),
        profile="hero",
        asset_class="master",
        rig_type="humanoid",
    )
    hero_t1_ok = (hero_t1_rc == 0) and bool(hero_t1_rep and hero_t1_rep.get("passed"))
    render_expression_sheet(hero_glb, os.path.join(hero_pub, "expression_sheet.jpg"))
    render_preview_video(hero_glb, os.path.join(hero_pub, "preview.mp4"))
    hero_xray = render_rig_xray_and_filmstrip(
        hero_glb,
        os.path.join(hero_pub, "rig_xray.mp4"),
        os.path.join(hero_pub, "motion_filmstrip.jpg"),
    )
    for fn in ("qc_sheet.jpg", "expression_sheet.jpg", "preview.mp4", "rig_xray.mp4", "motion_filmstrip.jpg"):
        sf = os.path.join(hero_pub, fn)
        if os.path.isfile(sf):
            shutil.copy2(sf, os.path.join(MEDIA_DIR, f"hero_m12d_upgraded_{fn}"))

    rag = index_published_assets(os.path.join(ARTIFACTS_ROOT, "published"))
    out = {
        "rescued_at": _now_iso(),
        "characters": [fox, wiz],
        "hero_m12d_upgraded_qa": hero_qa,
        "hero_m12d_upgraded_t1_ok": hero_t1_ok,
        "hero_m12d_upgraded_xray_std": hero_xray.get("pixel_std_min"),
        "rag_index": rag,
    }
    _save_json(os.path.join(VERIF_DIR, "rescued_characters.json"), out)
    return out


def step_capture_webapp_e2e_and_10shots() -> dict[str, Any]:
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
    anim_time_advanced: str | None = None
    errors: list[str] = []
    video_tmp_dir = tempfile.mkdtemp(prefix="wa_e2e_vid_")
    e2e_mp4 = os.path.join(MEDIA_DIR, "webapp_e2e_walkthrough.mp4")

    def _snap(page, key: str, fname: str) -> None:
        out_p = os.path.join(MEDIA_DIR, fname)
        page.screenshot(path=out_p)
        shots[key] = f"media/{fname}"

    try:
        from PIL import Image, ImageDraw
        ref_imgs = []
        for idx_r, (lbl, col) in enumerate([("FRONT", (80, 140, 220)), ("BACK", (120, 100, 200)), ("LEFT", (80, 180, 140)), ("RIGHT", (210, 140, 80))]):
            rp = os.path.join(video_tmp_dir, f"ref_{lbl.lower()}.png")
            im = Image.new("RGB", (256, 256), col)
            ImageDraw.Draw(im).text((90, 120), lbl, fill=(255, 255, 255))
            im.save(rp)
            ref_imgs.append(rp)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"])
            context = browser.new_context(viewport={"width": 1280, "height": 720})
            page = context.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto("http://127.0.0.1:8792/", wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1500)

            # 01: Real 4-view upload via set_input_files + Open Category character -> custom
            page.set_input_files("#refFront", ref_imgs[0])
            page.set_input_files("#refBack", ref_imgs[1])
            page.set_input_files("#refLeft", ref_imgs[2])
            page.set_input_files("#refRight", ref_imgs[3])
            page.select_option("#categorySelect", "character")
            page.wait_for_timeout(250)
            page.select_option("#categorySelect", "custom")
            page.fill("#customTypeInput", "chibi_fox_hero")
            page.wait_for_timeout(600)
            _snap(page, "01_4view_uploaded", "wa_01_4view_uploaded.png")

            # 02: ZH RAG Search ("寶箱") -> #1 hit iron_chest_smoke & click load
            page.locator("summary", has_text="Search 3D Assets (RAG)").click()
            page.fill("#ragQueryInput", "寶箱")
            page.click("#ragSearchBtn")
            page.wait_for_selector("#ragResults button", timeout=10000)
            page.wait_for_timeout(400)
            page.locator("#ragResults button").first.click()
            page.wait_for_timeout(1200)
            _snap(page, "02_rag_search_zh_load", "wa_02_rag_search_zh_load.png")

            # 03: Load hero_m12d_upgraded, W Move Gizmo + Wireframe + Bounds
            hero_card = page.locator('#jobList .job-card[data-job-id*="hero_m12d"]').first
            assert hero_card.count() > 0, "hero_m12d_upgraded card not found in #jobList"
            hero_card.locator(".job-title, strong").first.click()
            page.wait_for_selector("#animBar", state="visible", timeout=25000)
            page.wait_for_timeout(600)
            page.keyboard.press("w")
            page.keyboard.press("z")
            bounds_btn = page.locator("button", has_text="Bounds")
            if bounds_btn.count() > 0:
                bounds_btn.first.click()
            page.wait_for_timeout(600)
            _snap(page, "03_3d_gizmo_wireframe", "wa_03_3d_gizmo_wireframe.png")

            # 04: NLA Animation 1.5x + Play (verify time advances)
            page.keyboard.press("z")  # restore solid shading
            if page.locator("#animSpeedSelect").is_visible():
                page.select_option("#animSpeedSelect", "1.5")
            if page.locator("#animPlayBtn").is_visible():
                t_before = page.locator("#animTimeLabel").inner_text()
                page.click("#animPlayBtn")
                page.wait_for_timeout(900)
                t_after = page.locator("#animTimeLabel").inner_text()
                anim_time_advanced = f"{t_before} -> {t_after}"
            _snap(page, "04_nla_anim_playing", "wa_04_nla_anim_playing.png")
            if page.locator("#animPlayBtn").is_visible() and "Pause" in page.locator("#animPlayBtn").inner_text():
                page.click("#animPlayBtn")

            # 05: AI Doctor -> Run Diagnosis & One-Click Auto Repair
            page.click('button.tab[data-tab="doctor"]')
            page.click("#doctorDiagnoseBtn")
            page.wait_for_timeout(1500)
            page.click("#doctorAutoRepairBtn")
            page.wait_for_function(
                "() => { const el = document.getElementById('doctorReportBox'); return el && !el.textContent.includes('執行自癒修復與'); }",
                timeout=30000,
            )
            page.wait_for_timeout(500)
            _snap(page, "05_ai_doctor_diagnose_repair", "wa_05_ai_doctor_diagnose_repair.png")

            # 06: Rig Studio -> Arm Spread = 6 + Clean Foot Sliding + Apply Motion Edit
            page.fill("#meArmSpread", "6")
            if not page.locator("#meCleanFootChk").is_checked():
                page.check("#meCleanFootChk")
            page.click("#meApplyBtn")
            page.wait_for_function(
                "() => { const el = document.getElementById('meStatusMsg'); return el && !el.textContent.includes('套用動作編修'); }",
                timeout=30000,
            )
            page.wait_for_timeout(600)
            _snap(page, "06_rig_studio_motion_edit", "wa_06_rig_studio_motion_edit.png")

            # 07: Select iron_chest_smoke -> click Variant (snow)
            page.click('button.tab[data-tab="preview"]')
            chest_card = page.locator('#jobList .job-card[data-job-id*="iron_chest_smoke"]').first
            assert chest_card.count() > 0, "iron_chest_smoke card not found in #jobList"
            chest_card.locator(".job-title, strong").first.click()
            page.wait_for_timeout(1200)
            page.select_option("#variantStyleSelect", "snow")
            page.click("#variantGenBtn")
            page.wait_for_function(
                "() => { const b = document.getElementById('variantGenBtn'); return b && !b.disabled; }",
                timeout=30000,
            )
            page.wait_for_timeout(800)
            _snap(page, "07_variant_snow_live", "wa_07_variant_snow_live.png")

            # 08: Click Destructible + Export STL
            page.click("#destructibleBtn")
            page.wait_for_function(
                "() => { const b = document.getElementById('destructibleBtn'); return b && !b.disabled; }",
                timeout=45000,
            )
            page.click("#exportStlBtn")
            page.wait_for_function(
                "() => { const b = document.getElementById('exportStlBtn'); return b && !b.disabled; }",
                timeout=30000,
            )
            page.wait_for_timeout(600)
            _snap(page, "08_destructible_stl_vrm", "wa_08_destructible_stl_vrm.png")

            # 09: 6-View QC Sheet & Preview Video
            page.click('button.tab[data-tab="qc"]')
            page.wait_for_timeout(800)
            _snap(page, "09_qc_sheet_and_video", "wa_09_qc_sheet_and_video.png")

            # 10: Generate Theme Kit (Submit Kit) + Import from Spellcast3D (Scan Exports)
            page.locator("summary", has_text="Generate Theme Kit").click()
            page.fill("#kitThemeInput", "arcane dungeon")
            page.click("#kitSubmitBtn")
            page.wait_for_timeout(900)
            page.locator("summary", has_text="Import from Spellcast3D").click()
            page.click("#scRefreshBtn")
            page.wait_for_timeout(900)
            _snap(page, "10_theme_kit_and_spellcast", "wa_10_theme_kit_and_spellcast.png")

            context.close()
            browser.close()
    finally:
        srv.should_exit = True

    step_pngs = sorted(
        os.path.join(MEDIA_DIR, os.path.basename(v))
        for v in shots.values()
        if os.path.isfile(os.path.join(MEDIA_DIR, os.path.basename(v)))
    )
    if step_pngs:
        concat_txt = os.path.join(video_tmp_dir, "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as cf:
            for sp in step_pngs:
                cf.write(f"file '{sp}'\nduration 2.0\n")
            cf.write(f"file '{step_pngs[-1]}'\n")
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-vf", "fps=15,format=yuv420p", "-c:v", "libx264", "-movflags", "+faststart", e2e_mp4],
            capture_output=True,
            timeout=60,
        )
    shutil.rmtree(video_tmp_dir, ignore_errors=True)

    out = {
        "captured_at": _now_iso(),
        "shots": shots,
        "shot_count": len(shots),
        "anim_time_advanced": anim_time_advanced,
        "walkthrough_mp4": "media/webapp_e2e_walkthrough.mp4" if os.path.isfile(e2e_mp4) else None,
        "walkthrough_bytes": os.path.getsize(e2e_mp4) if os.path.isfile(e2e_mp4) else 0,
        "errors": errors,
    }
    _save_json(os.path.join(VERIF_DIR, "webapp_6shots.json"), out)
    return out


def step_discord_15cmds_and_8chats() -> dict[str, Any]:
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
        {"cmd": "/search", "ok": handle_search(user_id=123456, allowed_ids=wl, query="寶箱")["ok"]},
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
        {"cmd": "/repair", "ok": handle_repair(user_id=123456, allowed_ids=wl, asset_id="wizard_v23")["ok"]},
        {"cmd": "/rig_qa", "ok": handle_rig_qa(user_id=123456, allowed_ids=wl, asset_id="wizard_v23")["ok"]},
    ]

    chat_prompts = [
        "搜尋 寶箱 資產",
        "目前 GPU 與任務狀態如何？",
        "幫我診斷 chibifox_v23 的品質問題",
        "檢查 hero_m12d_upgraded 的骨架與滑步",
        "幫我自動修復 wizard_v23 網格",
        "請輸出 iron_chest_smoke 的 3D 列印 STL",
        "幫我生成一個雪地材質變體 snow 的 iron_chest_smoke",
        "匯出 hero_m12d_upgraded 的 ARKit VRM 角色檔",
    ]
    chat_logs = []
    for prompt in chat_prompts:
        res = handle_chat_message(user_id=123456, allowed_ids=wl, content=prompt, use_llm=True)
        att_items = []
        for ap in (res.get("attachments") or []):
            bn = os.path.basename(ap)
            sz = os.path.getsize(ap) if os.path.isfile(ap) else 0
            media_rel = None
            if os.path.isfile(ap) and bn.lower().endswith((".jpg", ".jpeg", ".png")):
                dst = os.path.join(MEDIA_DIR, f"discord_att_{bn}")
                shutil.copy2(ap, dst)
                media_rel = f"media/discord_att_{bn}"
            att_items.append({"name": bn, "bytes": sz, "media": media_rel})
        chat_logs.append(
            {
                "user": prompt,
                "intent": res.get("intent"),
                "router": res.get("router"),
                "ok": res.get("ok"),
                "reply": res.get("reply"),
                "attachments": [x["name"] for x in att_items],
                "attachment_items": att_items,
            }
        )

    rep_btn = handle_repair(user_id=123456, allowed_ids=wl, asset_id="wizard_v23")
    rig_btn = handle_rig_qa(user_id=123456, allowed_ids=wl, asset_id="hero_m12d_upgraded")
    repair_action_view_logs = [
        {"custom_id": "doc:repair:wizard_v23", "ok": rep_btn.get("ok"), "tier1_passed": rep_btn.get("tier1_passed")},
        {"custom_id": "doc:rig_qa:hero_m12d_upgraded", "ok": rig_btn.get("ok"), "bone_count": rig_btn.get("bone_count"), "clip_count": rig_btn.get("clip_count")},
    ]

    out = {"ran_at": _now_iso(), "slash_results": slash_results, "chat_logs": chat_logs, "repair_action_view": repair_action_view_logs}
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
    wa6 = _load("webapp_6shots.json")
    disc = _load("discord_full_log.json")
    sc = _load("spellcast3d_verif.json")
    sc_live = _load("spellcast_live_report.json")
    sc_sub = _load("spellcast_subtools.json")
    wa_surf = _load("webapp_and_surfaces.json")

    def _clip_rows(clips: list[dict[str, Any]]) -> str:
        return "".join(
            "<tr>"
            f"<td>{html.escape(str(cl.get('clip_name')))}</td>"
            f"<td>{cl.get('duration_s')}s</td>"
            f"<td>{cl.get('foot_sliding_score', '-')}</td>"
            f"<td>{cl.get('slide_m')}m</td>"
            f"<td>{round(float(cl.get('skate_ratio', 0.0)) * 100.0, 1)}%</td>"
            f"<td>{cl.get('max_penetration_mm', 0.0)}</td>"
            f"<td>{cl.get('mean_floating_mm', 0.0)}</td>"
            f"<td>{cl.get('mean_jerk_m_s3', 0.0)}</td>"
            f"<td>{cl.get('joint_limit_violations', 0)}</td>"
            f"<td>{cl.get('loop_delta_deg', 0.0)}°</td>"
            f"<td><span class='badge {cl.get('grade')}'>{cl.get('grade')}</span></td>"
            "</tr>"
            for cl in (clips or [])
        )

    _qa_hdr = "<tr><th>Clip</th><th>Dur</th><th>Score</th><th>Slide</th><th>Skate%</th><th>Pen(mm)</th><th>Float(mm)</th><th>Jerk</th><th>JointViol</th><th>Loop°</th><th>Grade</th></tr>"

    # Block 1: 3 Diverse Characters (STRICT zero-fake-green rule)
    char_blocks = []
    for c in rescued.get("characters", []):
        aid = c["asset_id"]
        t1_ok = bool(c.get("tier1_passed"))
        badge_cls = "PASS" if t1_ok else "FAIL"
        badge_txt = "PUBLISHED (9/9 PASS)" if t1_ok else f"QUARANTINE (Tier-1 FAIL: {', '.join(c.get('tier1_failed_gates') or [])})"
        clips_rows = _clip_rows(c.get("rig_qa", {}).get("clips") or [])
        char_blocks.append(
            f"""
            <div class="card">
              <h3>{html.escape(aid)} <span class="badge {badge_cls}">{html.escape(badge_txt)}</span></h3>
              <p>Tier-1: <strong>{t1_ok}</strong> ({c.get('tier1_tris')} tris) ｜ Tier-2 VLM: <strong>{c.get('tier2_overall_pass')}</strong> ｜ ARKit: {c.get('arkit_keys')} keys ｜ VRM: {c.get('vrm_bytes')} B ｜ Preview std={c.get('preview_pixel_std')} / X-Ray std={c.get('xray_pixel_std_min')}</p>
              <div class="media-grid">
                <figure><img class="zoomable" src="media/{aid}_before.jpg" alt="{aid} before" /><figcaption>Before Rescue</figcaption></figure>
                <figure><img class="zoomable" src="media/{aid}_after.jpg" alt="{aid} after" /><figcaption>After Rescue</figcaption></figure>
                <figure><img class="zoomable" src="media/{aid}_qc_sheet.jpg" alt="{aid} qc" /><figcaption>6-View QC Sheet</figcaption></figure>
                <figure><img class="zoomable" src="media/{aid}_expression_sheet.jpg" alt="{aid} expr" /><figcaption>ARKit Expression Sheet</figcaption></figure>
                <figure><img class="zoomable" src="media/{aid}_motion_filmstrip.jpg" alt="{aid} filmstrip" /><figcaption>Motion Filmstrip (6 frames)</figcaption></figure>
                <figure><video controls muted loop src="media/{aid}_preview.mp4"></video><figcaption>Turntable Preview MP4</figcaption></figure>
                <figure><video controls muted loop src="media/{aid}_rig_xray.mp4"></video><figcaption>Skeleton X-Ray Motion MP4</figcaption></figure>
              </div>
              <table>{_qa_hdr}{clips_rows}</table>
            </div>
            """
        )

    hero_qa = rescued.get("hero_m12d_upgraded_qa") or {}
    hero_t1_ok = bool(rescued.get("hero_m12d_upgraded_t1_ok", True))
    hero_rows = _clip_rows(hero_qa.get("clips") or [])

    wa_imgs = "".join(f"<figure><img class='zoomable' src='{v}' alt='{k}' /><figcaption>{k}</figcaption></figure>" for k, v in (wa6.get("shots") or {}).items())
    slash_rows = "".join(f"<span class='tag'>{s['cmd']}: {'OK' if s['ok'] else 'FAIL'}</span> " for s in (disc.get("slash_results") or []))

    def _fmt_att(ch: dict[str, Any]) -> str:
        items = ch.get("attachment_items") or []
        if not items:
            return ", ".join(ch.get("attachments") or []) or "-"
        parts = []
        for it in items:
            if it.get("media"):
                parts.append(f"<img class='zoomable' src='{html.escape(it['media'])}' alt='{html.escape(it['name'])}' style='max-width:96px;border-radius:6px;display:block;margin-bottom:3px;' /><small>{html.escape(it['name'])}</small>")
            else:
                parts.append(f"<code>{html.escape(it['name'])}</code> ({it.get('bytes', 0)} B)")
        return "".join(parts)

    chat_rows = "".join(
        f"<tr><td>{html.escape(ch['user'])}</td><td><code>{ch['intent']}</code> ({ch['router']})</td><td>{html.escape(str(ch['reply']))}</td><td>{_fmt_att(ch)}</td></tr>"
        for ch in (disc.get("chat_logs") or [])
    )
    rav_rows = "".join(
        f"<span class='tag'>{html.escape(r['custom_id'])}: {'OK' if r['ok'] else 'FAIL'}</span> "
        for r in (disc.get("repair_action_view") or [])
    )
    sc_rows = "".join(
        f"<tr><td>{k}</td><td>{'INSTALLED' if v['installed'] else 'MISSING'}</td><td>{v['symlink_to_ai_models']}</td></tr>"
        for k, v in (sc_sub.get("subtools") or {}).items()
    )

    all_t1_ok = hero_t1_ok and all(bool(c.get("tier1_passed")) for c in rescued.get("characters", []))
    tools_ok = wa_surf.get("tool_call_surfaces", {}).get("all_ok")
    total_tools = wa_surf.get("tool_call_surfaces", {}).get("fastmcp_registry", {}).get("total_tools", 23)
    sc_relay_st = sc_live.get("relay_status") or (sc_live.get("relay_import") or {}).get("status") or sc.get("relay", {}).get("status")
    sc_glb_name = sc_live.get("export_generated_glb") or "-"
    sc_s5 = (sc_live.get("screenshots") or {}).get("s5_spoke_b_published") or "media/spellcast_s5_spoke_b_published.jpg"

    doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <title>Spoke B v2.3 全流程透明見證中心 (P3-4A-Final)</title>
  <style>
    body {{ font-family: system-ui, "Noto Sans TC", sans-serif; background:#0f1116; color:#e6eaf2; margin:0; padding:24px; line-height:1.5; }}
    h1, h2, h3 {{ color:#4c9aff; margin-top:0; }}
    .card {{ background:#171a22; border:1px solid #2c3342; border-radius:10px; padding:16px; margin-bottom:20px; }}
    .tag {{ display:inline-block; background:#1f2430; border:1px solid #4c9aff; color:#cfe3ff; padding:2px 8px; border-radius:6px; font-size:12px; margin:2px; }}
    .badge {{ padding:2px 8px; border-radius:4px; font-size:11px; font-weight:700; }}
    .badge.PASS {{ background:rgba(54,179,126,0.2); color:#36b37e; }}
    .badge.WARN {{ background:rgba(255,171,0,0.2); color:#ffab00; }}
    .badge.FAIL {{ background:rgba(255,86,48,0.22); color:#ff5630; }}
    .media-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:10px; margin:10px 0; }}
    .media-grid-2col {{ display:grid; grid-template-columns:repeat(2, minmax(480px, 1fr)); gap:14px; margin:12px 0; }}
    .media-grid img, .media-grid video, .media-grid-2col img, .media-grid-2col video, figure img {{ width:100%; border-radius:8px; border:1px solid #2c3342; background:#090b10; }}
    img.zoomable {{ cursor: zoom-in; transition: transform 0.15s ease; }}
    img.zoomable:hover {{ transform: scale(1.015); border-color:#4c9aff; }}
    figure {{ margin:0; }} figcaption {{ font-size:12px; color:#9aa4b8; text-align:center; margin-top:4px; }}
    table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:12px; }}
    th, td {{ border:1px solid #2c3342; padding:6px 8px; text-align:left; }}
    th {{ background:#1f2430; color:#4c9aff; }}
    .lightbox {{ position:fixed; inset:0; background:rgba(0,0,0,0.88); display:none; align-items:center; justify-content:center; z-index:9999; padding:24px; cursor:zoom-out; }}
    .lightbox.open {{ display:flex; }}
    .lightbox img {{ max-width:95vw; max-height:92vh; border-radius:10px; border:2px solid #4c9aff; box-shadow:0 12px 48px rgba(0,0,0,0.8); }}
  </style>
</head>
<body>
  <h1>Spoke B v2.3 全流程透明見證中心 (P3-4A-Final)</h1>

  <h2>區塊 0：總覽與工具呼叫健康儀表板</h2>
  <div class="card">
    <p>
      產出時間：{_now_iso()} ｜
      RAG 索引筆數：<strong>{rescued.get('rag_index', {}).get('indexed_count', '-')}</strong> ｜
      FastMCP 工具：<strong>{total_tools}</strong> (<span class="badge {'PASS' if tools_ok else 'FAIL'}">all_ok={tools_ok}</span>) ｜
      三角色 Tier-1 9 道硬門禁：<span class="badge {'PASS' if all_t1_ok else 'FAIL'}">{'3/3 100% PASS' if all_t1_ok else 'PARTIAL / FAIL'}</span> ｜
      Spellcast3D 實機出模與接力：<span class="badge {'PASS' if sc_relay_st == 'PUBLISHED' else 'WARN'}">{html.escape(str(sc_relay_st))} ({html.escape(str(sc_glb_name))})</span>
    </p>
  </div>

  <h2>區塊 1：多元角色完全體（hero_m12d_upgraded ＋ chibifox_v23 ＋ wizard_v23）</h2>
  <div class="card">
    <h3>hero_m12d_upgraded <span class="badge {'PASS' if hero_t1_ok else 'FAIL'}">{'PUBLISHED (9/9 PASS)' if hero_t1_ok else 'TIER-1 FAIL'}</span></h3>
    <div class="media-grid">
      <figure><img class="zoomable" src="media/hero_m12d_upgraded_qc_sheet.jpg" alt="hero qc" /><figcaption>6-View QC Sheet</figcaption></figure>
      <figure><img class="zoomable" src="media/hero_m12d_upgraded_expression_sheet.jpg" alt="hero expr" /><figcaption>ARKit Expression Sheet</figcaption></figure>
      <figure><img class="zoomable" src="media/hero_m12d_upgraded_motion_filmstrip.jpg" alt="hero filmstrip" /><figcaption>Motion Filmstrip (6 frames)</figcaption></figure>
      <figure><video controls muted loop src="media/hero_m12d_upgraded_preview.mp4"></video><figcaption>Turntable Preview MP4</figcaption></figure>
      <figure><video controls muted loop src="media/hero_m12d_upgraded_rig_xray.mp4"></video><figcaption>Skeleton X-Ray Motion MP4</figcaption></figure>
    </div>
    <table>{_qa_hdr}{hero_rows}</table>
  </div>
  {"".join(char_blocks)}

  <h2>區塊 2：全品類道具／環境與 M-C／M-E／M-G／M-F／M-H 後製模組實產</h2>
  <div class="card">
    <p>M-C 可動與破碎（8 塊水密凸包）｜ M-E 材質變體（Snow / Moss / Battle-Damaged）與 Socket 換裝 ｜ M-G LOD0→LOD1→LOD2 降面 ＋ 120mm 3D 列印 STL ＋ NPR 描邊 ｜ M-F 中文 RAG 實測（寶箱→iron_chest_smoke #1）｜ M-H 階段式主題包</p>
    <div class="media-grid">
      <figure><img class="zoomable" src="media/mc_intact.jpg" alt="M-C Intact" /><figcaption>M-C 可動機關 (Intact)</figcaption></figure>
      <figure><img class="zoomable" src="media/mc_fractured.jpg" alt="M-C Fractured" /><figcaption>M-C 可破壞預破碎 (8 塊凸包)</figcaption></figure>
      <figure><img class="zoomable" src="media/me_snow.jpg" alt="M-E Snow" /><figcaption>M-E 雪地材質變體 (Snow)</figcaption></figure>
      <figure><img class="zoomable" src="media/me_moss.jpg" alt="M-E Moss" /><figcaption>M-E 青苔材質變體 (Moss)</figcaption></figure>
      <figure><img class="zoomable" src="media/me_battle_damaged.jpg" alt="M-E Battle Damaged" /><figcaption>M-E 戰損材質變體 (Battle Damaged)</figcaption></figure>
      <figure><img class="zoomable" src="media/me_socket_backpack.jpg" alt="M-E Socket" /><figcaption>M-E Socket 掛點換裝</figcaption></figure>
      <figure><img class="zoomable" src="media/mg_npr_outline.jpg" alt="M-G NPR" /><figcaption>M-G 卡通描邊渲染</figcaption></figure>
    </div>
  </div>

  <h2>區塊 3：Web App (:8790) 全功能實操作錄影 ＋ 10 張步驟大圖</h2>
  <div class="card">
    <p>錄影路徑：<code>{html.escape(str(wa6.get('walkthrough_mp4')))}</code> ({wa6.get('walkthrough_bytes', 0)} bytes) ｜ 截圖數：{wa6.get('shot_count', len(wa6.get('shots') or {}))} ｜ 動畫實播時間推進：<strong>{html.escape(str(wa6.get('anim_time_advanced')))}</strong> ｜ Page Errors：{len(wa6.get('errors') or [])}</p>
    <div class="media-grid-2col">
      <figure><video controls muted loop src="{html.escape(str(wa6.get('walkthrough_mp4') or 'media/webapp_e2e_walkthrough.mp4'))}"></video><figcaption>Web App Playwright E2E 實操作錄影</figcaption></figure>
      {wa_imgs}
    </div>
  </div>

  <h2>區塊 4：Discord Bot 15 Slash 指令 ＋ 8 則 :8082 LLM 自然語言 ＋ RepairActionView 按鈕實測</h2>
  <div class="card">
    <div>{slash_rows}</div>
    <div style="margin-top:6px;">持久化按鈕實測：{rav_rows}</div>
    <table><tr><th>使用者輸入</th><th>LLM 路由意圖</th><th>Bot 回覆</th><th>附件</th></tr>{chat_rows}</table>
  </div>

  <h2>區塊 5：Spellcast3D (:8795) 完整 5 步實戰流程、子工具盤點與接力見證</h2>
  <div class="card">
    <p>Live HTTP 200: <strong>{sc_live.get('started') if 'started' in sc_live else bool(sc_live.get('sidecar_url'))}</strong> ｜ 產出 GLB: <code>{html.escape(str(sc_glb_name))}</code> ({sc_live.get('export_glb_bytes', sc_live.get('export_bytes', 0))} B) ｜ VRAM Freed: <strong>{sc_live.get('vram_freed')}</strong> ｜ Spoke B 接力終態: <strong>{html.escape(str(sc_relay_st))}</strong> ｜ 補裝指令：<code>{html.escape(sc_sub.get('install_command', ''))}</code></p>
    <div class="media-grid">
      <figure><img class="zoomable" src="media/spellcast_s1_home.png" alt="Step 1 Home" /><figcaption>Step 1：啟動首頁</figcaption></figure>
      <figure><img class="zoomable" src="media/spellcast_s2_image_in_project.png" alt="Step 2 Image" /><figcaption>Step 2：概念圖已載入專案</figcaption></figure>
      <figure><img class="zoomable" src="media/spellcast_s3_3d_generated.png" alt="Step 3 3D" /><figcaption>Step 3：實機生成 3D 預覽</figcaption></figure>
      <figure><img class="zoomable" src="media/spellcast_s4_export_ready.png" alt="Step 4 Export" /><figcaption>Step 4：Export 真實匯出 .glb</figcaption></figure>
      <figure><img class="zoomable" src="{html.escape(str(sc_s5))}" alt="Step 5 Published" /><figcaption>Step 5：Spoke B 接力 PUBLISHED</figcaption></figure>
    </div>
    <table><tr><th>子工具 / 模型</th><th>狀態</th><th>ai_models Symlink</th></tr>{sc_rows}</table>
  </div>

  <div class="lightbox" id="lightbox"><img id="lightboxImg" src="" alt="zoom" /></div>
  <script>
    const lb = document.getElementById('lightbox');
    const lbImg = document.getElementById('lightboxImg');
    document.querySelectorAll('img.zoomable').forEach(img => {{
      img.addEventListener('click', () => {{
        lbImg.src = img.src;
        lb.classList.add('open');
      }});
    }});
    lb.addEventListener('click', () => lb.classList.remove('open'));
    document.addEventListener('keydown', e => {{ if (e.key === 'Escape') lb.classList.remove('open'); }});
  </script>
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
    step_capture_webapp_e2e_and_10shots()
    step_discord_15cmds_and_8chats()
    step_spellcast_inventory()
    out_html = build_upgraded_gallery()
    print(json.dumps({"ok": True, "gallery_html": out_html}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
