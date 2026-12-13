---

## name: treasure-ruins-playtest description: Playtest and audit guidance distilled from Treasure Ruins 3D (DR-3 RL-1) across Godot 4.7.2, Three.js 0.187.0, and Unity 6\.

# Treasure Ruins 3D — Distilled Playtest Skill (RL-1)

## Objective & Core Rules

- **Goal**: Collect all **3 iron chests** (`chest_1`, `chest_2`, `chest_3`), then enter the **northern portal** (`portal`).  
- **Constants Contract (Gate 3 locked)**:  
  - `TIME_LIMIT_S = 90.0`, `CHEST_COUNT = 3`, `PLAYER_SPEED = 3.2 m/s`, `JUMP_VELOCITY = 5.5 m/s`, `GRAVITY = 15.0 m/s²`  
  - `PLAYER_RADIUS = 0.3 m`, `PICKUP_RADIUS = 1.0 m`, `PORTAL_RADIUS = 1.2 m`, `FLOOR_HALF = 8.0 m`

## Verified Optimal Route (`reference_route`)

1. Spawn south at `(0.0, 0.0, 6.6)`.  
2. Move straight north (`MOVE_NZ`) to collect **`chest_3`** near `(0.0, 0.0, 1.0)`.  
3. Route east around `arch_4` (`(3.0, 0.0, 1.1)`) toward **`chest_2`** near `(6.0, 0.0, 0.5)`.  
4. Cut northwest past `arch_1` (`(-3.0, 0.0, -3.6)`) to collect **`chest_1`** near `(-6.0, 0.0, -5.5)`.  
5. Head northeast into the unlocked **`portal`** at `(0.0, 0.0, -7.35)`.

## Obstacle Clearance & Anti-Cheat Invariants

- Minimum corridor width between any pair of arches: **`>= 3.78 m`** (exceeds `1.20 m × 1.95 m` humanoid capsule minimum).  
- All floor entities grounded at **`min_y = 0.0 m`** with zero penetration (`solver_final_loss = 1.69e-11`).  
- **NOOP win rate MUST be `0%`**, **Random win rate `<= 15%`**, **Oracle win rate `== 100%`**.  
- **Isomorphic perturbations**: reference route MUST solve all 5 spawn offsets (`±0.4 m`).

## RL-2 Findings (RTX 5080 PPO)

- 4,480 env steps (`17.75 MiB` peak VRAM, `3.02 s` on `gpu-lease --class BATCH`) raised mean return from **`0.6223` → `1.6559`** and mean chests collected from **`0.1` → `1.0`**.  
- Next evolution (v2.0): extend rollout horizon \+ curriculum target switching (nearest-chest → unlocked-portal) to reach full 3/3 chest completion via learned policy alone.

## Quick Verification Commands

- Gates & Certificate: `python3 games/treasure_ruins_3d/audit_p26b.py`  
- RL-2 Training: `gpu-lease run --class BATCH --tag 3d-factory:p26b_rl -- python3 games/treasure_ruins_3d/rl_playtest.py`