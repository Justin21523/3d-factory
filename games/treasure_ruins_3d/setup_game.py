#!/usr/bin/env python3
"""Treasure Ruins 3D — asset sync & engine project wiring.

Links the REAL published `.glb` assets (never copied into Git) from
`artifacts/published/**` into `games/treasure_ruins_3d/assets/` via read-only symlinks and wires the shared
`level_layout.json` + `AgentBridge.gd` into the Godot project.

Idempotent. Falls back to file copy only if the filesystem refuses symlinks (copies are Git-ignored too).
"""
from __future__ import annotations

import os
import shutil
import sys

GAME_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_ROOT = os.path.realpath(os.path.join(GAME_DIR, "..", ".."))
ASSETS_DIR = os.path.join(GAME_DIR, "assets")

PUBLISHED_ASSETS: dict[str, str] = {
    "hero.glb": "artifacts/published/hero/hero_m12d_upgraded/asset_master.glb",
    "stone_wall_arch.glb": "artifacts/published/modular/stone_wall_arch/asset_master.glb",
    "iron_chest_smoke.glb": "artifacts/published/prop/iron_chest_smoke/asset_master.glb",
}

GODOT_DIR = os.path.join(GAME_DIR, "godot")
BRIDGE_GD_SRC = os.path.join(REPO_ROOT, "src", "bridges", "godot", "AgentBridge.gd")
LAYOUT_PATH = os.path.join(GAME_DIR, "level_layout.json")


def _link(src: str, dst: str) -> str:
    """Create/refresh `dst` as a relative symlink to `src`; copy as last resort. Returns mode used."""
    if os.path.lexists(dst):
        if os.path.islink(dst) and os.path.realpath(dst) == os.path.realpath(src):
            return "symlink"
        os.remove(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    rel = os.path.relpath(src, os.path.dirname(dst))
    try:
        os.symlink(rel, dst)
        return "symlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def setup_game() -> dict[str, object]:
    report: dict[str, object] = {"assets": {}, "godot": {}}
    os.makedirs(ASSETS_DIR, exist_ok=True)
    for name, rel_src in PUBLISHED_ASSETS.items():
        src = os.path.join(REPO_ROOT, rel_src)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Published asset missing (run the asset factory first): {src}")
        mode = _link(src, os.path.join(ASSETS_DIR, name))
        report["assets"][name] = {"source": rel_src, "mode": mode, "bytes": os.path.getsize(src)}  # type: ignore[index]

    # Godot project: res://assets -> shared assets, res://AgentBridge.gd, res://level_layout.json
    godot_report: dict[str, str] = {}
    godot_report["assets"] = _link(ASSETS_DIR, os.path.join(GODOT_DIR, "assets"))
    godot_report["AgentBridge.gd"] = _link(BRIDGE_GD_SRC, os.path.join(GODOT_DIR, "AgentBridge.gd"))
    if os.path.isfile(LAYOUT_PATH):
        godot_report["level_layout.json"] = _link(LAYOUT_PATH, os.path.join(GODOT_DIR, "level_layout.json"))
    report["godot"] = godot_report
    return report


def main() -> int:
    import json

    print(json.dumps(setup_game(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
