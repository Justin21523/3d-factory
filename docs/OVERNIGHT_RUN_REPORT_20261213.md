# 無人值守總工單執行報告（2026-12-13）

- **執行模型**：Gemini 4 Neon（High）  
- **執行模式**：無人值守連續執行（零中途暫停、嚴格遵守 3-strike 防卡死機制）  
- **安全紅線查核**：  
  - `/mnt/c/ai_models/`、GPU 驅動、系統安全核心（`security-layers` / `/etc/agent-guard` / `agent-gate`）、`h3-studio.service`：**0 異動**  
  - `127.0.0.1:8080`（`ai-llm-iq3s.service`，PID `247525`）：**全程零重啟、PID 未變**  
  - `git push`：**未執行**  
  - 修改前備份路徑：`~/Downloads/agy_backup_20261213/`（22 份原始設定／啟動腳本／Sidecar 檔案完整留存）  
  - 本次成果同步路徑：`~/Downloads/agy_changes_20261213/` 與 `~/Downloads/LOCAL_AGENTS_CHEATSHEET.md`

---

## 一、WAVE 1：本地 Coding Agent 全能化與互動實測

### W1-1：全域入口盤點與斷線修復

| Konsole 關鍵詞 | 實際目標程式 | 讀取設定檔 | 修復前問題 | 本次狀態 |
| :---- | :---- | :---- | :---- | :---- |
| `opencode` | `~/.local/bin/opencode` → `~/.opencode/bin/opencode` (`1.18.34`) | `~/.config/opencode/opencode.json` | `~/.bashrc` alias 繞過 wrapper 直呼 binary 且未載入 `env.opencode` | **已修復**（修正 `~/.bashrc` alias 與自動載入 MCP Token） |
| `opencode2` | `/mnt/c/ai_tools/opencode2/opencode2` | `/mnt/c/ai_tools/opencode2/config/opencode.json` | 模型 ID 為 `local/qwen-local` | **已升級**（`llm-local/iq3s`） |
| `pi-local` | `/mnt/c/ai_tools/ai-llm/pi-local` (`pi 1.5.2`) | `~/.pi/agent/{models.json,settings.json}` | 模型鎖死 `qwen-local` | **已升級**（`llm-local/iq3s` \+ 啟動橫幅 \+ `/model` 切換） |
| `pi` | `~/.local/bin/pi` | `~/.pi/agent/` | 指向已不存在的 Node `v22.18.0` 直接報錯退出 | **已修復**（改為 Node `v24.18.0` \+ 預設 `llm-local/iq3s`） |
| `pi-next` | `/mnt/c/ai_tools/pi-next/pi-next` | `~/.pi/agent/` | 模型鎖死 `qwen-local` | **已升級**（`llm-local/iq3s`） |
| `omp-local` | `/mnt/c/ai_tools/ai-llm/omp-local` | `/mnt/c/ai_tools/omp/agent/models.yml` | 僅定義 `ai-llm-local/qwen-local` | **已升級**（`llm-local/llm-local/iq3s`） |
| `claude-local` | `/mnt/c/ai_tools/ai-llm/claude-local` (`2.1.346`) | `/mnt/c/ai_tools/agent-state/claude-local/` | 環境變數為 `qwen-local` | **已升級**（`llm-local/iq3s` / `fast` / `q6`） |
| `hermes-local` | `/mnt/c/ai_tools/ai-llm/hermes-local` | `~/.hermes/profiles/ailocal/config.yaml` | 預設 `qwen-local` | **已升級**（`llm-local/iq3s`） |
| `ai` | `/mnt/c/ai_tools/ai-launcher/ai` | `ranking.json`（首選 `pi-local`） | tmux 狀態列未標示 `llm-local` | **已補強**（右側 `:8083` 面板 \+ `status-right` 顯示 `llm-local [profile]`） |
| `ai-orchestrate` | `~/.local/bin/ai-orchestrate` → `/mnt/c/ai_tools/ai-launcher/ai-orchestrate` | — | `~/.local/bin/` 缺少 symlink | **已修復**（建立 symlink） |

### W1-2：`llm-local` Sidecar 路由與三大 Profile

- 修改 `/mnt/c/ai_tools/ai-llm/sidecar/sidecar.py`（新增 `MODEL_PROFILES`、`resolve_model_profile`、`apply_profile_routing`、`handle_models`）：  
  - `llm-local/iq3s`（全域預設，262K ctx，預設 `reasoning_effort=medium`）  
  - `llm-local/fast`（200K ctx，預設 `reasoning_effort=low`）  
  - `llm-local/q6`（131K ctx，預設 `reasoning_effort=xhigh`、`temperature=0.2`）  
  - `llm-local` 與 `qwen-local` 皆完整保留向下相容別名。  
  - 新增單元測試 `/mnt/c/ai_tools/ai-llm/sidecar/tests/test_model_routing.py`，僅重啟 `ai-llm-sidecar.service`（不觸碰 `:8080`），實測 `GET :8082/v1/models` 與四個模型 ID 推論皆回傳 `PONG`。

### W1-3：核心工作原則對齊與自動備份機制

- 更新共用單一正本 `/mnt/c/ai_tools/agents/AGENTS.md`：明訂 `llm-local/{iq3s,fast,q6}` 端點、RTX 5080 強制走 `gpu-lease`、保護資產禁止修改，以及當次異動自動備份至 `~/Downloads/agent_edits/<YYYYMMDD_HHMMSS>/`。  
- 新增 `/mnt/c/ai_tools/ai-launcher/ai-backup-edits`（並建立 `~/.local/bin/ai-backup-edits` symlink）與 `/backup-edits` 斜線指令（已執行 `sync_commands.py` 同步至各 CLI），自動排除 `>20MB` 大檔、密鑰與權重，並產出 `SHA256SUMS.txt` 與 `MANIFEST.json`。

### W1-4：Konsole / PTY 真實互動測試數據（Pass 率 100%）

- **10/10 啟動關鍵詞檢查通過**：`opencode (1.18.34)`、`opencode2`、`pi (1.5.2)`、`pi-local`、`pi-next`、`omp-local`、`claude-local (2.1.346)`、`ai`、`ai-orchestrate`、`ai-backup-edits` 全數 Exit 0。  
- **PTY TUI 實測（`TERM=xterm-256color`, `COLORTERM=truecolor`）**：`pi-local` 與 `opencode` 皆正常啟動無亂碼，畫面清楚呈現 `llm-local` / `iq3s`。  
- **Profile 即時切換實測（`pi-local -p`）**：  
  - `llm-local/iq3s` → `OK_0`（`9.39s`）  
  - `llm-local/fast` → `OK_1`（`9.06s`）  
  - `llm-local/q6` → `OK_2`（`9.06s`）  
  - `llm-local/iq3s` → `OK_3`（`9.04s`）  
- **E2E 任務實測**：`pi-local` 與 `opencode` 成功於暫存 Git 專案修復 `demo.py`（`a - b` → `a + b`），`git diff --color=always` 產出 ANSI 紅綠 Diff；`:8770` MCP（`knowledge`, `web-read`, `create`, `game`）全數 HTTP 200；`:8083` 記錄 19 筆會話與 `llm-local [iq3s]` / `[fast->iq3s]` / `[q6->iq3s]` 標籤；`ai-backup-edits` 成功歸檔至 `~/Downloads/agent_edits/20261213_033441_w1_e2e_verify/`；`/tmp/local_agent_e2e_test/` 已清理。  
- **速查手冊**：已寫入 `/mnt/c/ai_projects/3d-factory/docs/LOCAL_AGENTS_CHEATSHEET.md` 並同步至 `~/Downloads/LOCAL_AGENTS_CHEATSHEET.md`。

---

## 二、WAVE 2：Spoke B DR-B2 Phase 1 核心落地

### P1-1：既有 `3dgen` 唯讀包裝層 ＋ `gpu-lease`

- 檔案：[legacy\_wrapper.py](file:///mnt/c/ai_projects/3d-factory/src/asset_factory/legacy_wrapper.py)、[test\_legacy\_wrapper.py](file:///mnt/c/ai_projects/3d-factory/tests/test_legacy_wrapper.py)  
- 100% 以 `gpu-lease run --class BATCH --tag 3d-factory:<job> -- ...` 包裝 `asset3d` / `motion3d`。  
- `commercial` 雙軌檢查強制僅允許 MIT 引擎（`trellis32`, `pixal3d`, `pixal3d_mv`）且 `--split off`，明確以 `CommercialLicenseError`（Exit 2）阻擋 `hunyuan21`、`partpacker`、`p3sam`/`sonata`（CC-BY-NC）與非商用動作模型。  
- 單元測試：**4/4 PASS**（`0.039s`）。

### P1-2：確定性空間求解器與 Pre-Flight 驗證核心

- 檔案：[schema.py](file:///mnt/c/ai_projects/3d-factory/src/spatial_solver/schema.py)、[solver.py](file:///mnt/c/ai_projects/3d-factory/src/spatial_solver/solver.py)、[preflight.py](file:///mnt/c/ai_projects/3d-factory/src/spatial_solver/preflight.py)、[navmesh\_preflight\_worker.mjs](file:///mnt/c/ai_projects/3d-factory/src/spatial_solver/navmesh_worker/navmesh_preflight_worker.mjs)、[test\_spatial\_solver.py](file:///mnt/c/ai_projects/3d-factory/tests/test_spatial_solver.py)  
- 實測數據：  
  - 6m × 5m 房間刻意穿模初值 → Stage 2 SLSQP 收斂至 **`final_loss = 1.54e-11`**，零碰撞、貼牆間隙 0、支撐 DAG 定高精確、5 點著地與 5 光線相機遮蔽通過。  
  - 無解約束（`4m` 桌入 `3m` 房＋`min_clearance=5.0m`）→ Stage 1 精確回報衝突編號 `['c_clear', 'c_zone']`。  
  - 跳躍運動學驗證：平跳（`Δh=0, gap=4.5m`）通過（`h_apex=1.8349m`, `d_safe=5.6238m`）；`+2.0m` 高台與過寬間距精準攔截 `UNREACHABLE_JUMP`。  
  - Linux WASM NavMesh：專案內 `src/spatial_solver/navmesh_worker/` 成功安裝 `recast-navigation`（`node_modules/` 已受 `.gitignore` 排除），實測回傳 `backend: "recast_navigation_wasm", reachable: true`。  
  - 附註：`ai_env` 未安裝 `rtree`，已於 `preflight.py` 實作純 NumPy Möller–Trumbore 射線相交回退 `_ray_mesh_hits`（無需安裝全域套件）。  
- 單元測試：**6/6 PASS**（`0.181s`）。

### P1-3：Blender 4.5 雙軌匯出器 ＋ Unity 6 ＋ Three.js 0.187 橋接

1. **Blender 4.5 雙軌 `.glb` 匯出器**：[blender\_exporter.py](file:///mnt/c/ai_projects/3d-factory/src/asset_factory/blender_exporter.py)、[test\_blender\_exporter.py](file:///mnt/c/ai_projects/3d-factory/tests/test_blender_exporter.py)  
   - 無頭套用 Scale/Rotation、`bmesh` 外法線重算、原點著地（`min_z == 0`）、將碰撞後綴強制寫回 `bpy.types.Object.name`（修正 `godot#115869`）、關閉 Draco/Quantization 匯出 `asset_master.glb`。  
   - 真實 Blender 4.5 測試：**1/1 PASS**（`0.754s`），產出之 `asset_master.glb` 直接通過 Tier-1 `qc_cli.py`（Exit 0）。  
2. **Unity 6000.4.9f1 跨引擎匯入器與 Runtime Bridge**：[CrossEngineGlbImporter.cs](file:///mnt/c/ai_projects/3d-factory/src/bridges/unity/CrossEngineGlbImporter.cs)、[AgentBridgeRuntime.cs](file:///mnt/c/ai_projects/3d-factory/src/bridges/unity/AgentBridgeRuntime.cs)  
   - 實作 `ScriptedImporter` 反射包裝 `glTFast`、`gltfast#63` 切線修正、後綴自動碰撞體、5 指令 RPC、`SimulationMode.Script` 鎖步、`GraphicsDeviceType.Null` 安全防護與 `OnDestroy()` 呼叫 `AsyncGPUReadback.WaitAllRequests()`（防 `UUM-143136`）。  
   - 於 `/tmp/unity_bridge_compile_test` 執行 Unity `6000.4.9f1 -batchmode -nographics -quit` 驗證：**`UNITY_RC=0`，零 `error CSxxxx`**，暫存專案已刪除。  
3. **Three.js 0.187.0 3D 橋接**：[SimCore.js](file:///mnt/c/ai_projects/3d-factory/src/bridges/threejs/SimCore.js)、[agent\_bridge\_3d.js](file:///mnt/c/ai_projects/3d-factory/src/bridges/threejs/agent_bridge_3d.js)、[test\_threejs\_bridge\_3d.py](file:///mnt/c/ai_projects/3d-factory/tests/test_threejs_bridge_3d.py)  
   - 實作零 DOM Mulberry32 `SimCore` 與同微任務 `renderer.render()` \+ `toDataURL()` / `webglcontextlost` 監聽。  
   - Node.js 實測 120 步同種子雙次執行：**SHA-256 狀態雜湊 100% 一致**（**1/1 PASS**）。

---

## 三、全專案驗收總計

- 執行 `python3 -m unittest discover -s tests -v`：**21 / 21 全數通過（3.945s，Exit 0）**  
- 涵蓋測試檔：  
  - `tests/test_blender_qc_gate.py`（3）  
  - `tests/test_agent_bridge_and_gate.py`（6）  
  - `tests/test_legacy_wrapper.py`（4）  
  - `tests/test_spatial_solver.py`（6）  
  - `tests/test_blender_exporter.py`（1）  
  - `tests/test_threejs_bridge_3d.py`（1）  
- Sidecar 測試（`/mnt/c/ai_tools/ai-llm/sidecar/tests/`）：包含新增 `test_model_routing.py` 全數通過。  
- 遺留項目：**無阻塞遺留項目**（DR-B2 Phase 2 `/mcp/game` 與 `skills/` 留待下一階段）。