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
from typing import Any

from .dag_orchestrator import (
    DEFAULT_ARTIFACTS_ROOT,
    MAX_CONCURRENT_HEAVY_STAGES,
    run_asset_dag,
    submit_asset_job,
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

    stage_log: list[dict[str, Any]] = []
    # Stage 1: Submit / Stage all jobs together
    jobs: list[dict[str, Any]] = []
    for item in items:
        state = submit_asset_job(
            asset_id=_slug(item["asset_id"]),
            input_path=item.get("input_path"),
            category=str(item.get("category") or "prop"),
            profile=str(item.get("profile") or profile),
            prompt=str(item.get("prompt") or ""),
            reference_images=item.get("reference_images"),
            part_split=bool(item.get("part_split", False)),
            enable_rigging=bool(item.get("enable_rigging", False)),
            target_tris=int(item.get("target_tris") or 0),
            tex_size=int(item.get("tex_size") or 512),
            dry_run_gen=dry_run,
            mock_vlm=mock_vlm,
            artifacts_root=artifacts_root,
            auto_run=False,
        )
        jobs.append(state)
    stage_log.append({"stage": "1_BATCH_SUBMIT", "count": len(jobs)})

    # Stage 2-4: Execute jobs bounded strictly by MAX_CONCURRENT_HEAVY_STAGES = 2
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_HEAVY_STAGES) as pool:
        futs = [pool.submit(run_asset_dag, j["job_id"], artifacts_root) for j in jobs]
        for fut in futs:
            results.append(fut.result())

    published = [r["asset_id"] for r in results if r.get("status") == "PUBLISHED"]
    stage_log.append({"stage": "2_4_BATCH_PIPELINE", "max_workers": MAX_CONCURRENT_HEAVY_STAGES, "statuses": {r["asset_id"]: r["status"] for r in results}})

    report = {
        "ok": True,
        "kit_name": kit_name,
        "dry_run": dry_run,
        "manifest_path": manifest_path,
        "item_count": len(results),
        "published_count": len(published),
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
