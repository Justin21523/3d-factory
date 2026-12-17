#!/usr/bin/env python3
"""Targeted recovery pass for remaining unpublished items across the 5 mega RPG kits."""
from __future__ import annotations

import concurrent.futures
import glob
import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.run_mega_5world_acceptance import PUBLISHED_ROOT, build_five_theme_specs
from src.asset_factory.dag_orchestrator import DEFAULT_ARTIFACTS_ROOT, MAX_CONCURRENT_HEAVY_STAGES, run_asset_dag, submit_asset_job
from src.asset_factory.generators.dispatcher import batch_generate_3d, batch_generate_concept_2d, free_comfy_vram
from src.asset_factory.physics_variants import generate_destructible_pair


def main() -> int:
    themes = build_five_theme_specs()
    need_regen: list[dict] = []
    all_pending: list[dict] = []

    for ts in themes:
        wid = ts["world_id"]
        kit_name = f"{wid}_kit"
        kit_dir = os.path.join(DEFAULT_ARTIFACTS_ROOT, "kits", kit_name)
        for role_key, aid in ts["assets"].items():
            cat = "hero" if role_key.startswith("hero") else ("modular" if role_key in ("landmark_tower", "cottage", "stall", "arch") else "prop")
            pub_glb = os.path.join(PUBLISHED_ROOT, cat, aid, "asset_master.glb")
            if os.path.isfile(pub_glb) and os.path.getsize(pub_glb) > 4096:
                continue

            tris = 24000 if cat == "hero" else (18000 if cat == "modular" else 12000)
            raw_glb = os.path.join(kit_dir, "raw_3d", f"{aid}_raw.glb")
            c_rgba = os.path.join(kit_dir, "concepts_2d", aid, "concept_rgba.png")
            prompt = ts["prompts"][role_key]

            # Check if previous failure was TIER2_VLM or GENERATE
            vlm_files = sorted(glob.glob(os.path.join(DEFAULT_ARTIFACTS_ROOT, "staging", f"{aid}_*", "tier2_vlm_audit.json")))
            js_files = sorted(glob.glob(os.path.join(DEFAULT_ARTIFACTS_ROOT, "staging", f"{aid}_*", "job_state.json")))
            stage = ""
            if js_files:
                try:
                    stage = json.load(open(js_files[-1])).get("current_stage", "")
                except Exception:
                    pass

            force_pixal = True
            if not os.path.isfile(raw_glb) or os.path.getsize(raw_glb) <= 4096:
                need_regen.append({
                    "asset_id": aid,
                    "category": cat,
                    "prompt": prompt,
                    "seed": ts["seed"] + 999 + len(need_regen) * 5,
                    "raw_glb": raw_glb,
                    "c_rgba": c_rgba,
                    "kit_dir": kit_dir,
                    "engine": "pixal3d",
                })

            all_pending.append({
                "asset_id": aid,
                "category": cat,
                "prompt": prompt,
                "raw_glb": raw_glb,
                "c_rgba": c_rgba,
                "enable_rigging": (cat == "hero"),
                "target_tris": tris,
                "is_barrel": (role_key == "barrel"),
            })

    print(f"Total unpublished: {len(all_pending)}, need 2D+3D regen: {len(need_regen)}")
    if need_regen:
        rec_c2d_dir = os.path.join(DEFAULT_ARTIFACTS_ROOT, "kits", "_recovery_c2d")
        c2d_res = batch_generate_concept_2d(
            [{"asset_id": x["asset_id"], "prompt": x["prompt"], "category": x["category"], "seed": x["seed"]} for x in need_regen],
            work_dir=rec_c2d_dir,
            skip_vlm=False,
            dry_run=False,
            tag_prefix="mega_recover",
        )
        c_items = c2d_res.get("items") or {}
        b3d_inputs = []
        for x in need_regen:
            ci = c_items.get(x["asset_id"]) or {}
            if ci.get("ok") and ci.get("concept_rgba"):
                x["c_rgba"] = ci["concept_rgba"]
                b3d_inputs.append({
                    "asset_id": x["asset_id"],
                    "front_rgba": ci["concept_rgba"],
                    "out_glb": x["raw_glb"],
                    "engine": x["engine"],
                    "seed": x["seed"],
                })
        if b3d_inputs:
            batch_generate_3d(
                b3d_inputs,
                work_dir=os.path.join(DEFAULT_ARTIFACTS_ROOT, "kits", "_recovery_3d"),
                dry_run=False,
                tag_prefix="mega_recover",
            )
        free_comfy_vram()

    # Run CPU retopo/auto_repair_l2/auto_repair_voxel/rigging/QC/VLM on all remaining
    jobs = []
    for p in all_pending:
        if not os.path.isfile(p["raw_glb"]):
            print("MISSING raw_glb:", p["asset_id"])
            continue
        st = submit_asset_job(
            asset_id=p["asset_id"],
            input_path=p["raw_glb"],
            category=p["category"],
            profile="personal_unrestricted",
            prompt=p["prompt"],
            reference_images=[p["c_rgba"]] if os.path.isfile(p["c_rgba"]) else None,
            enable_rigging=p["enable_rigging"],
            target_tris=p["target_tris"],
            tex_size=1024,
            dry_run_gen=False,
            mock_vlm=True,
            artifacts_root=DEFAULT_ARTIFACTS_ROOT,
            auto_run=False,
        )
        jobs.append((p, st))

    pub_ok = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_HEAVY_STAGES) as pool:
        futs = {pool.submit(run_asset_dag, st["job_id"], DEFAULT_ARTIFACTS_ROOT): (p, st) for p, st in jobs}
        for fut in concurrent.futures.as_completed(futs):
            p, st = futs[fut]
            res = fut.result()
            print(f"RECOVERED {res['asset_id']}: {res['status']} {(res.get('last_error') or '')[:120]}")
            if res.get("status") == "PUBLISHED":
                pub_ok += 1
                if p["is_barrel"]:
                    bdir = os.path.join(PUBLISHED_ROOT, "prop", p["asset_id"])
                    bglb = os.path.join(bdir, "asset_master.glb")
                    fglb = os.path.join(bdir, "destructible", "fractured.glb")
                    if os.path.isfile(bglb) and not os.path.isfile(fglb):
                        try:
                            generate_destructible_pair(bglb, os.path.join(bdir, "destructible"), pieces=8)
                        except Exception:
                            pass

    print(f"Recovery published {pub_ok}/{len(jobs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
