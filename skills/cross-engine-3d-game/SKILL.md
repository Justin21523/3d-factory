---

## name: cross-engine-3d-game description: Use when exporting assets for Godot 4.7, Unity 6, or Three.js 0.187, solving 3D spatial layouts, running physics pre-flight checks, driving AgentBridge v1 RPC, or verifying agent-gate anti-simplification rules.

# Cross-Engine 3D Game Skill (`3d-factory` / `/mcp/game`)

## Scope

Bridge validated 3D assets into Godot 4.7.2, Unity 6000.4.9f1, and Three.js 0.187.0 with deterministic spatial layout, physics pre-flight, unified RPC testing, and anti-simplification gates.

## Core Contracts

- **Dual-Track GLB**: Always ship uncompressed `asset_master.glb` (no Draco/Quantization) to Godot/Unity; keep collision suffixes (`-colonly`, `-convcolonly`, `-boxcolonly`) on `bpy.types.Object.name` (avoids `godot#115869`).  
- **AgentBridge v1 (DR-3)**: Unified 5-command JSON-RPC 2.0 over TCP `127.0.0.1` (or Web Bridge): `reset(seed, config)`, `step(action_chunk, ticks)`, `observe(include_rgb, width, height)`, `get_telemetry()`, `set_clock_mode(mode, time_scale)`.  
- **Clock Modes**: `STEP_LOCK`, `PAUSED_CHUNK_STEP` (`dt = 1/60`, default 12 ticks), `ASYNC_DUAL_CLOCK`.  
- **Headless Safety**: Godot `--headless` disables viewport readback (returns empty RGB \+ warning); Unity `OnDestroy()` flushes `AsyncGPUReadback.WaitAllRequests()` (avoids `UUM-143136`).

## Workflow

1. **Export & Validate (`export_validate_glb`)**: Runs `blender_exporter.py` followed immediately by Tier-1 `qc_cli.py`.  
2. **Solve Layout (`solve_spatial_layout`)**: Stage 1 feasibility & conflict core → Stage 2 support DAG elevation \+ `scipy.optimize` SLSQP (`yaw_only`, zero collision).  
3. **Physics Pre-Flight (`validate_preflight_physics`)**:  
   - Pairwise 3D penetration & 5-point bottom grounding (`trimesh`).  
   - Jump parabola reachability (`UNREACHABLE_JUMP` detection).  
   - Humanoid capsule doorway clearance (`W >= 1.20m`, `H >= 1.95m`) & camera occlusion.  
   - NavMesh connectivity (`recast-navigation-js` WASM or Grid A\* fallback).  
4. **Engine Import (`import_engine_asset`)**: Copies validated GLB into Godot/Unity/Three.js target directory with engine-specific guidance.  
5. **Deterministic Gate Audit (`run_deterministic_gates`)**: Checks Gate 3 AST constant contract diff (blocks unapproved \>10% difficulty nerfs) and emits SHA-256 signed certificate.  
6. **Live RPC (`agent_bridge_rpc`)**: Invokes any of the 5 AgentBridge v1 commands against a running game instance.

## MCP Tools (`/mcp/game`)

- `export_validate_glb`  
- `solve_spatial_layout`  
- `validate_preflight_physics`  
- `import_engine_asset`  
- `run_deterministic_gates`  
- `agent_bridge_rpc`

## Key Modules

- `src/spatial_solver/{schema,solver,preflight}.py`  
- `src/bridges/godot/AgentBridge.gd`  
- `src/bridges/unity/{CrossEngineGlbImporter,AgentBridgeRuntime}.cs`  
- `src/bridges/threejs/{SimCore,agent_bridge_3d}.js`  
- `src/bridges/python_sdk/client.py`  
- `src/gate/audit_gates.py`  
- `src/mcp_servers/game_server.py`