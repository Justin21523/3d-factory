#!/usr/bin/env python3
"""Declarative scene constraint DSL JSON Schema & validator (DR-B2 Section 4.2).

Enforces:
  - Entities declare metric AABB `size_m: [w, h, d]` and `rot_dof: "yaw_only"`
    (forbids 3-axis Euler / quaternion overrides from local LLMs).
  - Supports constraint types:
      grounded_on, on_top_of, flush_against, min_clearance, facing, within_zone.
"""
from __future__ import annotations

from typing import Any

import jsonschema

SUPPORTED_CONSTRAINTS = (
    "grounded_on",
    "on_top_of",
    "flush_against",
    "min_clearance",
    "facing",
    "within_zone",
)

WALL_SIDES = ("wall_north", "wall_south", "wall_west", "wall_east")

SCENE_DSL_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["room_bounds_m", "entities", "constraints"],
    "additionalProperties": True,
    "properties": {
        "room_bounds_m": {
            "type": "object",
            "required": ["min", "max"],
            "properties": {
                "min": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                },
                "max": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                },
            },
        },
        "entities": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["id", "asset", "size_m", "rot_dof"],
                "additionalProperties": True,
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "asset": {"type": "string", "minLength": 1},
                    "size_m": {
                        "type": "array",
                        "items": {"type": "number", "exclusiveMinimum": 0.0},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                    "rot_dof": {"const": "yaw_only"},
                    "euler_xyz": {"not": {}},
                    "quaternion": {"not": {}},
                    "rotation_euler": {"not": {}},
                },
            },
        },
        "constraints": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "type", "subject"],
                "additionalProperties": True,
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "type": {"enum": list(SUPPORTED_CONSTRAINTS)},
                    "subject": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}


def validate_scene_spec(spec: dict[str, Any]) -> None:
    """Validate declarative scene DSL against schema & semantic rules. Raises ValueError on violation."""
    try:
        jsonschema.validate(instance=spec, schema=SCENE_DSL_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"Invalid scene DSL: {exc.message}") from exc

    rmin = spec["room_bounds_m"]["min"]
    rmax = spec["room_bounds_m"]["max"]
    for axis, name in enumerate(("x", "y", "z")):
        if rmax[axis] <= rmin[axis]:
            raise ValueError(f"room_bounds_m max[{name}] ({rmax[axis]}) must be > min[{name}] ({rmin[axis]})")

    entity_ids: set[str] = set()
    for ent in spec["entities"]:
        eid = ent["id"]
        if eid in entity_ids:
            raise ValueError(f"Duplicate entity id '{eid}'")
        if eid in ("ALL", "floor", *WALL_SIDES):
            raise ValueError(f"Reserved keyword cannot be used as entity id: '{eid}'")
        entity_ids.add(eid)

    constraint_ids: set[str] = set()
    for c in spec["constraints"]:
        cid = c["id"]
        if cid in constraint_ids:
            raise ValueError(f"Duplicate constraint id '{cid}'")
        constraint_ids.add(cid)

        subj = c["subject"]
        ctype = c["type"]
        if ctype == "within_zone":
            if subj != "ALL" and subj not in entity_ids:
                raise ValueError(f"Constraint '{cid}': unknown subject '{subj}'")
            continue

        if subj not in entity_ids:
            raise ValueError(f"Constraint '{cid}': unknown subject '{subj}'")

        if ctype == "grounded_on":
            tgt = c.get("target", "floor")
            if tgt != "floor" and tgt not in entity_ids:
                raise ValueError(f"Constraint '{cid}': unknown grounded_on target '{tgt}'")
        elif ctype == "on_top_of":
            tgt = c.get("target")
            if tgt not in entity_ids:
                raise ValueError(f"Constraint '{cid}': on_top_of target '{tgt}' must be a known entity")
        elif ctype == "flush_against":
            tgt = c.get("target")
            if tgt not in WALL_SIDES:
                raise ValueError(f"Constraint '{cid}': flush_against target '{tgt}' must be one of {WALL_SIDES}")
        elif ctype == "facing":
            tgt = c.get("target")
            if tgt not in entity_ids:
                raise ValueError(f"Constraint '{cid}': facing target '{tgt}' must be a known entity")
        elif ctype == "min_clearance":
            tgts = c.get("target")
            tgt_list = [tgts] if isinstance(tgts, str) else list(tgts or [])
            if not tgt_list:
                raise ValueError(f"Constraint '{cid}': min_clearance requires target entity or list")
            for t in tgt_list:
                if t not in entity_ids:
                    raise ValueError(f"Constraint '{cid}': unknown clearance target '{t}'")
