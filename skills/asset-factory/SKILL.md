---

## name: asset-factory description: Use when generating, retopologizing, baking, skin-hardening, auditing, or publishing 3D assets through the Spoke B (3d-factory) deterministic pipeline and /mcp/create tools.

# Asset Factory Skill (`3d-factory` / `/mcp/create`)

## Scope

Operate the Blender 4.5.17 LTS headless 3D asset pipeline with commercial-clean provenance (`asset_manifest.json` Schema v2.0.0), hard RAM concurrency caps, and two-tier QC.

## Safety & Resource Guardrails

- **Commercial Clean default**: Block `CC-BY-NC`, `Hunyuan 2.1`, `sonata`, and `RMBG-2.0` under `profile="commercial_clean"`.  
- **GPU Scheduling**: Always route GPU-heavy generation (`legacy_wrapper.py`) and OptiX/CUDA bakes (`retopo_bake_cli.py`) through `gpu-lease run --class BATCH --tag 3d-factory:<job> -- ...`. Use `--cpu-fallback` for headless CPU tests.  
- **RAM Cap**: `dag_orchestrator.py` enforces `MAX_CONCURRENT_HEAVY_STAGES = 2` (64 GB DDR5 guard).  
- **Large Assets**: Never commit `*.glb`, `*.fbx`, `*.blend`, `*.png`, or `*.exr` to git; mirror published directories to `/mnt/backup6tb/3d_factory_archive/` via `scripts/archive_to_6tb.sh`.

## Pipeline Workflow

1. **Submit Job (`submit_asset_job`)**: Stages under `artifacts/staging/<job_id>/` and validates license provenance via `src/asset_factory/manifest.py`.  
2. **Retopo / UV / Bake (`retopo_bake_cli.py`)**:  
   - `hero`: `bmesh` cleanup → Voxel Remesh → QuadriFlow (Decimate fallback).  
   - `prop` / `modular`: Edge-preserving QSLIM/Decimate \+ sharp edges (\>35°) \+ `WeightedNormal`.  
   - Exports uncompressed `asset_master.glb` (Godot 4.7 / Unity 6 safe).  
3. **Rigged Characters (`skinning_harden.py`)**: Enforces `use_deform_preserve_volume = False`, max 4 bone influences/vertex, normalized weight sums.  
4. **Tier-1 Deterministic QC (`run_asset_qc` / `qc_cli.py`)**: Runs 9 hard gates inside Blender 4.5 headless (Exit `0` pass, Exit `2` fail).  
5. **Tier-2 Conjunctive VLM Audit (`vlm_qc_audit.py`)**: Supports `--mock-vlm` for offline CI; real audits inspect rendered contact sheets.  
6. **Publish or Quarantine**:  
   - Pass → `artifacts/published/<category>/<asset_id>/` with updated `asset_manifest.json`.  
   - Fail → Use `retry_asset_stage` (max **3** surgical attempts); exceeding cap moves asset to `artifacts/quarantine/<asset_id>/`.

## MCP Tools (`/mcp/create`)

- `submit_asset_job`  
- `get_asset_job_status`  
- `run_asset_qc`  
- `retry_asset_stage`  
- `export_engine_variants`

## Key Modules

- `src/asset_factory/manifest.py` — Schema v2.0.0 & license guard  
- `src/asset_factory/dag_orchestrator.py` — State machine & retry/quarantine  
- `src/asset_factory/retopo_bake.py` / `retopo_bake_cli.py` — Retopo, UV, PBR bake  
- `src/asset_factory/skinning_harden.py` — LBS 4-bone hardening  
- `src/asset_factory/blender_qc_gate.py` / `qc_cli.py` — Tier-1 QC gate  
- `src/asset_factory/vlm_qc_audit.py` — Tier-2 VLM audit  
- `src/mcp_servers/create_server.py` — Mountable FastMCP server