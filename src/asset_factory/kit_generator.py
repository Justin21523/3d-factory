#!/usr/bin/env python3
"""Stage-Wise Batch Theme Kit Pipeline (Module M-H, P3-1).

Instead of loading/unloading models per item, runs all items in a kit stage-by-stage:
  Stage 1: Batch Generate (or stage provided input meshes)
  Stage 2: Batch CPU Retopo & Bake (concurrency capped at MAX_CONCURRENT_HEAVY_STAGES = 2)
  Stage 3: Batch Rigging & Motion (hero items with enable_rigging=True)
  Stage 4: Batch Tier-1 / Tier-2 QC -> published/ + auto-index into 3D Asset RAG

Supports offline default blueprint expansion or optional `:8082` LLM theme expansion.
"""
from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import re
import sys
import urllib.request
import time
from typing import Any

from .dag_orchestrator import (
    DEFAULT_ARTIFACTS_ROOT,
    MAX_CONCURRENT_HEAVY_STAGES,
    _should_allow_open_surface,
    run_asset_dag,
    submit_asset_job,
)
from .generators.dispatcher import (
    batch_generate_3d,
    batch_generate_concept_2d,
    free_comfy_vram,
)

DEFAULT_LLM_URL = os.environ.get("LOCAL_VLM_URL", "http://127.0.0.1:8082/v1/chat/completions")


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip().lower()).strip("_")[:48] or "kit_item"


def expand_theme_to_kit_manifest(
    theme: str,
    *,
    kit_name: str = "",
    items: list[dict[str, Any]] | None = None,
    use_llm: bool = False,
    profile: str = "personal_unrestricted",
) -> dict[str, Any]:
    """Expand a one-line theme description into a structured `kit_manifest.json`."""
    kname = _slug(kit_name or theme[:32] or "theme_kit")
    if items:
        resolved_items = list(items)
    elif use_llm:
        prompt = (
            f"Expand the 3D game theme '{theme}' into a JSON array of 3 assets. "
            "Each item must have keys: asset_id, category (prop|modular|hero), prompt."
        )
        payload = {"model": "llm-local/iq3s", "messages": [{"role": "user", "content": prompt}], "max_tokens": 300}
        req = urllib.request.Request(
            DEFAULT_LLM_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = json.loads(r.read().decode("utf-8"))
            txt = body["choices"][0]["message"]["content"] or ""
            m = re.search(r"\[.*\]", txt, re.DOTALL)
            resolved_items = json.loads(m.group(0)) if m else []
        except Exception:
            resolved_items = []
        if not resolved_items:
            resolved_items = _default_blueprint(kname, theme)
    else:
        resolved_items = _default_blueprint(kname, theme)

    return {
        "schema": "3d-factory-kit-manifest/v1",
        "kit_name": kname,
        "theme": theme,
        "profile": profile,
        "max_concurrent_heavy_stages": MAX_CONCURRENT_HEAVY_STAGES,
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "items": resolved_items,
    }


def _default_blueprint(kname: str, theme: str) -> list[dict[str, Any]]:
    return [
        {"asset_id": f"{kname}_prop_crate", "category": "prop", "prompt": f"{theme} stylized wooden crate, game prop", "target_tris": 4000},
        {"asset_id": f"{kname}_modular_arch", "category": "modular", "prompt": f"{theme} modular stone archway segment", "target_tris": 3500},
        {"asset_id": f"{kname}_hero_guard", "category": "hero", "prompt": f"{theme} stylized guard character, A-pose", "enable_rigging": True, "target_tris": 18000},
    ]



MAX_BATCH_RETRY_ROUNDS = 2
RETRY_SEED_STEP = 1009
# 這些失敗與網格無關（VLM 逾時、基礎設施），沿用原輸入重跑 DAG 即可
INFRA_ERRORS = ("VLM_TIMEOUT", "VLM_OUTPUT_INVALID", "TimeoutError", "TimeoutExpired", "ConnectionError")


def _prepare_retry(
    pending_items: list[dict[str, Any]],
    final: dict[str, dict[str, Any]],
    originals: dict[str, tuple[Any, Any]],
    kit_dir: str,
    round_no: int,
) -> list[dict[str, Any]]:
    """FAILED 件換 seed 重做；舊的 concept / raw 檔改名留作鑑識，不刪除。"""
    redo: list[dict[str, Any]] = []
    for item in pending_items:
        aid = _slug(item["asset_id"])
        res = final.get(aid) or {}
        if res.get("status") == "PUBLISHED":
            continue
        if any(tok in str(res.get("last_error") or "") for tok in INFRA_ERRORS) and item.get("input_path"):
            redo.append(item)
            continue
        user_input, user_refs = originals.get(aid, (None, None))
        item["seed"] = int(item.get("seed", 42)) + RETRY_SEED_STEP
        item["input_path"] = user_input
        item["reference_images"] = user_refs
        stale = [os.path.join(kit_dir, "raw_3d", f"{aid}_raw.glb")]
        stale += [os.path.join(kit_dir, "concepts_2d", aid, n) for n in ("concept_rgba.png", "concept_2d.png")]
        for path in stale:
            if os.path.isfile(path):
                os.replace(path, f"{path}.round{round_no - 1}")
        redo.append(item)
    return redo


def run_theme_kit_batch(
    kit_manifest: dict[str, Any],
    *,
    dry_run: bool = True,
    mock_vlm: bool = True,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
) -> dict[str, Any]:
    """Execute a theme kit stage-by-stage while enforcing MAX_CONCURRENT_HEAVY_STAGES <= 2."""
    kit_name = _slug(kit_manifest.get("kit_name") or "theme_kit")
    profile = str(kit_manifest.get("profile") or "personal_unrestricted")
    items = kit_manifest.get("items") or []
    kit_dir = os.path.join(os.path.abspath(artifacts_root), "kits", kit_name)
    os.makedirs(kit_dir, exist_ok=True)
    manifest_path = os.path.join(kit_dir, "kit_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(kit_manifest, f, indent=2, ensure_ascii=False)

    t_batch0 = time.monotonic()
    stage_log: list[dict[str, Any]] = []
    pub_root = os.path.join(os.path.abspath(artifacts_root), "published")

    # 重試時只能清掉「本批產生」的輸入，使用者指定的輸入要保留
    originals = {_slug(it["asset_id"]): (it.get("input_path"), it.get("reference_images")) for it in items}

    # Checkpoint Resume: skip items already PUBLISHED on disk, and reuse existing raw_3d / concepts_2d
    already_published: dict[str, dict[str, Any]] = {}
    pending_items: list[dict[str, Any]] = []
    for item in items:
        aid = _slug(item["asset_id"])
        cat = str(item.get("category") or "prop")
        pub_glb = os.path.join(pub_root, cat, aid, "asset_master.glb")
        if not dry_run and os.path.isfile(pub_glb) and os.path.getsize(pub_glb) > 4096:
            already_published[aid] = {"asset_id": aid, "job_id": f"cached_{aid}", "category": cat, "status": "PUBLISHED", "cached": True}
        else:
            raw_cached = os.path.join(kit_dir, "raw_3d", f"{aid}_raw.glb")
            c2d_cached = os.path.join(kit_dir, "concepts_2d", aid, "concept_rgba.png")
            if not dry_run and not item.get("input_path") and os.path.isfile(raw_cached) and os.path.getsize(raw_cached) > 8192:
                item["input_path"] = raw_cached
            elif not dry_run and not item.get("reference_images") and os.path.isfile(c2d_cached) and os.path.getsize(c2d_cached) > 2048:
                item["reference_images"] = [c2d_cached]
            pending_items.append(item)

    def _run_pass(batch: list[dict[str, Any]], pass_no: int) -> list[dict[str, Any]]:
        nonlocal batch_oom_total
        label = "" if pass_no == 0 else f"_RETRY{pass_no}"
        # Stage 1: Persistent Batch-Lease for All 2D Concepts -> POST /free
        t_s1 = time.monotonic()
        concept_map = {}
        if not dry_run and batch:
            need_c2d = [it for it in batch if not it.get("input_path") and not it.get("reference_images")]
            if need_c2d:
                c2d_batch = batch_generate_concept_2d(
                    need_c2d,
                    work_dir=os.path.join(kit_dir, "concepts_2d"),
                    skip_vlm=mock_vlm,
                    dry_run=False,
                    tag_prefix=kit_name,
                )
                concept_map = c2d_batch.get("items") or {}
                concept_all.update(concept_map)
                for it in need_c2d:
                    aid = _slug(it["asset_id"])
                    c_res = concept_map.get(it["asset_id"]) or concept_map.get(aid) or {}
                    if c_res.get("ok") and c_res.get("concept_rgba"):
                        it["reference_images"] = [c_res["concept_rgba"]]
            free_comfy_vram()
        stage_log.append({"stage": "1_ALL_2D_CONCEPTS_PERSISTENT_LEASE" + label, "count": len(concept_map), "elapsed_s": round(time.monotonic() - t_s1, 2)})

        # Stage 2: Persistent Batch-Lease for All 3D Meshes -> POST /free
        t_s2 = time.monotonic()
        raw_3d_map: dict[str, dict[str, Any]] = {}
        batch_oom_count = 0
        precheck_512: list[str] = []
        oom_assets: list[str] = []
        if not dry_run and batch:
            need_3d = [
                {
                    "asset_id": _slug(it["asset_id"]),
                    "front_rgba": it["reference_images"][0],
                    "out_glb": os.path.join(kit_dir, "raw_3d", f"{_slug(it['asset_id'])}_raw.glb"),
                    "engine": it.get("mesh_engine") or "trellis32",
                    "seed": int(it.get("seed", 42)),
                    "low_vram_first": _should_allow_open_surface(str(it["asset_id"]), str(it.get("prompt") or "")),
                    "prompt": str(it.get("prompt") or ""),
                }
                for it in batch
                if not it.get("input_path") and it.get("reference_images")
            ]
            if need_3d:
                b3d = batch_generate_3d(
                    need_3d,
                    work_dir=os.path.join(kit_dir, "raw_3d"),
                    dry_run=False,
                    tag_prefix=kit_name,
                )
                raw_3d_map = b3d.get("items") or {}
                batch_oom_count = int(b3d.get("oom_count") or 0)
                precheck_512 = sorted(a for a, m in raw_3d_map.items() if (m.get("upsample_precheck") or {}).get("skip_upsample"))
                oom_assets = sorted(a for a, m in raw_3d_map.items() if m.get("oom"))
                for it in batch:
                    aid = _slug(it["asset_id"])
                    r3 = raw_3d_map.get(aid) or {}
                    if r3.get("ok") and r3.get("out_glb"):
                        it["input_path"] = r3["out_glb"]
            free_comfy_vram()

        jobs: list[dict[str, Any]] = []
        gen_failed: list[dict[str, Any]] = []
        for item in batch:
            aid = _slug(item["asset_id"])
            if not dry_run and not item.get("input_path"):
                # 不在 DAG 內單件補生成（每件各開租約＋60 秒冷卻）；交給下一輪批次重做
                gen_failed.append({
                    "job_id": f"genfail_{aid}", "asset_id": aid, "category": str(item.get("category") or "prop"),
                    "status": "FAILED", "last_error": "BATCH_GENERATION_FAILED: "
                    + str((raw_3d_map.get(aid) or {}).get("error") or "no concept image")[:400],
                })
                continue
            state = submit_asset_job(
                asset_id=aid,
                input_path=item.get("input_path"),
                category=str(item.get("category") or "prop"),
                profile=str(item.get("profile") or profile),
                prompt=str(item.get("prompt") or ""),
                reference_images=item.get("reference_images"),
                part_split=bool(item.get("part_split", False)),
                enable_rigging=bool(item.get("enable_rigging", False)),
                motion_prompts=item.get("motion_prompts"),
                target_tris=int(item.get("target_tris") or 0),
                tex_size=int(item.get("tex_size") or 1024),
                dry_run_gen=dry_run,
                mock_vlm=mock_vlm,
                artifacts_root=artifacts_root,
                auto_run=False,
            )
            jobs.append(state)
        stage_log.append({"stage": "2_ALL_3D_PERSISTENT_LEASE" + label, "count": len(jobs), "gen_failed": len(gen_failed), "oom_count": batch_oom_count, "oom_assets": oom_assets, "precheck_512": precheck_512, "elapsed_s": round(time.monotonic() - t_s2, 2)})

        # Stage 3-4: Parallel CPU Retopo/Repair & Tier-1 QC -> Parallel iGPU & VLM QC bounded by MAX_CONCURRENT_HEAVY_STAGES = 2
        SINGLE_ASSET_TIMEOUT_S = 900
        t_s34 = time.monotonic()
        results: list[dict[str, Any]] = list(gen_failed)
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_HEAVY_STAGES) as pool:
            fut_to_job = {pool.submit(run_asset_dag, j["job_id"], artifacts_root): j for j in jobs}
            for fut, job_meta in fut_to_job.items():
                try:
                    results.append(fut.result(timeout=SINGLE_ASSET_TIMEOUT_S))
                except Exception as exc:
                    results.append({
                        "job_id": job_meta["job_id"],
                        "asset_id": job_meta["asset_id"],
                        "category": job_meta["category"],
                        "status": "FAILED",
                        "last_error": f"{type(exc).__name__}: {exc}",
                    })
        if not dry_run:
            free_comfy_vram()
        stage_log.append({
            "stage": "3_4_PARALLEL_RETOPO_QC_AND_VLM" + label,
            "max_workers": MAX_CONCURRENT_HEAVY_STAGES,
            "elapsed_s": round(time.monotonic() - t_s34, 2),
            "statuses": {r["asset_id"]: r["status"] for r in results},
        })
        batch_oom_total += batch_oom_count
        return results

    batch_oom_total = 0
    concept_all: dict[str, dict[str, Any]] = {}
    max_rounds = 0 if dry_run else MAX_BATCH_RETRY_ROUNDS
    final: dict[str, dict[str, Any]] = dict(already_published)
    for r in _run_pass(pending_items, 0):
        final[r["asset_id"]] = r
    first_pass_published = sum(1 for r in final.values() if r.get("status") == "PUBLISHED")

    retry_rounds = 0
    for round_no in range(1, max_rounds + 1):
        redo = _prepare_retry(pending_items, final, originals, kit_dir, round_no)
        if not redo:
            break
        retry_rounds = round_no
        for r in _run_pass(redo, round_no):
            final[r["asset_id"]] = r
    results = list(final.values())

    published = [r["asset_id"] for r in results if r.get("status") == "PUBLISHED"]
    total_elapsed = round(time.monotonic() - t_batch0, 2)
    avg_asset_s = round(total_elapsed / max(1, len(results)), 2)
    telemetry_path = os.path.join(kit_dir, "pipeline_telemetry.json")
    telemetry_doc = {
        "kit_name": kit_name,
        "dry_run": dry_run,
        "total_elapsed_s": total_elapsed,
        "avg_asset_elapsed_s": avg_asset_s,
        "oom_count": batch_oom_total,
        "first_pass_published": first_pass_published,
        "retry_rounds": retry_rounds,
        "max_concurrent_heavy_stages": MAX_CONCURRENT_HEAVY_STAGES,
        "stage_log": stage_log,
        "concept_2d": concept_all,
        "jobs": [
            {
                "asset_id": r["asset_id"],
                "job_id": r["job_id"],
                "status": r["status"],
                "pipeline_telemetry_path": r.get("pipeline_telemetry_path"),
            }
            for r in results
        ],
    }
    with open(telemetry_path, "w", encoding="utf-8") as f:
        json.dump(telemetry_doc, f, indent=2, ensure_ascii=False)

    report = {
        "ok": True,
        "kit_name": kit_name,
        "dry_run": dry_run,
        "manifest_path": manifest_path,
        "pipeline_telemetry_path": telemetry_path,
        "item_count": len(results),
        "published_count": len(published),
        "first_pass_published": first_pass_published,
        "retry_rounds": retry_rounds,
        "oom_count": batch_oom_total,
        "published_assets": published,
        "max_concurrent_heavy_stages": MAX_CONCURRENT_HEAVY_STAGES,
        "stage_log": stage_log,
        "jobs": [{"job_id": r["job_id"], "asset_id": r["asset_id"], "category": r["category"], "status": r["status"]} for r in results],
    }
    with open(os.path.join(kit_dir, "kit_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    return report


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Stage-wise Batch Theme Kit Generator (Module M-H)")
    ap.add_argument("--theme", required=True)
    ap.add_argument("--kit-name", default="")
    ap.add_argument("--use-llm", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--mock-vlm", action="store_true", default=True)
    args = ap.parse_args()
    km = expand_theme_to_kit_manifest(args.theme, kit_name=args.kit_name, use_llm=args.use_llm)
    print(json.dumps(run_theme_kit_batch(km, dry_run=args.dry_run, mock_vlm=args.mock_vlm), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
