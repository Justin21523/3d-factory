#!/usr/bin/env python3
"""Spoke B 計時驗收（Stage 3A 單主題快篩 / Stage 3B 五主題大考）。

每個主題從零計時：20 件資產（批次 2D → 批次 3D → CPU QC → Tier-2 VLM，最多 2 輪批次重做）
→ 可破碎木桶 → 世界編譯（W1–W9、300 幀 1080p 錄影、4 幀 VLM 審計）。

計時誠實性：
  * asset_id / world_id 一律加上 --suffix（例如 _v25），published/ 與 worlds/ 內不會有舊檔可沿用；
  * 若偵測到同名已發佈資產，直接中止（不自動清除舊成果）。

用法：
  python3 scripts/run_spoke_b_timed_acceptance.py --stage 3a --suffix _t3a_r1
  python3 scripts/run_spoke_b_timed_acceptance.py --stage 3b --suffix _v25
"""
from __future__ import annotations

import argparse
import copy
import glob
import json
import os
import sys
import time
import traceback
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

from src.asset_factory.dag_orchestrator import DEFAULT_ARTIFACTS_ROOT  # noqa: E402
from src.asset_factory.generators.dispatcher import free_comfy_vram  # noqa: E402
from src.asset_factory.kit_generator import run_theme_kit_batch  # noqa: E402
from src.asset_factory.physics_variants import generate_destructible_pair  # noqa: E402
from run_mega_5world_acceptance import _spot_check_unity_worlds, build_five_theme_specs  # noqa: E402
from src.asset_factory.asset_rag import index_published_assets, search_3d_assets  # noqa: E402

PUBLISHED_ROOT = os.path.join(REPO_ROOT, "artifacts", "published")
STAGING_ROOT = os.path.join(REPO_ROOT, "artifacts", "staging")
WORLDS_ROOT = os.path.join(REPO_ROOT, "artifacts", "worlds")
OUT_DIR = os.path.join(REPO_ROOT, "artifacts", "timed_acceptance")

MODULAR_ROLES = ("landmark_tower", "cottage", "stall", "arch")


def gold_rush_test_theme() -> dict[str, Any]:
    """Stage 3A 獨立測試主題（與 P3-6 / P3-7 的 10 個主題不重疊）。"""
    return {
        "world_id": "goldrush_mesa_mining_town_01",
        "theme_name": "Copperbluff Gold Rush Town",
        "layout_archetype": "mesa_switchback_mining_town",
        "prompt": "Stylized frontier gold rush mining town on red sandstone mesas with wooden saloon, water tower, mine carts and warm desert afternoon light",
        "seed": 601,
        "terrain_profile": {"base_noise": 0.22},
        "water_plane": {"enabled": True, "y": -0.6, "size_m": 200, "color_hex": "#3f7f8c", "roughness": 0.2, "opacity": 0.8},
        "theme_visuals": {
            "sky_top_hex": "#4a86c5", "sky_mid_hex": "#9cc4e4", "sky_horizon_hex": "#f6dcb4",
            "fog_hex": "#ecd2ae", "fog_density": 0.0022,
            "sun_hex": "#ffe2b0", "sun_energy": 2.0, "hemi_sky_hex": "#cfe2f3", "hemi_ground_hex": "#7a4b32", "hemi_energy": 1.35, "fill_hex": "#ffd8a8", "fill_energy": 0.6,
            "ground_base_hex": "#b0714a", "ground_speckle_a": "#c4865b", "ground_speckle_b": "#8f5a3a",
            "accent_dot_a": "#e9b949", "accent_dot_b": "#d97706",
            "road_base_hex": "#c79d72", "road_curb_hex": "#8a6446", "trail_hex": "#b98a5e", "road_style": "dirt",
        },
        # 仙人掌不是 10 m 大樹；第 1 輪 VLM 實審判定「仙人掌比兩層樓還高」= absurd_scale
        "asset_heights_m": {"tree_primary": 4.2, "tree_secondary": 8.0, "boulder": 1.7},
        "theme_dialogues": {
            "guardian_name": "Sheriff Clementine",
            "guardian_dialogue": "Howdy! Copperbluff's assay office sits up on the north mesa.",
            "vendor_name": "Prospector Gus",
            "vendor_dialogue": "Press [1], [2], [3] to swap your pickaxe, lantern, or gold pan!",
            "ranger_name": "Trail Scout Dakota",
            "ranger_dialogue": "The old mine vault lies past the east canyon arches.",
            "keeper_name": "Assayer Holloway",
            "keeper_dialogue": "Bust open the powder kegs by the west corral for the Vault Key!",
            "relic_name": "Mother Lode Strongbox",
        },
        "assets": {
            "hero_player": "gold_young_prospector",
            "hero_npc": "gold_frontier_sheriff",
            "landmark_tower": "gold_mine_headframe_tower",
            "cottage": "gold_wooden_saloon",
            "stall": "gold_general_store_stall",
            "fountain": "gold_wooden_water_tower",
            "lamp": "gold_oil_lamp_post",
            "arch": "gold_timber_mine_arch",
            "tree_primary": "gold_saguaro_cactus",
            "tree_secondary": "gold_desert_cottonwood",
            "fence": "gold_split_rail_fence",
            "boulder": "gold_red_sandstone_boulder",
            "barrel": "gold_powder_keg",
            "table": "gold_poker_table",
            "shelf": "gold_assay_shelf",
            "chest": "gold_iron_strongbox",
            "signpost": "gold_trail_signpost",
            "tool_1": "gold_miner_pickaxe",
            "tool_2": "gold_brass_miner_lantern",
            "tool_3": "gold_panning_dish",
        },
        "prompts": {
            "hero_player": "cheerful young gold prospector adventurer with wide-brim hat, suspenders and canvas satchel, stylized Pixar-like RPG 3D character, A-pose",
            "hero_npc": "friendly frontier town sheriff with tan duster coat, star badge and cowboy hat, stylized Pixar-like RPG 3D character, A-pose",
            "landmark_tower": "tall wooden gold mine headframe tower with large pulley wheel and timber trusses, stylized RPG 3D building",
            "cottage": "two-story wooden frontier saloon with false front facade, swinging doors and balcony, stylized RPG 3D building",
            "stall": "open wooden general store stall with canvas awning and supply crates, stylized RPG 3D building",
            "fountain": "wooden water tower on four timber legs with iron hoops and ladder, stylized RPG 3D prop",
            "lamp": "frontier wooden street post with hanging brass oil lamp, stylized RPG 3D prop",
            "arch": "heavy timber mine entrance archway with braced beams and lantern hook, stylized RPG 3D modular architecture",
            "tree_primary": "stylized chunky tall saguaro cactus with two upturned arms and solid green ribbed body, isolated single object",
            "tree_secondary": "stylized chunky cozy desert cottonwood tree with thick trunk and solid rounded yellow-green foliage crown, isolated single object",
            "fence": "rustic wooden split rail fence section with three rails, stylized RPG 3D prop",
            "boulder": "rounded red sandstone desert boulder with layered strata, stylized RPG 3D prop",
            "barrel": "wooden gunpowder keg barrel with iron bands and stenciled lid, stylized RPG 3D prop",
            "table": "round wooden saloon poker table with green felt top, stylized RPG 3D prop",
            "shelf": "tall wooden assay office shelf with ore jars and brass scales, stylized RPG 3D prop",
            "chest": "heavy black iron strongbox with brass rivets and padlock, stylized RPG 3D prop",
            "signpost": "weathered wooden trail signpost with three arrow boards, stylized RPG 3D prop",
            "tool_1": "stylized miner pickaxe with hickory handle and steel head, RPG 3D prop",
            "tool_2": "handheld brass miner oil lantern with glass globe, RPG 3D prop",
            "tool_3": "shallow tin gold panning dish with gold nuggets, RPG 3D prop",
        },
    }


def theme_set(stage: str) -> list[dict[str, Any]]:
    return [gold_rush_test_theme()] if stage == "3a" else build_five_theme_specs()


def apply_suffix(theme: dict[str, Any], suffix: str) -> dict[str, Any]:
    t = copy.deepcopy(theme)
    if not suffix:
        return t
    t["world_id"] = f"{t['world_id']}{suffix}"
    t["assets"] = {role: f"{aid}{suffix}" for role, aid in t["assets"].items()}
    return t


def _unity_import_checks(world_ids: list[str]) -> list[dict[str, Any]]:
    """Unity 6 真實匯入（glTFast 6.22＋NavMesh）：舊版只編譯一個 .cs 檔、沒有匯入任何 GLB。
    v26 起另要求每個英雄至少帶 1 段動畫片段（Unity 端讀得到）。"""
    sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
    from unity_world_import_check import run_import_check

    out = []
    for wid in world_ids:
        r = run_import_check(os.path.join(WORLDS_ROOT, wid))
        clips = r.get("hero_clips") or {}
        r["heroes_animated"] = bool(clips) and all(len(v or []) >= 1 for v in clips.values())
        r["ok"] = bool(r.get("ok")) and r["heroes_animated"]
        out.append(r)
    return out


def kit_items(theme: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for role_key, aid in theme["assets"].items():
        cat = "hero" if role_key.startswith("hero") else ("modular" if role_key in MODULAR_ROLES else "prop")
        items.append({
            "asset_id": aid,
            "role": role_key,
            "category": cat,
            "profile": "personal_unrestricted",
            "prompt": theme["prompts"][role_key],
            "enable_rigging": cat == "hero",
            "motion_prompts": ["idle breathing", "walk forward"] if cat == "hero" else None,
            "target_tris": 24000 if cat == "hero" else (18000 if cat == "modular" else 12000),
            "tex_size": 1024,
            "mesh_engine": "trellis32",
            "seed": theme["seed"] + len(items) * 3 + 3313,
        })
    return items


def assert_fresh(theme: dict[str, Any]) -> None:
    stale = [aid for aid in theme["assets"].values() if glob.glob(os.path.join(PUBLISHED_ROOT, "*", aid, "asset_master.glb"))]
    if stale:
        raise SystemExit(f"計時不誠實：以下資產已存在於 published/，請換 --suffix：{stale[:5]}")
    if os.path.isdir(os.path.join(WORLDS_ROOT, theme["world_id"])):
        raise SystemExit(f"世界 {theme['world_id']} 已存在，請換 --suffix")


def count_vlm_invalid(asset_ids: set[str], since: float) -> dict[str, int]:
    counts = {"audits": 0, "vlm_output_invalid": 0}
    for p in glob.glob(os.path.join(STAGING_ROOT, "*", "tier2_vlm_audit.json")):
        if os.path.getmtime(p) < since:
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                doc = json.load(f)
        except Exception:
            continue
        if doc.get("asset_id") not in asset_ids:
            continue
        counts["audits"] += 1
        if doc.get("audit_status") == "VLM_OUTPUT_INVALID":
            counts["vlm_output_invalid"] += 1
    return counts


def run_theme(theme: dict[str, Any], *, record_video: bool, frames: int) -> dict[str, Any]:
    wid = theme["world_id"]
    res: dict[str, Any] = {"world_id": wid, "theme_name": theme["theme_name"], "layout_archetype": theme["layout_archetype"]}
    t0 = time.time()
    unhandled: list[str] = []

    # ---- 資產（批次租約 + 批次重做）
    kit_manifest = {"kit_name": f"{wid}_kit", "theme": theme["theme_name"], "profile": "personal_unrestricted",
                    "items": kit_items(theme)}
    t_kit = time.time()
    try:
        kit = run_theme_kit_batch(kit_manifest, dry_run=False, mock_vlm=False, artifacts_root=DEFAULT_ARTIFACTS_ROOT)
    except Exception as exc:  # noqa: BLE001
        unhandled.append(f"kit: {type(exc).__name__}: {exc}")
        kit = {"published_count": 0, "item_count": 20, "first_pass_published": 0, "oom_count": None, "stage_log": [], "jobs": []}
        traceback.print_exc()
    res["kit"] = {
        "elapsed_s": round(time.time() - t_kit, 1),
        "item_count": kit.get("item_count"),
        "published_count": kit.get("published_count"),
        "first_pass_published": kit.get("first_pass_published"),
        "retry_rounds": kit.get("retry_rounds"),
        "oom_count": kit.get("oom_count"),
        "stage_log": [{k: v for k, v in s.items() if k != "statuses"} for s in kit.get("stage_log", [])],
        "failed": [j for j in kit.get("jobs", []) if j.get("status") != "PUBLISHED"],
    }
    res["vlm"] = count_vlm_invalid(set(theme["assets"].values()), t_kit)
    # 英雄必須真的帶 idle＋walk 動畫（v25 英雄全是 A-pose 滑行）
    from src.asset_factory.dag_orchestrator import glb_animation_names

    heroes = {}
    for role_key, aid in theme["assets"].items():
        if role_key.startswith("hero"):
            heroes[aid] = glb_animation_names(os.path.join(PUBLISHED_ROOT, "hero", aid, "asset_master.glb"))
    res["hero_animations"] = heroes

    # ---- 可破碎木桶
    t_frac = time.time()
    barrel_dir = os.path.join(PUBLISHED_ROOT, "prop", theme["assets"]["barrel"])
    barrel_glb = os.path.join(barrel_dir, "asset_master.glb")
    if os.path.isfile(barrel_glb):
        try:
            generate_destructible_pair(barrel_glb, os.path.join(barrel_dir, "destructible"), pieces=8)
        except Exception as exc:  # noqa: BLE001
            unhandled.append(f"destructible: {type(exc).__name__}: {exc}")
    res["destructible_elapsed_s"] = round(time.time() - t_frac, 1)

    res.update(compile_world_for(theme, record_video=record_video, frames=frames, unhandled=unhandled))
    res["unhandled_exceptions"] = unhandled
    res["total_elapsed_s"] = round(time.time() - t0, 1)
    return res


def compile_world_for(theme: dict[str, Any], *, record_video: bool, frames: int, unhandled: list[str]) -> dict[str, Any]:
    # ---- 世界（延後載入：本輪資產生成期間對世界模組的修正可在同一輪生效；計時不中斷）
    wid = theme["world_id"]
    res: dict[str, Any] = {}
    t_world = time.time()
    import importlib

    import src.world_factory.navmesh_and_engines as _nav
    import src.world_factory.world_qc_runner as _qc
    import src.world_factory.world_theme_compiler as _wtc

    for _m in (_nav, _qc, _wtc):
        importlib.reload(_m)
    WorldThemeSpec, compile_themed_world = _wtc.WorldThemeSpec, _wtc.compile_themed_world
    spec = WorldThemeSpec(
        world_id=wid, theme_name=theme["theme_name"], prompt=theme["prompt"], assets=theme["assets"],
        theme_visuals=theme["theme_visuals"], layout_archetype=theme["layout_archetype"],
        terrain_profile=theme.get("terrain_profile", {}), water_plane=theme.get("water_plane", {}),
        theme_dialogues=theme.get("theme_dialogues", {}), seed=theme["seed"],
        asset_heights_m=theme.get("asset_heights_m", {}),
    )
    try:
        world = compile_themed_world(spec, published_root=PUBLISHED_ROOT, worlds_root=WORLDS_ROOT,
                                     record_video=record_video, use_vlm=True, frames_count=frames)
        res["world"] = {
            "passed": world["passed"],
            "gates": [{"id": g["id"], "passed": g["passed"], "detail": g["detail"]} for g in world["gates"]],
            "walkthrough_mp4": world.get("walkthrough_mp4"),
            "certificate_path": world.get("certificate_path"),
            "substitutions": world.get("substitutions"),
        }
    except Exception as exc:  # noqa: BLE001
        unhandled.append(f"world: {type(exc).__name__}: {exc}")
        res["world"] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        traceback.print_exc()
    res["world_elapsed_s"] = round(time.time() - t_world, 1)
    return res


def evaluate(r: dict[str, Any], limit_s: float) -> dict[str, Any]:
    kit = r["kit"]
    n = int(kit.get("item_count") or 20)
    checks = {
        "wall_time_ok": r["total_elapsed_s"] <= limit_s,
        "first_pass_ok": (kit.get("first_pass_published") or 0) >= 0.85 * n,
        "all_published": (kit.get("published_count") or 0) == n,
        "oom_zero": kit.get("oom_count") == 0,
        "vlm_invalid_zero": r["vlm"]["vlm_output_invalid"] == 0,
        "unhandled_zero": not r["unhandled_exceptions"],
        "world_all_gates": bool(r.get("world", {}).get("passed")),
        "heroes_walk_animated": bool(r.get("hero_animations")) and all(any("walk" in n.lower() for n in v) for v in r["hero_animations"].values()),
    }
    return {"passed": all(checks.values()), "checks": checks}


def rag_check(themes: list[dict[str, Any]]) -> dict[str, Any]:
    """重建 LanceDB 索引，並以每主題中英雙語各一個查詢檢查命中。"""
    idx = index_published_assets(PUBLISHED_ROOT)
    zh = {"barrel": "木桶", "chest": "寶箱", "landmark_tower": "高塔", "lamp": "路燈"}
    checks = []
    for t in themes:
        for role in ("barrel", "chest"):
            aid = t["assets"][role]
            prompt = t["prompts"][role]
            for lang, q in (("en", prompt), ("zh", f"{t['theme_name']} {zh[role]}")):
                try:
                    res = search_3d_assets(q, top_k=10, min_score=0.0)
                    hits = [h.get("asset_id") for h in (res.get("hits") if isinstance(res, dict) else res) or []]
                except Exception as exc:  # noqa: BLE001
                    hits = [f"ERROR {exc}"]
                checks.append({"theme": t["world_id"], "role": role, "lang": lang, "query": q, "expected": aid, "hit": aid in hits, "top": hits[:5]})
    return {"indexed": idx.get("indexed_count"), "checks": checks,
            "hit_rate": round(sum(c["hit"] for c in checks) / max(1, len(checks)), 3)}


def world_recompile_main(args: argparse.Namespace) -> int:
    """修正世界編譯器後的補驗：不計入 3B 從零計時；資產沿用 v25 從零生成的結果。"""
    themes = [apply_suffix(t, args.suffix) for t in theme_set(args.stage)]
    if args.only:
        keep = tuple(x.strip() for x in args.only.split(",") if x.strip())
        themes = [t for t in themes if t["world_id"].startswith(keep)]
    os.makedirs(OUT_DIR, exist_ok=True)
    report_path = os.path.join(OUT_DIR, f"stage_{args.stage}{args.suffix}_world_recompile.json")
    report: dict[str, Any] = {"stage": args.stage, "suffix": args.suffix, "mode": "world_recompile",
                              "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "themes": []}
    t_all = time.time()
    for t in themes:
        print(f"=== {t['world_id']} recompile start {time.strftime('%H:%M:%S')}", flush=True)
        unhandled: list[str] = []
        r: dict[str, Any] = {"world_id": t["world_id"], "theme_name": t["theme_name"]}
        if args.remediate_assets:
            missing = [it for it in kit_items(t)
                       if not os.path.isfile(os.path.join(PUBLISHED_ROOT, it.get("category", "prop"), it["asset_id"], "asset_master.glb"))]
            missing = [{**it, "seed": int(it["seed"]) + 7919} for it in missing]  # 換種子：同種子會重現同一張失敗概念圖
            r["remediation_items"] = [it["asset_id"] for it in missing]
            if missing:
                t_rem = time.time()
                try:
                    kit = run_theme_kit_batch({"kit_name": f"{t['world_id']}_remediate", "theme": t["theme_name"],
                                               "profile": "personal_unrestricted", "items": missing},
                                              dry_run=False, mock_vlm=False, artifacts_root=DEFAULT_ARTIFACTS_ROOT)
                    r["remediation"] = {"elapsed_s": round(time.time() - t_rem, 1), "published_count": kit.get("published_count"),
                                        "item_count": kit.get("item_count"), "oom_count": kit.get("oom_count"),
                                        "failed": [j.get("asset_id") for j in kit.get("jobs", []) if j.get("status") != "PUBLISHED"]}
                except Exception as exc:  # noqa: BLE001
                    unhandled.append(f"remediation: {type(exc).__name__}: {exc}")
                    traceback.print_exc()
        r.update(compile_world_for(t, record_video=True, frames=args.frames, unhandled=unhandled))
        r["unhandled_exceptions"] = unhandled
        report["themes"].append(r)
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        print(f"=== {t['world_id']} recompile done world_passed={r.get('world', {}).get('passed')} {json.dumps(r.get('world', {}).get('gates', []))[:600]}", flush=True)
    free_comfy_vram()
    passed_worlds = [r["world_id"] for r in report["themes"] if r.get("world", {}).get("passed")]
    report["unity_spot_check"] = _unity_import_checks(passed_worlds[:2])
    report["rag"] = rag_check(themes)
    try:
        from src.world_factory.world_qc_runner import verify_cross_world_divergence
        report["cross_world_divergence"] = verify_cross_world_divergence([os.path.join(WORLDS_ROOT, w) for w in passed_worlds])
    except Exception as exc:  # noqa: BLE001
        report["cross_world_divergence"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    report["elapsed_s"] = round(time.time() - t_all, 1)
    report["all_worlds_passed"] = len(passed_worlds) == len(themes)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print("REPORT", report_path, "all_worlds_passed", report["all_worlds_passed"], "elapsed_s", report["elapsed_s"])
    return 0 if report["all_worlds_passed"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("3a", "3b"), required=True)
    ap.add_argument("--suffix", required=True)
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--only", default="", help="逗號分隔的 world_id 前綴，只跑部分主題")
    ap.add_argument("--world-recompile", action="store_true",
                    help="不重新生成資產：先補做未發佈的資產（--remediate-assets），再以現有已發佈資產重編世界；結果另存，不覆寫計時報告")
    ap.add_argument("--remediate-assets", action="store_true")
    args = ap.parse_args()
    if args.world_recompile:
        return world_recompile_main(args)

    themes = [apply_suffix(t, args.suffix) for t in theme_set(args.stage)]
    if args.only:
        keep = tuple(x.strip() for x in args.only.split(",") if x.strip())
        themes = [t for t in themes if t["world_id"].startswith(keep)]
    for t in themes:
        assert_fresh(t)

    os.makedirs(OUT_DIR, exist_ok=True)
    report_path = os.path.join(OUT_DIR, f"stage_{args.stage}{args.suffix}.json")
    per_theme_limit = 45 * 60
    t_all = time.time()
    report: dict[str, Any] = {"stage": args.stage, "suffix": args.suffix, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                              "per_theme_limit_s": per_theme_limit, "themes": []}
    for t in themes:
        print(f"=== {t['world_id']} start {time.strftime('%H:%M:%S')}", flush=True)
        r = run_theme(t, record_video=True, frames=args.frames)
        r["evaluation"] = evaluate(r, per_theme_limit)
        report["themes"].append(r)
        report["total_elapsed_s"] = round(time.time() - t_all, 1)
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        print(f"=== {t['world_id']} done {r['total_elapsed_s']}s eval={json.dumps(r['evaluation'])}", flush=True)
    free_comfy_vram()
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    report["total_elapsed_s"] = round(time.time() - t_all, 1)
    report["all_passed"] = all(r["evaluation"]["passed"] for r in report["themes"])
    if args.stage == "3b":
        report["total_limit_s"] = 4 * 3600
        report["total_time_ok"] = report["total_elapsed_s"] <= 4 * 3600
        # 以下驗證在計時之外（不計入 4 小時）
        passed_worlds = [r["world_id"] for r in report["themes"] if r.get("world", {}).get("passed")]
        report["unity_spot_check"] = _unity_import_checks(passed_worlds[:2])
        report["rag"] = rag_check(themes)
        try:
            from src.world_factory.world_qc_runner import verify_cross_world_divergence
            report["cross_world_divergence"] = verify_cross_world_divergence([os.path.join(WORLDS_ROOT, w) for w in passed_worlds])
        except Exception as exc:  # noqa: BLE001
            report["cross_world_divergence"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print("REPORT", report_path, "all_passed", report["all_passed"], "total_s", report["total_elapsed_s"])
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
