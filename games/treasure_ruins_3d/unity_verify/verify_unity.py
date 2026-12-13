#!/usr/bin/env python3
"""Headless Unity 6000.4.9f1 cross-engine import & compile verification (P2-6A).

Creates a temporary Unity project in /tmp/unity_p2_6a_verify, copies:
  - src/bridges/unity/{CrossEngineGlbImporter.cs,AgentBridgeRuntime.cs}
  - 3 REAL published `.glb` assets from artifacts/published/
  - games/treasure_ruins_3d/level_layout.json
Runs Unity `-batchmode -nographics -quit`, asserts zero `error CSxxxx` compiler errors,
verifies paired `.meta` files with unique GUIDs, and cleans up the temp project.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

UNITY_BIN = os.environ.get("UNITY_BIN", "/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity")
GAME_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
REPO_ROOT = os.path.realpath(os.path.join(GAME_DIR, "..", ".."))
TMP_PROJ = "/tmp/unity_p2_6a_verify"

ASSETS_MAP = {
    "hero.glb": "artifacts/published/hero/hero_m12d_upgraded/asset_master.glb",
    "stone_wall_arch.glb": "artifacts/published/modular/stone_wall_arch/asset_master.glb",
    "iron_chest_smoke.glb": "artifacts/published/prop/iron_chest_smoke/asset_master.glb",
}


def verify_unity_import() -> dict[str, object]:
    if not os.path.isfile(UNITY_BIN):
        raise FileNotFoundError(f"Unity Editor not found: {UNITY_BIN}")

    shutil.rmtree(TMP_PROJ, ignore_errors=True)
    scripts_dir = os.path.join(TMP_PROJ, "Assets", "Scripts")
    models_dir = os.path.join(TMP_PROJ, "Assets", "Models")
    data_dir = os.path.join(TMP_PROJ, "Assets", "Data")
    os.makedirs(scripts_dir, exist_ok=True)
    os.makedirs(models_dir, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)

    try:
        for cs in ("CrossEngineGlbImporter.cs", "AgentBridgeRuntime.cs"):
            shutil.copy2(os.path.join(REPO_ROOT, "src", "bridges", "unity", cs), os.path.join(scripts_dir, cs))
        for dst_name, rel_src in ASSETS_MAP.items():
            shutil.copy2(os.path.join(REPO_ROOT, rel_src), os.path.join(models_dir, dst_name))
        shutil.copy2(os.path.join(GAME_DIR, "level_layout.json"), os.path.join(data_dir, "level_layout.json"))

        log_path = os.path.join(TMP_PROJ, "unity_verify.log")
        proc = subprocess.run(
            [UNITY_BIN, "-batchmode", "-nographics", "-quit", "-projectPath", TMP_PROJ, "-logFile", log_path],
            capture_output=True,
            text=True,
            timeout=240,
        )
        log_text = ""
        if os.path.isfile(log_path):
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                log_text = f.read()

        cs_errors = re.findall(r".*error CS\d+.*", log_text)
        # Verify paired .meta files and unique GUIDs for every copied asset & script
        tracked = [
            os.path.join(scripts_dir, "CrossEngineGlbImporter.cs"),
            os.path.join(scripts_dir, "AgentBridgeRuntime.cs"),
            os.path.join(data_dir, "level_layout.json"),
            *[os.path.join(models_dir, k) for k in ASSETS_MAP],
        ]
        meta_missing = []
        guids: list[str] = []
        for p in tracked:
            mp = p + ".meta"
            if not os.path.isfile(mp):
                meta_missing.append(os.path.basename(p))
                continue
            with open(mp, "r", encoding="utf-8", errors="replace") as f:
                m = re.search(r"^guid:\s*([0-9a-fA-F]+)", f.read(), re.MULTILINE)
                if m:
                    guids.append(m.group(1))
        unique_guids = len(guids) == len(set(guids)) and len(guids) == len(tracked)

        return {
            "ok": proc.returncode == 0 and len(cs_errors) == 0 and len(meta_missing) == 0 and unique_guids,
            "returncode": proc.returncode,
            "cs_errors": cs_errors,
            "meta_missing": meta_missing,
            "guid_count": len(guids),
            "unique_guids": unique_guids,
        }
    finally:
        shutil.rmtree(TMP_PROJ, ignore_errors=True)


def main() -> int:
    res = verify_unity_import()
    print(json.dumps(res, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
