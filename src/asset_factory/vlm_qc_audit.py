#!/usr/bin/env python3
"""Tier-2 conjunctive VLM QC audit for 3D assets (DR-B1 blueprint section 4.2).

Pipeline:
  1. Load the Tier-1 deterministic QC report produced by qc_cli.py / blender_qc_gate.py.
  2. Produce (or reuse) the 6-view diagnostic contact sheet rendered on the AMD iGPU
     by qc_sheet_cli.py / blender_qc_sheet.py.
  3. Send sheet + Tier-1 metric metadata to the local R9700 VLM endpoint
     (http://127.0.0.1:8082/v1/chat/completions, default model llm-local/iq3s).
  4. Hard-validate the 5 conjunctive booleans. ANY false forces overall_pass = false,
     regardless of what the VLM claimed, and emits the minimal fallback retry_action.
  5. Bounded retries: after --max-attempts (default 3) failures the asset is marked
     QUARANTINE and its evidence is copied to artifacts/quarantine/<asset_id>/.

Fail-closed policy: an unreachable endpoint, an endpoint without image input, or an
unparseable VLM answer never yields a pass.

Usage:
  python3 src/asset_factory/vlm_qc_audit.py --tier1-report qc_report.json \
      --asset-id crate_001 --prompt "wooden crate" --category prop \
      [--sheet qc_sheet.jpg | --render-sheet] [--out audit.json] [--state-file state.json]
  python3 src/asset_factory/vlm_qc_audit.py ... --mock-vlm --mock-verdict '{"...":true}'

Exit codes:
  0 audit passed        2 audit failed (retryable)
  3 QUARANTINE          1 runtime / infrastructure error
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import mimetypes
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from typing import Any

DEFAULT_ENDPOINT = os.environ.get("VLM_QC_ENDPOINT", "http://127.0.0.1:8082/v1")
DEFAULT_MODEL = os.environ.get("VLM_QC_MODEL", "llm-local/iq3s")

CONJUNCTIVE_FIELDS: tuple[str, ...] = (
    "semantic_alignment",
    "structural_integrity",
    "anatomy_or_symmetry",
    "pbr_texture_cleanliness",
    "scale_and_grounding_visual",
)
RETRY_ACTIONS: tuple[str, ...] = ("NONE", "REGENERATE_2D", "REGENERATE_3D", "REBAKE_OR_DELIGHT", "RERIG_ONLY")

# Cost of each fallback stage: the emitted retry_action is the cheapest stage that can
# still repair every failing criterion (max cost over the failing checks).
ACTION_COST: dict[str, int] = {
    "NONE": 0,
    "RERIG_ONLY": 1,
    "REBAKE_OR_DELIGHT": 2,
    "REGENERATE_2D": 3,
    "REGENERATE_3D": 4,
}
REQUIRED_ACTION: dict[str, str] = {
    "semantic_alignment": "REGENERATE_2D",
    "structural_integrity": "REGENERATE_3D",
    "anatomy_or_symmetry": "RERIG_ONLY",
    "pbr_texture_cleanliness": "REBAKE_OR_DELIGHT",
    "scale_and_grounding_visual": "REGENERATE_3D",
}

SYSTEM_PROMPT = (
    "You are a strict 3D Game Asset Quality Auditor. Evaluate the attached 6-view contact sheet "
    "(Front/Back/Left/Right orthographic, 3/4 perspective, Wireframe+Rig diagnostic) together with "
    "the verified Tier-1 metric metadata. Judge only what is visible in the images plus the numeric "
    "metadata; never assume the asset is correct because it was generated from a good prompt. "
    "NOTE: White scale-bar cubes, axis arrows, and dark ground planes/grids at the base are "
    "rendering reference gizmos added by the QC sheet renderer — NEVER treat them as mesh defects "
    "or floating fragments."
)

RESPONSE_SCHEMA_JSON = """{
  "semantic_alignment": true | false,
  "structural_integrity": true | false,
  "anatomy_or_symmetry": true | false,
  "pbr_texture_cleanliness": true | false,
  "scale_and_grounding_visual": true | false,
  "overall_pass": true | false,
  "confidence": 0.0,
  "defects": ["VIEW_NAME: concise technical description"],
  "retry_action": "NONE | REGENERATE_2D | REGENERATE_3D | REBAKE_OR_DELIGHT | RERIG_ONLY",
  "prompt_patch": "Minimal surgical adjustment to fix the defect if overall_pass is false"
}"""

USER_PROMPT_TEMPLATE = """Target Spec:
- Prompt: "{prompt}"
- Category: "{category}" (Expected Height: {height_m} m, Rigged: {rigged})
- Tier-1 Verified Stats: {tier1_summary_json}

Evaluate ALL 5 conjunctive criteria strictly (a single false means overall_pass MUST be false):
1. semantic_alignment: Does the 3D asset match the prompt subject, silhouette, and major components across ALL views (including back view)?
2. structural_integrity: Free of melted geometry, unwanted holes, floating disconnected parts, or severe thin-part fragmentation?
3. anatomy_or_symmetry: For characters, clean A/T-pose with separated limbs, valid hand/foot proportions, and no shoulder/hip tearing in the diagnostic pose? For hard-surface/modular kits, clean straight edges and symmetric proportions?
4. pbr_texture_cleanliness: Free of harsh baked-in directional shadows, muddy smeared stretches, inverted bump artifacts, or broken UV seams?
5. scale_and_grounding_visual: Does the asset sit naturally on the ground plane line without leaning or floating?

Output contract (hard requirement): respond with EXACTLY ONE JSON object and nothing else.
The top-level keys must be exactly these 10 keys, booleans must be true/false (never strings,
never nested "criteria" arrays, no markdown fences, no commentary):
""" + RESPONSE_SCHEMA_JSON + """
Keep the reasoning short; the JSON object is the only thing that is parsed.
"""

REPAIR_PROMPT_TEMPLATE = """Your previous answer could not be parsed as the required verdict JSON.
Validation problems: {errors}

Previous answer (truncated):
---
{previous}
---

Re-emit ONLY the corrected JSON object with exactly these 10 top-level keys, no other text:
""" + RESPONSE_SCHEMA_JSON

TIER1_SUMMARY_KEYS = (
    "total_tris",
    "total_verts_welded",
    "total_faces",
    "non_manifold_edges",
    "non_manifold_verts",
    "loose_verts",
    "zero_area_faces",
    "degenerate_edges",
    "disconnected_shells",
    "micro_fragments",
    "signed_volume_m3",
    "dimensions_m",
    "min_z",
    "aabb_min",
    "aabb_max",
    "uv_coverage_ratio_weighted",
    "uv_out_of_bounds_loops",
    "uv_overlap_ratio_max",
    "skin_max_influences_seen",
    "skin_verts_over_max_influences",
    "skin_verts_non_normalized_weights",
    "all_textures_pot",
)


VLM_MIN_MAX_TOKENS = 2048
_BOOL_FIELDS = ("semantic_alignment", "structural_integrity", "anatomy_or_symmetry",
                "pbr_texture_cleanliness", "scale_and_grounding_visual", "overall_pass")
_RETRY_ACTIONS = ["NONE", "REGENERATE_2D", "REGENERATE_3D", "REBAKE_OR_DELIGHT", "RERIG_ONLY"]
VERDICT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        **{f: {"type": "boolean"} for f in _BOOL_FIELDS},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "defects": {"type": "array", "items": {"type": "string", "maxLength": 200}, "maxItems": 8},
        "retry_action": {"type": "string", "enum": _RETRY_ACTIONS},
        "prompt_patch": {"type": "string", "maxLength": 400},
    },
    "required": [*_BOOL_FIELDS, "confidence", "defects", "retry_action", "prompt_patch"],
}


CONCEPT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"passed": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 300}},
    "required": ["passed", "reason"],
}


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Tier-1 report ingestion
# --------------------------------------------------------------------------- #

def load_tier1_report(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        rep = json.load(f)
    if "metrics" not in rep:
        raise ValueError(f"Tier-1 report has no 'metrics' section: {path}")
    return rep


def tier1_summary(rep: dict[str, Any]) -> dict[str, Any]:
    m = rep.get("metrics", {})
    out = {k: m.get(k) for k in TIER1_SUMMARY_KEYS if k in m}
    out["tier1_passed"] = bool(rep.get("passed"))
    out["profile"] = rep.get("profile")
    out["asset_class"] = rep.get("asset_class")
    out["gates"] = {g["id"]: g["status"] for g in rep.get("gates", [])}
    out["fail_reasons"] = rep.get("fail_reasons", [])
    gltf = rep.get("gltf") or {}
    val = gltf.get("validator") or {}
    if "num_errors" in val:
        out["gltf_validator_errors"] = val["num_errors"]
    elif val.get("available") is False:
        out["gltf_validator_errors"] = None
    exts = (gltf.get("document") or {}).get("extensions_used", [])
    if exts:
        out["gltf_extensions_used"] = exts
    return out


# --------------------------------------------------------------------------- #
# Endpoint capability probe
# --------------------------------------------------------------------------- #

def probe_endpoint(endpoint: str, model: str, timeout: int) -> dict[str, Any]:
    url = endpoint.rstrip("/") + "/models"
    info: dict[str, Any] = {"endpoint": endpoint, "model": model, "reachable": False, "image_input": False}
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            doc = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    info["reachable"] = True
    entry = None
    for item in doc.get("data", []):
        if item.get("id") == model:
            entry = item
            break
    if entry is None:
        info["model_listed"] = False
        info["available_models"] = [i.get("id") for i in doc.get("data", [])][:20]
        return info
    info["model_listed"] = True
    modalities = (entry.get("architecture") or {}).get("input_modalities")
    if modalities is None:
        info["modalities_reported"] = False
        info["image_input"] = True  # unknown capability: attempt the image call, fail closed later
    else:
        info["modalities_reported"] = True
        info["image_input"] = "image" in modalities
    return info


# --------------------------------------------------------------------------- #
# VLM call
# --------------------------------------------------------------------------- #

def image_data_url(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_user_text(prompt: str, category: str, height_m: float, rigged: bool, summary: dict[str, Any]) -> str:
    return _fill(
        USER_PROMPT_TEMPLATE,
        prompt=prompt,
        category=category,
        height_m=height_m,
        rigged=rigged,
        tier1_summary_json=json.dumps(summary, ensure_ascii=False, sort_keys=True),
    )


def _fill(template: str, **values: Any) -> str:
    """Placeholder substitution that is safe for templates containing JSON braces."""
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", str(value))
    return out


def call_vlm(
    endpoint: str,
    model: str,
    user_text: str,
    sheet_path: str | None,
    timeout: int,
    max_tokens: int = 1600,
    temperature: float = 0.0,
    reasoning_effort: str | None = "low",
    system_prompt: str = SYSTEM_PROMPT,
    json_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One chat completion. Local reasoning models can burn the whole budget on
    reasoning and return an empty content field, so the token budget escalates."""
    attempts: list[dict[str, Any]] = []
    budget = max(int(max_tokens), VLM_MIN_MAX_TOKENS)
    use_schema = json_schema is not None
    result: dict[str, Any] = {"ok": False, "error": "not attempted"}
    for _ in range(3):
        content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        if sheet_path:
            content.append({"type": "image_url", "image_url": {"url": image_data_url(sheet_path)}})
        body: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "max_tokens": budget,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content if sheet_path else user_text},
            ],
        }
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if (reasoning_effort or "none") == "none":
            body["chat_template_kwargs"] = {"enable_thinking": False}
            body["enable_thinking"] = False
        if use_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "verdict", "strict": True, "schema": json_schema}}
        req = urllib.request.Request(
            endpoint.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                doc = json.load(resp)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            result = {"ok": False, "error": f"HTTPError {exc.code}: {err_body or exc.reason}"}
            attempts.append({"max_tokens": budget, "error": result["error"]})
            if exc.code == 400 and use_schema:  # server without response_format support
                use_schema = False
                continue
            break
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            attempts.append({"max_tokens": budget, "error": result["error"]})
            break
        choices = doc.get("choices") or []
        if not choices:
            result = {"ok": False, "error": "empty choices", "raw": str(doc)[:500]}
            attempts.append({"max_tokens": budget, "error": "empty choices"})
            break
        message = choices[0].get("message") or {}
        text = (message.get("content") or "").strip()
        finish = choices[0].get("finish_reason")
        if not text:
            # Reasoning-only answer: fall back to the reasoning text, then escalate budget.
            text = (message.get("reasoning_content") or message.get("reasoning") or "").strip()
        attempts.append({"max_tokens": budget, "finish_reason": finish, "chars": len(text)})
        result = {
            "ok": bool(text),
            "content": text,
            "usage": doc.get("usage", {}),
            "model": doc.get("model", model),
            "finish_reason": finish,
            "attempts_internal": attempts,
        }
        if text:
            return result
        if budget >= 4096:
            return result
        budget = min(budget * 2, 4096)
    result["attempts_internal"] = attempts
    return result


def mock_vlm_response(mock_verdict: dict[str, Any] | str | None, tier1_passed: bool) -> dict[str, Any]:
    """Deterministic offline stand-in for the local VLM (unit tests / dry runs)."""
    if isinstance(mock_verdict, str):
        return {"ok": True, "content": mock_verdict, "usage": {}, "model": "mock-vlm"}
    if isinstance(mock_verdict, dict):
        return {"ok": True, "content": json.dumps(mock_verdict), "usage": {}, "model": "mock-vlm"}
    if tier1_passed:
        verdict = {
            "semantic_alignment": True,
            "structural_integrity": True,
            "anatomy_or_symmetry": True,
            "pbr_texture_cleanliness": True,
            "scale_and_grounding_visual": True,
            "overall_pass": True,
            "confidence": 0.93,
            "defects": [],
            "retry_action": "NONE",
            "prompt_patch": "",
        }
    else:
        verdict = {
            "semantic_alignment": True,
            "structural_integrity": False,
            "anatomy_or_symmetry": True,
            "pbr_texture_cleanliness": True,
            "scale_and_grounding_visual": True,
            "overall_pass": False,
            "confidence": 0.88,
            "defects": ["FRONT ORTHO: Tier-1 hard gate violations reported"],
            "retry_action": "REGENERATE_3D",
            "prompt_patch": "tighten silhouette; no holes in side panels",
        }
    return {"ok": True, "content": json.dumps(verdict), "usage": {}, "model": "mock-vlm"}


# --------------------------------------------------------------------------- #
# Verdict parsing + conjunctive enforcement
# --------------------------------------------------------------------------- #

def extract_json_object(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    while start >= 0:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(cleaned[start : i + 1])
                    except Exception:  # noqa: BLE001
                        break
        start = cleaned.find("{", start + 1)
    return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "pass", "1"):
            return True
        if low in ("false", "no", "fail", "0"):
            return False
    return None


def validate_verdict(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    verdict: dict[str, Any] = {}
    for field in CONJUNCTIVE_FIELDS:
        if field not in raw:
            errors.append(f"missing_field:{field}")
            continue
        b = _as_bool(raw[field])
        if b is None:
            errors.append(f"not_boolean:{field}")
            continue
        verdict[field] = b
    conf = raw.get("confidence")
    if conf is None:
        errors.append("missing_field:confidence")
    else:
        try:
            conf_f = float(conf)
        except (TypeError, ValueError):
            errors.append("not_number:confidence")
        else:
            if not (0.0 <= conf_f <= 1.0):
                errors.append("out_of_range:confidence")
            else:
                verdict["confidence"] = conf_f
    defects = raw.get("defects", [])
    if isinstance(defects, str):
        defects = [defects] if defects.strip() else []
    if not isinstance(defects, list):
        errors.append("not_list:defects")
        defects = []
    verdict["defects"] = [str(d) for d in defects]
    action = raw.get("retry_action")
    if action is None:
        verdict["retry_action_vlm"] = None
    elif str(action).strip().upper() in ACTION_COST:
        verdict["retry_action_vlm"] = str(action).strip().upper()
    else:
        errors.append(f"invalid_enum:retry_action={action}")
    verdict["prompt_patch"] = str(raw.get("prompt_patch", ""))
    verdict["overall_pass_vlm"] = _as_bool(raw.get("overall_pass"))
    return verdict, errors


def enforce_conjunction(
    verdict: dict[str, Any],
    tier1_passed: bool,
    min_confidence: float,
) -> dict[str, Any]:
    """The conjunctive rule: every criterion must be true, or the asset fails."""
    failing = [f for f in CONJUNCTIVE_FIELDS if not verdict.get(f, False)]
    confidence = float(verdict.get("confidence", 0.0))
    conjunctive_pass = len(failing) == 0
    low_confidence = confidence < min_confidence
    overall_pass = conjunctive_pass and not low_confidence and bool(tier1_passed)

    if overall_pass:
        action = "NONE"
        drivers: list[str] = []
    else:
        drivers = list(failing)
        if low_confidence and not drivers:
            drivers.append(f"confidence<{min_confidence}")
        if not tier1_passed and not drivers:
            drivers.append("tier1_gate_failed")
        cost = 0
        for d in drivers:
            cost = max(cost, ACTION_COST.get(REQUIRED_ACTION.get(d, "REGENERATE_3D"), 4))
        action = next(k for k, v in ACTION_COST.items() if v == cost)
    return {
        "overall_pass": overall_pass,
        "conjunctive_pass": conjunctive_pass,
        "failing_criteria": failing,
        "low_confidence": low_confidence,
        "min_confidence": min_confidence,
        "tier1_passed": bool(tier1_passed),
        "retry_action": action,
        "retry_drivers": drivers,
        "vlm_claimed_overall_pass": verdict.get("overall_pass_vlm"),
        "override_applied": verdict.get("overall_pass_vlm") is not None
        and bool(verdict.get("overall_pass_vlm")) != overall_pass,
    }


# --------------------------------------------------------------------------- #
# Bounded retry state + quarantine
# --------------------------------------------------------------------------- #

def load_state(path: str) -> dict[str, Any]:
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict) and isinstance(st.get("assets"), dict):
                return st
        except Exception:  # noqa: BLE001
            pass
    return {"assets": {}, "max_attempts": 3}


def save_state(path: str, state: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def quarantine_asset(quarantine_dir: str, asset_id: str, files: list[str]) -> str:
    dest = os.path.join(os.path.abspath(quarantine_dir), asset_id)
    os.makedirs(dest, exist_ok=True)
    for src in files:
        if src and os.path.isfile(src):
            shutil.copy2(src, os.path.join(dest, os.path.basename(src)))
    return dest


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def run_audit(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    tier1 = load_tier1_report(args.tier1_report)
    summary = tier1_summary(tier1)
    tier1_passed = bool(tier1.get("passed"))

    sheet_path = args.sheet
    sheet_report: dict[str, Any] | None = None
    if args.render_sheet:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        from qc_sheet_cli import render_sheet  # local import: optional dependency path

        # 兩個 DAG worker 同時在 iGPU 算圖偶發失敗（3A 第 3 輪十字鎬，單獨重跑正常）→ 重試一次
        for _attempt in range(2):
            rc, sheet_report, out, err = render_sheet(
                input_path=args.input,
                out_path=args.sheet_out,
                report_path=os.path.splitext(args.sheet_out)[0] + "_report.json",
                blender_bin=args.blender,
                igpu_node=None if args.igpu_node in ("", "none") else args.igpu_node,
                timeout=args.render_timeout,
            )
            if rc == 0 and os.path.isfile(args.sheet_out):
                break
            time.sleep(2.0)
        if rc != 0 or not os.path.isfile(args.sheet_out):
            result = {
                "audit_status": "SHEET_RENDER_FAILED",
                "overall_pass": False,
                "sheet_render": {"rc": rc, "stdout": out[-1500:], "stderr": err[-1500:]},
                "timestamp": now_iso(),
            }
            _write_out(args, result)
            return 1, result
        sheet_path = args.sheet_out

    if not sheet_path or not os.path.isfile(sheet_path):
        result = {
            "audit_status": "SHEET_MISSING",
            "overall_pass": False,
            "hint": "pass --sheet <path.jpg> or --render-sheet --input <asset.glb>",
            "timestamp": now_iso(),
        }
        _write_out(args, result)
        return 1, result

    endpoint_info: dict[str, Any] = {"mock": True} if args.mock_vlm else probe_endpoint(args.endpoint, args.model, args.timeout)
    use_image = True
    if args.text_only:
        use_image = False
        endpoint_info["forced_text_only"] = True
    elif not args.mock_vlm:
        if not endpoint_info.get("reachable"):
            result = {"audit_status": "ENDPOINT_UNREACHABLE", "overall_pass": False, "endpoint": endpoint_info,
                      "timestamp": now_iso()}
            _write_out(args, result)
            return 1, result
        use_image = bool(endpoint_info.get("image_input"))

    mock_verdict: dict[str, Any] | str | None = None
    if args.mock_vlm and args.mock_verdict_file:
        with open(args.mock_verdict_file, "r", encoding="utf-8") as f:
            raw = f.read()
        try:
            mock_verdict = json.loads(raw)
        except Exception:  # noqa: BLE001
            mock_verdict = raw  # deliberately malformed payload for fail-closed tests
    elif args.mock_vlm and args.mock_verdict:
        mock_verdict = args.mock_verdict

    user_text = build_user_text(args.prompt, args.category, args.height_m, args.rigged, summary)

    verdict: dict[str, Any] = {}
    raw_content = ""
    audit_status = "OK"
    vlm_meta: dict[str, Any] = {}
    parse_attempts = max(1, int(args.parse_retries) + 1)
    repair_context: str | None = None
    repair_errors: list[str] = []
    for attempt in range(parse_attempts):
        if args.mock_vlm:
            call = mock_vlm_response(mock_verdict, tier1_passed)
        else:
            prompt_text = user_text
            if repair_context:
                prompt_text = _fill(
                    REPAIR_PROMPT_TEMPLATE,
                    errors=", ".join(repair_errors) or "unparseable output",
                    previous=repair_context[:1500],
                )
            call = call_vlm(
                args.endpoint, args.model, prompt_text, sheet_path if use_image else None,
                timeout=args.timeout, max_tokens=args.max_tokens,
                reasoning_effort=str(args.reasoning_effort or "none"),
                json_schema=VERDICT_JSON_SCHEMA,
            )
        if not call.get("ok"):
            vlm_meta = {"error": call.get("error"), "attempts": attempt + 1}
            audit_status = "VLM_CALL_FAILED" if attempt + 1 < parse_attempts else "VLM_CALL_FAILED"
            break
        raw_content = call.get("content", "")
        vlm_meta = {"usage": call.get("usage", {}), "model": call.get("model"), "attempts": attempt + 1,
                    "finish_reason": call.get("finish_reason"),
                    "internal_token_escalation": call.get("attempts_internal"),
                    "image_input_sent": bool(use_image and sheet_path)}
        doc = extract_json_object(raw_content)
        if doc is None:
            audit_status = "VLM_OUTPUT_INVALID"
            repair_context, repair_errors = raw_content, ["no JSON object found in answer"]
            continue
        verdict, errors = validate_verdict(doc)
        if errors:
            audit_status = "VLM_OUTPUT_INVALID"
            vlm_meta["validation_errors"] = errors
            repair_context, repair_errors = raw_content, errors
            continue
        audit_status = "OK"
        break

    if audit_status != "OK":
        # Fail closed: no verdict -> never a pass, and infrastructure problems do not burn a retry.
        enforcement = enforce_conjunction(
            {f: False for f in CONJUNCTIVE_FIELDS}, tier1_passed, args.min_confidence
        )
        enforcement["retry_action"] = "NONE"
        enforcement["retry_drivers"] = [audit_status.lower()]
        result = {
            "audit_status": audit_status,
            "overall_pass": False,
            "enforcement": enforcement,
            "endpoint": endpoint_info,
            "vlm": vlm_meta,
            "raw_content": raw_content[:2000],
            "sheet": os.path.abspath(sheet_path),
            "tier1_summary": summary,
            "attempt_consumed": False,
            "timestamp": now_iso(),
        }
        _write_out(args, result)
        return 1, result

    if not use_image:
        # Text-only endpoint: the 5 visual criteria cannot be judged -> inconclusive, fail closed.
        result = {
            "audit_status": "IMAGE_INPUT_UNAVAILABLE",
            "overall_pass": False,
            "enforcement": {
                "overall_pass": False,
                "conjunctive_pass": False,
                "failing_criteria": [],
                "retry_action": "NONE",
                "retry_drivers": ["vlm_endpoint_has_no_image_input"],
                "override_applied": False,
            },
            "endpoint": endpoint_info,
            "vlm": vlm_meta,
            "sheet": os.path.abspath(sheet_path),
            "attempt_consumed": False,
            "timestamp": now_iso(),
        }
        _write_out(args, result)
        return 1, result

    enforcement = enforce_conjunction(verdict, tier1_passed, args.min_confidence)

    # Bounded retry counter + quarantine.
    state_path = args.state_file or os.path.join(os.path.dirname(os.path.abspath(args.out)), "vlm_qc_state.json")
    state = load_state(state_path)
    state["max_attempts"] = args.max_attempts
    entry = state["assets"].get(args.asset_id) or {"attempts": 0, "status": "NEW", "history": []}
    entry["attempts"] = int(entry["attempts"]) + 1
    entry["status"] = "PASS" if enforcement["overall_pass"] else ("QUARANTINE" if entry["attempts"] >= args.max_attempts else "RETRY")
    entry["last_retry_action"] = enforcement["retry_action"]
    entry["last_verdict"] = {k: verdict.get(k) for k in CONJUNCTIVE_FIELDS}
    entry["history"].append(
        {
            "attempt": entry["attempts"],
            "timestamp": now_iso(),
            "overall_pass": enforcement["overall_pass"],
            "retry_action": enforcement["retry_action"],
            "failing_criteria": enforcement["failing_criteria"],
            "confidence": verdict.get("confidence"),
        }
    )
    entry["history"] = entry["history"][-10:]
    state["assets"][args.asset_id] = entry
    save_state(state_path, state)

    quarantined: str | None = None

    result = {
        "audit_status": "OK",
        "asset_id": args.asset_id,
        "prompt": args.prompt,
        "category": args.category,
        "sheet": os.path.abspath(sheet_path),
        "sheet_stats": (sheet_report or {}).get("sheet_stats"),
        "endpoint": endpoint_info,
        "model": args.model,
        "vlm": vlm_meta,
        "verdict": verdict,
        "enforcement": enforcement,
        "overall_pass": enforcement["overall_pass"],
        "retry_action": enforcement["retry_action"],
        "retry_state": entry,
        "max_attempts": args.max_attempts,
        "quarantine_dir": None,
        "tier1_summary": summary,
        "raw_content": raw_content[:2000],
        "timestamp": now_iso(),
    }
    _write_out(args, result)

    if entry["status"] == "QUARANTINE":
        quarantined = quarantine_asset(
            args.quarantine_dir,
            args.asset_id,
            [args.tier1_report, sheet_path, args.out],
        )
        entry["quarantine_dir"] = quarantined
        save_state(state_path, state)
        result["quarantine_dir"] = quarantined
        _write_out(args, result)
        quarantine_asset(args.quarantine_dir, args.asset_id, [args.out])

    if enforcement["overall_pass"]:
        return 0, result
    if entry["status"] == "QUARANTINE":
        return 3, result
    return 2, result


def _write_out(args: argparse.Namespace, result: dict[str, Any]) -> None:
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Tier-2 conjunctive VLM QC audit (local R9700 endpoint)")
    ap.add_argument("--tier1-report", required=True, help="Tier-1 QC report JSON from qc_cli.py")
    ap.add_argument("--asset-id", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--category", default="prop", help="hero_character | prop | modular_env | creature")
    ap.add_argument("--height-m", dest="height_m", type=float, default=1.0)
    ap.add_argument("--rigged", action="store_true")
    ap.add_argument("--sheet", help="Existing 6-view contact sheet JPEG")
    ap.add_argument("--render-sheet", action="store_true", help="Render the sheet first (needs --input)")
    ap.add_argument("--input", help="Asset used when --render-sheet is set")
    ap.add_argument("--sheet-out", default="/tmp/qc_sheet.jpg", help="Sheet path when --render-sheet is set")
    ap.add_argument("--blender", default=os.environ.get("BLENDER_BIN", "/mnt/c/ai_tools/blender/current/blender"))
    ap.add_argument("--igpu-node", default=os.environ.get("QC_SHEET_IGPU_NODE", "renderD129"))
    ap.add_argument("--render-timeout", type=int, default=600)
    ap.add_argument("--out", required=True, help="Audit report JSON path")
    ap.add_argument("--state-file", help="Retry-state JSON path (default: <out dir>/vlm_qc_state.json)")
    ap.add_argument("--quarantine-dir", default=os.path.join(os.getcwd(), "artifacts", "quarantine"))
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--max-tokens", type=int, default=3200)
    ap.add_argument("--reasoning-effort", default="none", help="Sidecar reasoning effort: low|medium|xhigh|none")
    ap.add_argument("--min-confidence", type=float, default=0.80)
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--parse-retries", type=int, default=2, help="Extra VLM repair calls when the JSON answer is malformed")
    ap.add_argument("--mock-vlm", action="store_true", help="Offline deterministic stand-in (unit tests / dry runs)")
    ap.add_argument("--mock-verdict", help="Inline JSON verdict used by --mock-vlm")
    ap.add_argument("--mock-verdict-file", help="File with the raw mock VLM payload (may be malformed)")
    ap.add_argument("--text-only", action="store_true", help="Force the text-only path (endpoint without image input)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        rc, result = run_audit(args)
    except Exception as exc:  # noqa: BLE001
        print(f"VLM_QC_AUDIT ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    summary = {
        "audit_status": result.get("audit_status"),
        "overall_pass": result.get("overall_pass"),
        "retry_action": (result.get("enforcement") or {}).get("retry_action"),
        "failing_criteria": (result.get("enforcement") or {}).get("failing_criteria"),
        "retry_state": (result.get("retry_state") or {}).get("status"),
        "attempts": (result.get("retry_state") or {}).get("attempts"),
        "quarantine_dir": result.get("quarantine_dir"),
        "out": os.path.abspath(args.out),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
