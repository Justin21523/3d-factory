#!/usr/bin/env python3
"""Unity 6 真實匯入驗證：glTFast 匯入世界 GLB → 依世界座標擺放 → NavMesh 烘焙 → 英雄動畫片段統計。

取代舊版「只放一個 .cs 檔、編譯不報錯就算過」的抽測（舊版沒有 glTFast，沒有匯入任何 GLB）。
Unity 專案：/home/justin/Unity/Projects/SpokeBWorldImport（Packages/manifest.json 已含
com.unity.cloud.gltfast 6.22.0、com.unity.ai.navigation 2.0.17、com.unity.cinemachine 3.1.8、
com.unity.inputsystem 1.20.2、com.unity.nuget.newtonsoft-json 3.2.2）。Library 不進 git。

用法：python3 scripts/unity_world_import_check.py <world_dir> [--out report.json]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
UNITY_BIN = os.environ.get("UNITY_BIN", "/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity")
UNITY_PROJECT = os.environ.get("SPOKEB_UNITY_PROJECT", "/home/justin/Unity/Projects/SpokeBWorldImport")
EDITOR_SCRIPTS = ("CrossEngineGlbImporter.cs", "SpokeBWorldBuilder.cs")
TREE_SAMPLES = 6


def build_job(world_dir: str, report_path: str) -> dict[str, Any]:
    with open(os.path.join(world_dir, "assembled_scene.json"), encoding="utf-8") as f:
        scene = json.load(f)
    wid = scene["world_id"]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str, glb: str | None, role: str, x: float, z: float, yaw: float, h: float | None, static: bool) -> None:
        if not glb or not os.path.isfile(glb):
            return
        key = f"{name}"
        if key in seen:
            return
        seen.add(key)
        items.append({"name": name, "glb": glb, "role": role, "x": float(x), "z": float(z), "yaw": float(yaw),
                      "target_height_m": h, "static_obstacle": static})

    for b in scene.get("buildings", []):
        add(b["lot_id"], b.get("master_glb"), "building", b["center_xy"][0], -b["center_xy"][1], b.get("yaw_rad", 0.0), b.get("target_height_m"), True)
    for grp in ("plaza_props", "street_lamps", "barrels", "fences", "boulders", "chests", "ruins_arches"):
        for it in scene.get(grp) or []:
            iid = next((v for k, v in it.items() if k.endswith("_id") and k != "asset_id"), None) or it.get("asset_id")
            add(f"{grp}_{it.get('asset_id')}", it.get("master_glb"), grp, it.get("x", 0.0), -it.get("y", 0.0), it.get("yaw_rad", 0.0), it.get("target_height_m"), grp != "barrels")
            _ = iid
    trees = scene.get("rpg_trees") or []
    for k, sp in enumerate(("pine", "oak")):
        asset = scene.get("tree_asset") if sp == "pine" else scene.get("oak_tree_asset")
        t0 = next((t for t in trees if t.get("species") == sp), None)
        if asset and t0:
            add(f"tree_{sp}", asset.get("master_glb"), "tree", t0["x"], -t0["y"], t0.get("yaw_rad", 0.0), t0.get("target_height_m"), True)
    for k, (aid, av) in enumerate((scene.get("player_avatars") or {}).items()):
        add(f"hero_{aid}", av.get("master_glb"), "hero", -6.0 + 3.0 * k, 4.0, 0.0, av.get("target_height_m") or 1.6, False)
    for n in scene.get("npcs") or []:
        wp = (n.get("waypoints") or [{"x": 0.0, "y": 0.0}])[0]
        add(f"npc_{n.get('asset_id')}", n.get("master_glb"), "npc", wp.get("x", 0.0), -wp.get("y", 0.0), 0.0, n.get("target_height_m"), False)
    return {"world_id": wid, "report": report_path, "items": items}


def run_import_check(world_dir: str, report_path: str | None = None, timeout_s: int = 1800) -> dict[str, Any]:
    world_dir = os.path.abspath(world_dir)
    wid = os.path.basename(world_dir.rstrip("/"))
    out_dir = os.path.join(world_dir, "unity_export")
    os.makedirs(out_dir, exist_ok=True)
    report_path = report_path or os.path.join(out_dir, "unity_import_report.json")
    if not os.path.isfile(UNITY_BIN):
        return {"world_id": wid, "ok": False, "error": f"Unity binary not found: {UNITY_BIN}"}
    if not os.path.isdir(os.path.join(UNITY_PROJECT, "Packages")):
        return {"world_id": wid, "ok": False, "error": f"Unity project missing: {UNITY_PROJECT}"}
    ed = os.path.join(UNITY_PROJECT, "Assets", "Editor")
    os.makedirs(ed, exist_ok=True)
    for fn in EDITOR_SCRIPTS:
        shutil.copy2(os.path.join(REPO_ROOT, "src", "bridges", "unity", fn), os.path.join(ed, fn))
    # 上一個世界的資產不留在專案裡（避免每次都重新匯入全部世界）
    shutil.rmtree(os.path.join(UNITY_PROJECT, "Assets", "Worlds"), ignore_errors=True)
    job = build_job(world_dir, report_path)
    job_path = os.path.join(out_dir, "unity_import_job.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, indent=2, ensure_ascii=False)
    if os.path.isfile(report_path):
        os.remove(report_path)
    log_path = os.path.join(out_dir, "unity_import.log")
    t0 = time.monotonic()
    proc = subprocess.run(
        [UNITY_BIN, "-batchmode", "-nographics", "-projectPath", UNITY_PROJECT, "-logFile", log_path,
         "-executeMethod", "SpokeBWorldBuilder.BuildFromCommandLine", "-spokebJob", job_path, "-spokebReport", report_path],
        capture_output=True, text=True, timeout=timeout_s,
    )
    elapsed = round(time.monotonic() - t0, 1)
    cs_errors = 0
    if os.path.isfile(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as lf:
            cs_errors = sum(1 for ln in lf if "error CS" in ln)
    rep: dict[str, Any] = {}
    if os.path.isfile(report_path):
        with open(report_path, encoding="utf-8") as f:
            rep = json.load(f)
    heroes = [it for it in rep.get("items", []) if it.get("role") == "hero"]
    summary = {
        "world_id": wid,
        "rc": proc.returncode,
        "cs_errors": cs_errors,
        "elapsed_s": elapsed,
        "imported": rep.get("imported"),
        "failed": rep.get("failed"),
        "navmesh_triangles": rep.get("navmesh_triangles"),
        "animation_clips_total": rep.get("animation_clips_total"),
        "hero_clips": {it["name"]: it.get("animation_clips") for it in heroes},
        "gltfast": rep.get("gltfast_package"),
        "report": report_path,
        "log": log_path,
    }
    summary["ok"] = bool(proc.returncode == 0 and cs_errors == 0 and rep.get("ok"))
    if rep.get("exception"):
        summary["exception"] = str(rep["exception"])[:800]
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("world_dir")
    ap.add_argument("--out")
    args = ap.parse_args()
    res = run_import_check(args.world_dir, args.out)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
