#!/usr/bin/env python3
"""File-based Export Bridge from Spellcast3D sidecar (AGPL-3.0) into Spoke B DAG (P2-5C).

No Spellcast3D source code is imported or copied into this repository.
All communication occurs strictly via the export directory (SPELLCAST3D_EXPORT_DIR).
"""
from __future__ import annotations

import datetime
import os
import re
import shutil
import urllib.error
import urllib.request
import uuid
from typing import Any

from .dag_orchestrator import DEFAULT_ARTIFACTS_ROOT, run_asset_dag, submit_asset_job
from .manifest import resolve_category_and_type

DEFAULT_EXPORT_DIR = "/mnt/c/ai_tools/spellcast3d/exports"
DEFAULT_SIDECAR_URL = "http://127.0.0.1:8795"
SUPPORTED_EXTS = (".glb", ".fbx", ".obj")


def get_export_dir(export_dir: str | None = None) -> str:
    return os.path.realpath(export_dir or os.environ.get("SPELLCAST3D_EXPORT_DIR", DEFAULT_EXPORT_DIR))


def probe_spellcast_sidecar(url: str | None = None, timeout: float = 0.6) -> dict[str, Any]:
    """Fast read-only health probe for the isolated Spellcast3D sidecar (127.0.0.1:8795)."""
    base = (url or os.environ.get("SPELLCAST3D_URL", DEFAULT_SIDECAR_URL)).rstrip("/")
    try:
        req = urllib.request.Request(f"{base}/api/status", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ok = 200 <= getattr(resp, "status", 200) < 400
            return {"sidecar_url": base, "sidecar_online": ok, "sidecar_status": int(getattr(resp, "status", 200))}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"sidecar_url": base, "sidecar_online": False, "sidecar_status": 0}


def _safe_slug(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip()).strip("_")
    return clean[:48] or f"spellcast_{uuid.uuid4().hex[:6]}"


def list_spellcast_exports(export_dir: str | None = None) -> dict[str, Any]:
    """Scan Spellcast3D exports directory recursively for .glb/.fbx/.obj files."""
    root = get_export_dir(export_dir)
    sidecar_exists = os.path.isdir(root)
    items: list[dict[str, Any]] = []

    if sidecar_exists:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in sorted(filenames):
                ext = os.path.splitext(name)[1].lower()
                if ext not in SUPPORTED_EXTS:
                    continue
                abs_p = os.path.join(dirpath, name)
                if not os.path.isfile(abs_p):
                    continue
                st = os.stat(abs_p)
                rel = os.path.relpath(abs_p, root).replace(os.sep, "/")
                mtime_iso = datetime.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")
                items.append(
                    {
                        "rel_path": rel,
                        "name": name,
                        "ext": ext,
                        "size_bytes": st.st_size,
                        "modified_at": mtime_iso,
                    }
                )

    items.sort(key=lambda x: x["modified_at"], reverse=True)
    probe = probe_spellcast_sidecar()
    return {
        "export_dir": root,
        "sidecar_available": sidecar_exists,
        **probe,
        "count": len(items),
        "files": items,
    }


def _resolve_export_file(rel_path: str, export_dir: str | None = None) -> str:
    if not rel_path or "\x00" in rel_path or rel_path.startswith("/"):
        raise PermissionError("Invalid export path")
    parts = rel_path.replace("\\", "/").split("/")
    if ".." in parts:
        raise PermissionError("Path traversal forbidden")
    root = get_export_dir(export_dir)
    candidate = os.path.realpath(os.path.join(root, rel_path))
    if not candidate.startswith(root + os.sep):
        raise PermissionError("Path traversal outside Spellcast3D export directory forbidden")
    if os.path.splitext(candidate)[1].lower() not in SUPPORTED_EXTS:
        raise ValueError(f"Unsupported extension; allowed: {SUPPORTED_EXTS}")
    if not os.path.isfile(candidate):
        raise FileNotFoundError(f"Spellcast3D export file not found: {rel_path}")
    return candidate


def import_from_spellcast(
    rel_path: str,
    *,
    asset_id: str = "",
    category: str = "prop",
    profile: str = "personal_unrestricted",
    enable_rigging: bool = False,
    run_retopo_bake: bool = True,
    target_tris: int = 4000,
    tex_size: int = 512,
    mock_vlm: bool = True,
    export_dir: str | None = None,
    artifacts_root: str = DEFAULT_ARTIFACTS_ROOT,
    auto_run: bool = True,
) -> dict[str, Any]:
    """Safely copy a Spellcast3D exported asset into artifacts/staging/ and relay to DAG."""
    src_file = _resolve_export_file(rel_path, export_dir=export_dir)
    stem = os.path.splitext(os.path.basename(src_file))[0]
    slug = _safe_slug(asset_id or stem)

    import_stage = os.path.join(os.path.abspath(artifacts_root), "staging", f"_spellcast_in_{slug}_{uuid.uuid4().hex[:6]}")
    os.makedirs(import_stage, exist_ok=True)
    copied_in = os.path.join(import_stage, os.path.basename(src_file))
    shutil.copy2(src_file, copied_in)

    canonical_cat, _asset_type = resolve_category_and_type(category)
    state = submit_asset_job(
        input_path=copied_in,
        asset_id=slug,
        category=canonical_cat,
        profile=profile,
        components=["spellcast3d-sidecar", "blender-4.5"],
        licenses=["AGPL-3.0-sidecar-output", "GPL-3.0-tool-output"],
        target_tris=target_tris if run_retopo_bake else 0,
        tex_size=tex_size,
        cpu_fallback=True,
        enable_rigging=bool(enable_rigging),
        mock_vlm=bool(mock_vlm),
        artifacts_root=artifacts_root,
        auto_run=False,
    )
    if auto_run:
        state = run_asset_dag(state["job_id"], artifacts_root=artifacts_root)
    return state
