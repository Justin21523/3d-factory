#!/usr/bin/env python3
"""asset_manifest.json Schema v2.0.0 builder, updater & strict commercial license validator (DR-B1 5.1)."""
from __future__ import annotations

import datetime
import json
import os
import re
from typing import Any

import jsonschema

SCHEMA_VERSION = "2.0.0"
VALID_CATEGORIES = ("hero", "prop", "modular")
VALID_PROFILES = ("commercial_clean", "research", "personal_unrestricted")

CATEGORY_PRESETS: tuple[str, ...] = (
    "prop",
    "hero",
    "modular",
    "character",
    "npc",
    "creature",
    "weapon",
    "clothing",
    "environment",
    "vehicle",
    "custom",
)

# Maps user-facing open asset types onto canonical QC/pipeline categories.
CATEGORY_ALIAS_MAP: dict[str, str] = {
    "prop": "prop",
    "hero": "hero",
    "modular": "modular",
    "character": "hero",
    "npc": "hero",
    "creature": "hero",
    "avatar": "hero",
    "weapon": "prop",
    "clothing": "prop",
    "armor": "prop",
    "vehicle": "prop",
    "item": "prop",
    "environment": "modular",
    "building": "modular",
    "terrain": "modular",
    "architecture": "modular",
    "custom": "prop",
}


def resolve_category_and_type(category: str, custom_type: str = "") -> tuple[str, str]:
    """Map an open-ended user category / custom_type to (canonical_qc_category, display_asset_type)."""
    raw_cat = (category or "prop").strip().lower()
    raw_custom = (custom_type or "").strip()
    if raw_cat in CATEGORY_ALIAS_MAP:
        canonical = CATEGORY_ALIAS_MAP[raw_cat]
    elif raw_cat in VALID_CATEGORIES:
        canonical = raw_cat
    else:
        canonical = "prop"
    asset_type = raw_custom if (raw_cat == "custom" and raw_custom) else (raw_custom or raw_cat or canonical)
    return canonical, asset_type

# Forbidden license / model substrings under profile == "commercial_clean"
FORBIDDEN_COMMERCIAL_MARKERS: tuple[str, ...] = (
    "cc-by-nc",
    "cc by-nc",
    "non-commercial",
    "noncommercial",
    "hunyuan 2.1",
    "hunyuan21",
    "hunyuan2mv",
    "hunyuan3d",
    "sonata",
    "rmbg-2.0",
    "rmbg2",
    "p3sam",
    "partpacker",
    "agpl",
    "gvhmr",
    "hymotion",
    "hy-motion",
)

ASSET_MANIFEST_SCHEMA_V2: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": [
        "schema_version",
        "asset_id",
        "category",
        "profile",
        "license_provenance",
        "geometry",
        "materials",
        "rigging_and_motion",
        "qc_audit",
        "archive_mirror",
    ],
    "additionalProperties": True,
    "properties": {
        "schema_version": {"const": SCHEMA_VERSION},
        "asset_id": {"type": "string", "minLength": 1},
        "category": {"enum": list(VALID_CATEGORIES)},
        "profile": {"enum": list(VALID_PROFILES)},
        "license_provenance": {
            "type": "object",
            "required": ["commercial_clean", "components", "licenses"],
            "properties": {
                "commercial_clean": {"type": "boolean"},
                "components": {"type": "array", "items": {"type": "string"}},
                "licenses": {"type": "array", "items": {"type": "string"}},
            },
        },
        "geometry": {"type": "object"},
        "materials": {"type": "object"},
        "rigging_and_motion": {"type": "object"},
        "qc_audit": {"type": "object"},
        "archive_mirror": {"type": "object"},
    },
}


class LicenseComplianceError(ValueError):
    """Raised when an asset manifest violates commercial_clean license rules."""


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def check_commercial_license(license_provenance: dict[str, Any]) -> list[str]:
    """Return list of offending commercial_clean license/component markers (empty if clean)."""
    violations: list[str] = []
    haystack_items: list[str] = []
    for key in ("components", "licenses"):
        vals = license_provenance.get(key) or []
        if isinstance(vals, list):
            haystack_items.extend(str(v) for v in vals)
    for key in ("generator", "texture_model", "bg_remover", "splitter", "notes"):
        val = license_provenance.get(key)
        if val:
            haystack_items.append(str(val))

    for item in haystack_items:
        low = item.lower()
        for marker in FORBIDDEN_COMMERCIAL_MARKERS:
            if marker in low:
                violations.append(f"forbidden_marker '{marker}' found in '{item}'")
                break
    return violations


def validate_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate an asset_manifest.json v2 dict; raises ValueError / LicenseComplianceError on failure."""
    try:
        jsonschema.validate(instance=manifest, schema=ASSET_MANIFEST_SCHEMA_V2)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"Invalid asset_manifest.json v2: {exc.message}") from exc

    if manifest["profile"] == "commercial_clean":
        violations = check_commercial_license(manifest["license_provenance"])
        if not manifest["license_provenance"].get("commercial_clean", False):
            violations.append("license_provenance.commercial_clean is False under profile='commercial_clean'")
        if violations:
            raise LicenseComplianceError(
                "Commercial license gate rejected manifest: " + "; ".join(violations)
            )
    return manifest


def create_manifest(
    asset_id: str,
    category: str,
    *,
    profile: str = "commercial_clean",
    asset_type: str = "",
    components: list[str] | None = None,
    licenses: list[str] | None = None,
    prompt: str = "",
    extra_provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create and validate a new asset_manifest.json v2.0.0 dict."""
    canonical_category, resolved_type = resolve_category_and_type(category, asset_type)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", asset_id.strip()).strip("_") or "asset"
    comp_list = list(components if components is not None else ["trellis32", "blender-4.5"])
    lic_list = list(licenses if licenses is not None else ["MIT", "GPL-3.0-tool-output"])

    prov: dict[str, Any] = {
        "commercial_clean": True,
        "components": comp_list,
        "licenses": lic_list,
    }
    if extra_provenance:
        prov.update(extra_provenance)

    if profile == "commercial_clean":
        prov["commercial_clean"] = len(check_commercial_license(prov)) == 0
    else:
        prov["commercial_clean"] = len(check_commercial_license(prov)) == 0

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "asset_id": safe_id,
        "category": canonical_category,
        "asset_type": resolved_type,
        "profile": profile,
        "prompt": prompt,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "license_provenance": prov,
        "geometry": {
            "master_glb": None,
            "web_glb": None,
            "tris": None,
            "dimensions_m": None,
            "grounded_min_z": None,
        },
        "materials": {
            "base_color": None,
            "normal": None,
            "orm": None,
            "tex_size": None,
            "texel_density_px_per_m": None,
        },
        "rigging_and_motion": {
            "rigged": False,
            "lbs_hardened": False,
            "max_influences": None,
            "motions": [],
        },
        "qc_audit": {
            "tier1_passed": None,
            "tier1_report": None,
            "tier2_passed": None,
            "tier2_report": None,
            "retry_count": 0,
            "status": "QUEUED",
        },
        "archive_mirror": {
            "target": f"/mnt/backup6tb/3d_factory_archive/published/{category}/{safe_id}/",
            "synced": False,
            "last_synced_at": None,
        },
    }
    return validate_manifest(manifest)


def update_manifest_section(
    manifest: dict[str, Any],
    section: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Update a top-level section of manifest, bump updated_at, and re-validate."""
    if section not in manifest or not isinstance(manifest[section], dict):
        raise ValueError(f"Unknown or non-dict manifest section: '{section}'")
    manifest[section].update(updates)
    manifest["updated_at"] = _now_iso()
    return validate_manifest(manifest)


def save_manifest(manifest: dict[str, Any], path: str) -> str:
    validate_manifest(manifest)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    return os.path.abspath(path)


def load_manifest(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return validate_manifest(data)
