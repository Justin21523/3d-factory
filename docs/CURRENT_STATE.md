# Spoke B（3D Factory）當前進度狀態

- **最後更新**：2026-12-13（P2-4B SkinTokens 綁骨接線、跨引擎動作重定向與 PartCrafter 真實分件實測結案）  
- **目前階段**：**P2-1 ～ P2-4B 完成（全專案 66 項測試：65 通過 / 1 跳過實機 VLM / 0 失敗）**  
- **主專案底座基準**：`workstation_ops` M17 Phase D 結案（commit `4e50f87`，紅線違規 0）。  
- **已就位之本機引擎與工具**：  
  - Blender `4.5.17 LTS`（`/mnt/c/ai_tools/blender/current/blender`）  
  - Godot `4.7.2-stable`（`/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64`）  
  - Three.js `0.187.0`（離線 vendor 於 `/mnt/c/ai_tools/app-adapters/vendor/`）  
  - Unity Editor `6000.4.9f1`（`/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity` — 授權與 `-batchmode` 編譯驗收通過）  
  - 既有一代 3D 工具：`asset3d` / `motion3d`（`/mnt/c/ai_tools/3dgen/`，唯讀盤點完成見 `docs/LEGACY_3DGEN_AUDIT.md`，已封裝於 `src/asset_factory/legacy_wrapper.py`）  
- **已驗收之 Phase 0 ＋ Wave 1 ＋ Wave 2 Phase 1 元件（2026-12-13）**：  
  - **任務 A–C（Phase 0 工程底座）**：標準目錄、`scripts/archive_to_6tb.sh`、Blender Tier-1 QC 閘門（`blender_qc_gate.py` + `qc_cli.py`，3/3 通過）、Godot/Web `AgentBridge v1` + `agent-gate` Gate 1/3 原型（6/6 通過）。  
  - **Wave 1（本地 Coding Agent `llm-local` 全能化）**：Sidecar `:8082` 支援 `llm-local/{iq3s,fast,q6}` 路由與 `qwen-local` 相容別名；全線 CLI（`opencode`/`opencode2`/`pi-local`/`pi`/`pi-next`/`omp-local`/`claude-local`/`hermes-local`/`ai`/`ai-orchestrate`）統一對齊 `llm-local/iq3s` 與 `AGENTS.md`；新增 `ai-backup-edits` 與 `/backup-edits`；Konsole PTY 與 E2E 實測全數通過（見 `docs/LOCAL_AGENTS_CHEATSHEET.md`）。  
  - **Wave 2 DR-B2 Phase 1（`21/21` 全專案測試通過）**：
    - `P1-1`：`src/asset_factory/legacy_wrapper.py`（100% `gpu-lease` 包裝 + `commercial`/`research` 雙軌）  
    - `P1-2`：`src/spatial_solver/{schema.py,solver.py,preflight.py}` + `navmesh_worker/`（`recast-navigation` WASM 連通 + SLSQP 零碰撞 `loss = 1.54e-11` + `UNREACHABLE_JUMP` 攔截）  
    - `P1-3`：`src/asset_factory/blender_exporter.py`（`-colonly` Object 命名強制 + 無壓縮 `asset_master.glb` 過 QC Gate）、`src/bridges/unity/{CrossEngineGlbImporter.cs,AgentBridgeRuntime.cs}`（Unity 6000.4.9f1 `-batchmode` 零錯誤編譯）、`src/bridges/threejs/{SimCore.js,agent_bridge_3d.js}`（120 步同種子 SHA-256 雜湊 100% 一致）  
- **總驗收報告**：見 `docs/OVERNIGHT_RUN_REPORT_20261213.md`。  
- **P2-1（2026-12-13，QC 雙層閘門升級）**：Tier-1 擴充為 **9 道硬門禁**（流形／法線體積／退化幾何／微碎片／分級 LOD `hero 35k(硬上限 50k)｜prop 10k｜modular 4k`／UV 越界＋利用率／骨骼權重 `1≤k≤4`＋`|Σw−1|<1e-4`／接地與公制尺度／glTF 擴充契約＋Khronos validator `numErrors==0`）；新增 **Tier-2** `blender_qc_sheet.py`＋`qc_sheet_cli.py`（AMD iGPU `renderD129` 零 X11 離屏、1536×1024 六視角拼圖、實測 2.07 s、RTX 5080 全程 0%）與 `vlm_qc_audit.py`（`llm-local/iq3s` 合取式 5 布林＋最小回退 `retry_action`＋3 次重試 `QUARANTINE`；真實端點實測 pass 23.8 s／fail 28.9 s 並精確點出破洞與 1.5 m 懸浮）。全專案測試 **47/47 通過**，詳見 `docs/P2-1_Tier-1 九道硬門禁與 Tier-2 VLM 合取式審查.md`。
- **P2-2（2026-12-13，重拓撲／UV／OptiX PBR 烘焙與蒙皮硬化＋扁平備份修正）**：新增 `src/asset_factory/retopo_bake.py`、`src/asset_factory/retopo_bake_cli.py`（`hero` Voxel Remesh＋QuadriFlow／`prop`、`modular` 禁 Voxel 保邊簡化＋>35° Sharp＋WeightedNormal、自動 UV 展開與 `[0,1]^2` 保護＋Texel Density、Cycles `OPTIX→CUDA` 探測與 `--cpu-fallback`、`use_denoising=False`、EMIT 通道隔離烘焙＋ORM 打包、GPU 強制走 `gpu-lease`、雙軌匯出 `asset_master.glb` 與選配 `.web.glb`）與 `src/asset_factory/skinning_harden.py`（關閉 `use_deform_preserve_volume`、肩胯群組平滑、clean `0.01`／limit `4`／normalize_all）。同步修正 `ai-backup-edits` 與 `AGENTS.md` 為預設**扁平備份至 `~/Downloads/` 根目錄**（不建子資料夾）。`tests/test_retopo_bake_and_skinning.py`（4/4 通過，含 FBX 綁骨硬化與 P2-1 九道門禁／G7），全專案 **51/51 通過**。
- **P2-3（2026-12-13，ADR-001＋DAG 調度器＋FastMCP 整合層＋精簡技能包）**：
  - 策略決策紀錄：`docs/ADR_001_本地Agent實戰診斷與策略調整.md`（歸檔 P2-1 101 輪四大病灶並定案暫停「本地 Coding Agent 優先」原則）。
  - `src/asset_factory/manifest.py`：`asset_manifest.json` Schema v2.0.0 建置／驗證器，`commercial_clean` 預設嚴格攔截 `CC-BY-NC`、`Hunyuan 2.1`、`sonata`、`RMBG-2.0` 等非商用標記。
  - `src/asset_factory/dag_orchestrator.py`：`QUEUED → RUNNING → PUBLISHED / QUARANTINE / FAILED` 狀態機、`artifacts/staging → published / quarantine` 生命週期、`MAX_CONCURRENT_HEAVY_STAGES = 2`（`threading.Semaphore(2)` 硬護欄）、串接 `retopo_bake_cli`／`skinning_harden`／`qc_cli`／`vlm_qc_audit`（支援 `--mock-vlm` 並補最小有效 JPEG 佔位圖）與 `retry_asset_stage`（最多 3 次重試，超限自動移入 `quarantine/`）。
  - `src/mcp_servers/create_server.py`（5 工具）與 `src/mcp_servers/game_server.py`（6 工具）：純函式 `TOOL_REGISTRY`＋延遲匯入重量級依賴，`build_fastmcp_server()` 已於 `/mnt/c/ai_tools/mcp-gateway/venv/bin/python`（FastMCP 4.2.7）實測建置通過；未改動運行中的 `:8770` systemd 服務。
  - 精簡技能檔：`skills/asset-factory/SKILL.md` 與 `skills/cross-engine-3d-game/SKILL.md`（皆 ≤ 200 行）。
  - `tests/test_dag_and_mcp_servers.py`（7/7 通過），全專案 58 項測試（57 ok / 1 skipped `VLM_QC_LIVE=1`）。
- **P2-4A（2026-12-13，修補 UTF-8 扁平備份＋商用安全多模態 3D 生成接線層＋真實道具端到端實測）**：
  - `ai-backup-edits` 已加上 `-c core.quotepath=false`，通過中文檔名（`ADR_001_本地Agent實戰診斷與策略調整.md`）單元實測。
  - 唯讀盤點報告：`docs/P2_4_LOCAL_3D_MODELS_INVENTORY.md`（ComfyUI `0.47.1` 在線、`trellis32`/`pixal3d`/`pixal3d_mv`/`moge`/`BiRefNet`/`partcrafter`/`holopart` 與 `flux3-image-klein` 皆可離線呼叫）。
  - 新增 `src/asset_factory/generators/dispatcher.py`（支援 `text_to_3d`、`image_to_3d`、`multiview_to_3d` 含 `part_split`、`commercial_clean` 嚴格阻擋 `sonata`/`RMBG-2.0`/`hunyuan21`、ComfyUI 類預設 `gpu-lease --class HIGH` 防 `comfy_queue_nonempty` 自搶佔、獨立 runner 維持 `BATCH`、道具 Prompt 覆寫避開 A-pose 後綴），並接線進 `dag_orchestrator.py`。
  - 真實 RTX 5080 端到端冒煙實測 **`iron_chest_smoke`**（`artifacts/published/prop/iron_chest_smoke/`）：`text_to_3d`（`flux3-image-klein` → `BiRefNet` → `trellis32`，`gpu-lease` `elapsed_s=254.58s` 含冷卻、`generated_raw.glb` 19.2 MB、結束後穩態 VRAM `506 MiB`）→ `retopo_bake`（`asset_master.glb` 1.0 MB，4,000 三角面，1 連通殼體，`min_z=0.0`，`dimensions_m=[1.002, 0.780, 0.743]`）→ Tier-1 九道門禁 `PASS`（G6 UV 覆蓋率 `WARN`、G7 `SKIP`）→ Tier-2 iGPU 6 視角拼圖＋R9700 `llm-local/iq3s` 實審 `overall_pass: True`（`confidence: 0.9`、`defects: []`）。
  - 新增 `tests/test_generator_dispatcher.py`（4/4 通過），全專案 **62 項測試（61 ok / 1 skipped `VLM_QC_LIVE=1`）**。
- **P2-4B（2026-12-13，SkinTokens 綁骨接線＋無頭動作重定向＋PartCrafter 真實分件實測）**：
  - 新增 `src/asset_factory/generators/rigging_adapter.py`：唯讀封裝本機 `SkinTokens`（ComfyUI `wf_rig`），強制 `gpu-lease run --class HIGH --tag 3d-factory:<asset_id>:rig`，並自動銜接 `skinning_harden.py`（LBS 4 骨上限硬化＋權重歸一化）。
  - 新增 `src/asset_factory/motion_retarget.py`：純 Blender 4.5 無頭 `bpy`（0 付費外掛），支援 Mixamo／SkinTokens 骨名對齊 **Godot 4.7 `SkeletonProfileHumanoid`**、Rest-Pose 身高歸一化、Root Motion 水平位移分離至 `Root`、以及 `-loop` 尾頭 SLERP 平滑混合。
  - **授權防漏修正**：盤點發現 `partcrafter/run.py` 未加 `--no-paint` 會呼叫 `hunyuan21` 貼圖，已於 `dispatcher.py` 在 `commercial_clean` 模式強制加上 `--no-paint`，維持純 MIT 授權鏈。
  - 已接線進 `dag_orchestrator.py`（`enable_rigging`）與 `src/mcp_servers/create_server.py`（`submit_asset_job` 支援 `prompt`／`reference_images`／`enable_rigging`／`part_split`）。
  - 真實 RTX 5080 `partcrafter` 分件實測（`artifacts/published/prop/iron_chest_partcrafter/`）：`--class BATCH --no-paint`（tag `3d-factory:iron_chest_pc:gen`），耗時 `105.81s`、峰值 VRAM **`5,493 MiB`**、產出 **8/8 獨立子網格**（`parts_scene.glb`，總計 **1,089,678 面**，無騰訊貼圖污染）。
  - 新增 `tests/test_rigging_and_retarget.py`（4/4 通過，含 Blender 4.5 無頭重定向並通過 Tier-1 `G7_skin_weight_integrity: PASS`），全專案 **66 項測試（65 ok / 1 skipped `VLM_QC_LIVE=1`）**。
- **下一步**：檢閱 `git status` 與已發佈資產後統一本地提交，並進入 P2-5 App / Discord Bot 整合。

## Unity 驗收（2026-12-13）

- **Unity Hub 修復**：根因是使用者層 `~/.local/share/applications/unityhub.desktop` 的 `Exec` 指向不存在的 `/opt/unityhub/unityhub`（journal：status 127），Hub 本身無崩潰。實際安裝為 `/usr/lib/unityhub`（入口 `/usr/bin/unityhub`）。已新增 `~/.local/bin/unityhub-safe`（清除 NVIDIA PRIME 變數後呼叫 `/usr/bin/unityhub`），`.desktop` 改指向它（備份：`unityhub.desktop.bak-20261213`）。啟動後存活 >30 秒。未動任何 GPU 驅動 / 共用底座。
- **授權狀態**：Unity 6 使用 entitlement 授權（`~/.config/unity3d/Unity/licenses/UnityEntitlementLicense.xml`，2026-12-13 00:15 更新），不產生 `Unity_lic.ulf`；Licensing Client 回報 `Found 1 entitlements`。
- **6000.4.9f1 `-batchmode` 驗收**（測試專案已清理）：
  - 測試 1：`-batchmode -nographics -quit -projectPath ... -logFile -` → Exit 0，無 `error CSxxxx`、無 License 失敗（僅有無害訊息 `Access token is unavailable; failed to update`，隨後 `Successfully updated license`）。
  - 測試 2：Justin 已安裝 `xvfb`（`sudo apt install xvfb`）。以 `Xvfb :97 -screen 0 1280x720x24` + `DISPLAY=:97` 不加 `-nographics` 執行 → Exit 0，初始化 OpenGL 4.6 / llvmpipe 渲染上下文成功（先前以 Xephyr 亦通過）。注意：在 agent 工具環境下 `xvfb-run` 會卡住（等待 SIGUSR1），請改為手動啟動 Xvfb 再設 `DISPLAY`。DR-B2 截圖與視覺 QA 可行（CPU 軟體渲染）。
