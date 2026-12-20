# Spoke B（3D Factory）當前進度狀態

- **2026-12-18 上午更新（P3-9 FinalLock，報告第 10 節）**：  
    
  - **上採樣 OOM 輪廓預判**（`dispatcher.upsample_precheck`）：  
    - 只用在樹木與岩石／晶石類；填滿率、高寬比、邊緣密度三項都超標才直接走 512。  
    - 調參集命中 6/6、誤判 3；保留集命中 1/1、誤判 4。  
    - compactness 沒有分辨力，未採用。範圍外的 OOM 仍靠降級救回。  
  - **魔法／冷色發光**：法杖補做後 PUBLISHED（VLM 0.95）。這是 v26b 跑完後補的，不算首過。  
  - **HUD 第 0 幀**：初值改成中性；W9 改掃 `index.html`。  
  - **火山 `_v26c` 從零**：41.96 min、20/20、OOM 0、W1–W9 全過、Unity 匯入 OK；首過 17/20。  
  - **MCP**：28 個工具（先前寫的「23」是錯的）。新建隔離的 `.venv-mcp`（fastmcp 4.1.8），讓 server 真的能執行；`scripts/local_zero_cloud_smoke.py` 以 MCP stdio 實際呼叫 28/28 工具，加上 `:8082` 與 Hermes，非 loopback 連線 0 次。  
  - **考卷**：`LOCAL_AGENT_3D_BENCHMARK_SPEC.md` 升到 v2（題 4、輪數／Token 上限、三引擎驗收）。  
  - **測試**：199 項 OK。  
  - **6TB**：`SHA256SUMS_SPOKE_B_P39.txt`（1274 檔）校驗 OK。  
  - **Hub `:8770` 正式上線（報告 10.9）**：`/mcp/3d_create`（17）、`/mcp/3d_game`（6）、`/mcp/3d_world`（5）。profile 為 `MCP_PROFILE=3d_factory`（claude-local／pi-local）。gateway 守門限制路徑、ID 與 host，既有 `/mcp/create`、`/mcp/game`、`/mcp/desktop` 工具清單沒有改變。順手修掉 world planner 呼叫 `:8082` 一直逾時回退的 bug。另新增 `~/.local/bin/claude-trust-projects`（已跑過 dry-run，尚未寫入）。


- **2026-12-18 更新（v26 修正輪＋v26b 從零重跑，報告第 9 節）**：  
    
  - **修正**：  
    - 發佈檔改用最終階段 GLB（v25 英雄的發佈檔沒有骨架）；英雄自動 idle＋walk，並有 `HERO_NO_ANIMATION` 門禁。  
    - 樹木：1024 為主，OOM 才降 512，加 chunky 樹葉提示；植被分類改成詞級比對（`vegetation.py`）。  
    - 燈具與熔岩類加 emissive（`emissive_glow.py`）。  
    - 水面相對 `pz`、挖盆地並避開路線；W8 加水面可見檢查；splatmap 改細顆粒。  
    - 四端共用 `submit_asset_job`；`tex_size` 下限 1024；24gb VRAM 分級。  
    - Unity 安裝 glTFast 6.22.0 等 5 個套件，並做真實匯入驗證。  
    - 新增 `docs/LOCAL_AGENT_3D_BENCHMARK_SPEC.md`。  
  - **v26 第一輪**：因 "oak" 誤判成樹，跑完第 1 主題後中止（紀錄已保留）。  
  - **v26b 從零**：  
    - 3.19 h ✅；首過 95% ✅；世界 5/5 W1–W9 ✅；英雄 10/10 有走路動作 ✅；水面 4/4 ✅；Unity 2 座真實匯入（rc 0、0 失敗、英雄有動畫）✅。  
    - 發佈 99/100 ❌（`steam_tesla_coil_wand` 缺發光電弧）。  
    - OOM 7 次 ❌，都是 1024 VAE decode，全數降級救回。  
    - 火山主題 46.2 min，超出 45 min 上限 ❌。  
  - **測試**：全專案 185 項 OK（1 skip）。  
  - **歸檔**：6TB 新增 `SHA256SUMS_SPOKE_B_V26B.txt`（2522 檔）校驗 OK。  
  - **已知限制**：法杖類發光效果；motion3d 手部 QA 警告；未安裝 URP；MCP 工具數為 23（不是 28）。


- **2026-12-17 更新（Spoke B 20h 自主工單結案，Claude Code 接手 AgY P3-7）**：  
    
  - 報告：`docs/SPOKE_B_20H_AUTONOMOUS_CLOSURE_REPORT.md`；稽核：`artifacts/autonomous_20h_audit.json`。  
  - **根因**：AgY 26.86 h 中有 48.6% 耗在 TRELLIS.2 upsample 1536 的 CUDA OOM。已修 RC1–RC9：1024 解析度＋remesh 階梯、無 pixal3d 備援、重拓撲目標面數與 `enforce_manifold`、UV、voxel 修復預設關閉、kit 批次重做、QC 拼圖光向、VLM `enable_thinking:false`＋json\_schema、世界編譯器改用 A\* 真實占地路線與 4 幀 VLM 審計卡 W8。  
  - **3A**：第 4 輪（超出 3 輪上限）29.6 min 全數達標。  
  - **3B 從零**：5 主題 2.63 h ✅。未全過：發佈 98/100、首過 83%、OOM 1、世界 1/5。  
  - **3B 修正後重編**（資產沿用，不計時）：5/5 W1–W9 ✅，Unity 2 座 rc=0、cs\_errors=0。熔岩提燈與楓樹未發佈，以角色替代。  
  - **測試**：全專案 164 項（163 OK／1 skip／0 fail）。  
  - **歸檔**：6TB 歸檔＋`SHA256SUMS_SPOKE_B_20H.txt`（2504 檔）校驗 OK。  
  - **已知限制**：植被品質中等、Unity 僅編譯層級（無 glTFast）、英雄無動作、Spellcast3D :8795 未啟動。


- **最後更新**：2026-12-15（P3-5B：核心 3D 產線工業化提速硬化 ＋ 高精細「可愛卡通 RPG 探索大世界」`embervale_cozy_rpg_01` 實作與 `W1–W8` 1080p 地面實玩見證，**Spoke B v2.4 全棧完全體結案**）  
    
- **目前階段**：**Spoke B v2.4 全棧完全體結案（P3-5B 完成；全專案 132 項測試：131 通過 / 1 跳過實機 VLM / 0 失敗）**  
    
- **主專案底座基準**：`workstation_ops` M17 Phase D 結案（commit `4e50f87`，紅線違規 0）。  
    
- **已就位之本機引擎與工具**：  
    
  - Blender `4.5.17 LTS`（`/mnt/c/ai_tools/blender/current/blender`）  
  - Godot `4.7.2-stable`（`/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64`）  
  - Three.js `0.187.0`（離線 vendor 於 `/mnt/c/ai_tools/app-adapters/vendor/`）  
  - Unity Editor `6000.4.9f1`（`/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity` — 授權與 `-batchmode` 編譯驗收通過）  
  - 既有一代 3D 工具：`asset3d` / `motion3d`（`/mnt/c/ai_tools/3dgen/`，唯讀盤點完成見 `docs/LEGACY_3DGEN_AUDIT.md`，已封裝於 `src/asset_factory/legacy_wrapper.py`）


- **已驗收之 Phase 0 ＋ Wave 1 ＋ Wave 2 Phase 1 元件（2026-12-13）**：  
    
  - **任務 A–C（Phase 0 工程底座）**：標準目錄、`scripts/archive_to_6tb.sh`、Blender Tier-1 QC 閘門（`blender_qc_gate.py` \+ `qc_cli.py`，3/3 通過）、Godot/Web `AgentBridge v1` \+ `agent-gate` Gate 1/3 原型（6/6 通過）。  
  - **Wave 1（本地 Coding Agent `llm-local` 全能化）**：Sidecar `:8082` 支援 `llm-local/{iq3s,fast,q6}` 路由與 `qwen-local` 相容別名；全線 CLI（`opencode`/`opencode2`/`pi-local`/`pi`/`pi-next`/`omp-local`/`claude-local`/`hermes-local`/`ai`/`ai-orchestrate`）統一對齊 `llm-local/iq3s` 與 `AGENTS.md`；新增 `ai-backup-edits` 與 `/backup-edits`；Konsole PTY 與 E2E 實測全數通過（見 `docs/LOCAL_AGENTS_CHEATSHEET.md`）。  
  - **Wave 2 DR-B2 Phase 1（`21/21` 全專案測試通過）**：  
    - `P1-1`：`src/asset_factory/legacy_wrapper.py`（100% `gpu-lease` 包裝 \+ `commercial`/`research` 雙軌）  
    - `P1-2`：`src/spatial_solver/{schema.py,solver.py,preflight.py}` \+ `navmesh_worker/`（`recast-navigation` WASM 連通 \+ SLSQP 零碰撞 `loss = 1.54e-11` \+ `UNREACHABLE_JUMP` 攔截）  
    - `P1-3`：`src/asset_factory/blender_exporter.py`（`-colonly` Object 命名強制 \+ 無壓縮 `asset_master.glb` 過 QC Gate）、`src/bridges/unity/{CrossEngineGlbImporter.cs,AgentBridgeRuntime.cs}`（Unity 6000.4.9f1 `-batchmode` 零錯誤編譯）、`src/bridges/threejs/{SimCore.js,agent_bridge_3d.js}`（120 步同種子 SHA-256 雜湊 100% 一致）


- **總驗收報告**：見 `docs/OVERNIGHT_RUN_REPORT_20261213.md`。  
    
- **P2-1（2026-12-13，QC 雙層閘門升級）**：Tier-1 擴充為 **9 道硬門禁**（流形／法線體積／退化幾何／微碎片／分級 LOD `hero 35k(硬上限 50k)｜prop 10k｜modular 4k`／UV 越界＋利用率／骨骼權重 `1≤k≤4`＋`|Σw−1|<1e-4`／接地與公制尺度／glTF 擴充契約＋Khronos validator `numErrors==0`）；新增 **Tier-2** `blender_qc_sheet.py`＋`qc_sheet_cli.py`（AMD iGPU `renderD129` 零 X11 離屏、1536×1024 六視角拼圖、實測 2.07 s、RTX 5080 全程 0%）與 `vlm_qc_audit.py`（`llm-local/iq3s` 合取式 5 布林＋最小回退 `retry_action`＋3 次重試 `QUARANTINE`；真實端點實測 pass 23.8 s／fail 28.9 s 並精確點出破洞與 1.5 m 懸浮）。全專案測試 **47/47 通過**，詳見 `docs/P2-1_Tier-1 九道硬門禁與 Tier-2 VLM 合取式審查.md`。  
    
- **P2-2（2026-12-13，重拓撲／UV／OptiX PBR 烘焙與蒙皮硬化＋扁平備份修正）**：新增 `src/asset_factory/retopo_bake.py`、`src/asset_factory/retopo_bake_cli.py`（`hero` Voxel Remesh＋QuadriFlow／`prop`、`modular` 禁 Voxel 保邊簡化＋\>35° Sharp＋WeightedNormal、自動 UV 展開與 `[0,1]^2` 保護＋Texel Density、Cycles `OPTIX→CUDA` 探測與 `--cpu-fallback`、`use_denoising=False`、EMIT 通道隔離烘焙＋ORM 打包、GPU 強制走 `gpu-lease`、雙軌匯出 `asset_master.glb` 與選配 `.web.glb`）與 `src/asset_factory/skinning_harden.py`（關閉 `use_deform_preserve_volume`、肩胯群組平滑、clean `0.01`／limit `4`／normalize\_all）。同步修正 `ai-backup-edits` 與 `AGENTS.md` 為預設**扁平備份至 `~/Downloads/` 根目錄**（不建子資料夾）。`tests/test_retopo_bake_and_skinning.py`（4/4 通過，含 FBX 綁骨硬化與 P2-1 九道門禁／G7），全專案 **51/51 通過**。  
    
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


- **P2-5A（2026-12-13，3D Factory 本機 Web App 互動工作台）**：  
    
  - 後端：`src/web_app/server.py`＋啟動腳本 `scripts/run_3d_factory_app.sh`（嚴格綁定 `127.0.0.1:8790`、非同步背景執行緒呼叫 `dag_orchestrator`、`/vendor/` 唯讀掛載本機 Three.js `0.187.0` 離線套件、`/api/assets/{path}` 嚴格防 Path Traversal、`POST /api/jobs/{id}/export` 串接 `game_server.import_engine_asset`）。  
  - 前端：`src/web_app/static/{index.html,styles.css,app.js}`（三欄工作室介面、多圖拖曳上傳縮圖、離線 Three.js `GLTFLoader` \+ `OrbitControls` 旋轉檢視、6 視角 QC 拼圖與 Tier-1/Tier-2 審查分頁、英文按鈕標籤＋繁中說明提示、零外部 CDN）。  
  - `tests/test_web_app.py`（5/5 通過，含 FastAPI API、授權攔截、路徑穿越防護與 Playwright 無頭瀏覽器煙霧測試：零外部請求、零 `console.error`、零 `pageerror`、成功載入 `iron_chest_smoke/asset_master.glb`），全專案 **71 項測試（70 ok / 1 skipped `VLM_QC_LIVE=1`）**。


- **P2-5A-v2（2026-12-13，Blender／Unity 級 3D 視口操控與清單去重升級）**：  
    
  - 視口升級：掛載離線 Three.js `0.187.0` `TransformControls`（`getHelper()`、`Q/W/E/R` 工具、拖曳自動暫停 `OrbitControls`、`World/Local`、`Snap 0.25m/15°/0.1`）、右上角互動式 XYZ 方向球（點擊軸端點切換 `Front/Back/Right/Left/Top/Bottom`）、`5` 切換 `Persp/Ortho`、`Z` 線框、`F` 對焦、Unity 風格右鍵 \+ `WASD/QE` 漫遊、左下角可編輯 `Pos/Rot/Scale` 數值檢視器與包圍盒尺寸、`Ctrl+Z` 還原、`Reset Transform` 與 `Ground to Y=0`。  
  - 清單去重修正：`server.py` 排除已發佈 `asset_id` 對應之舊 `staging/` `RUNNING`/`QUEUED` 重複紀錄；右側新增 `Published` / `All Jobs` 篩選分頁。  
  - Playwright 測試（`tests/test_web_app.py` 5/5 通過，全專案 **71 項測試：70 ok / 1 skipped `VLM_QC_LIVE=1`**）：零外部請求、零 `console.error`、零 `pageerror`，並通過 `W/E/R/Z/5/1/F` 快捷鍵、`Ground to Y=0` 與 `Reset Transform` 實測。


- **P2-5A-v3（2026-12-13，根治百萬面 WebGL Graphics Reset＋置頂 Gizmo＋`personal_unrestricted` 模式）**：  
    
  - **真正根因**：`dag_orchestrator._move_to_published()` 先複製舊 `job_state.json`（仍標記 `RUNNING`）才寫入 `PUBLISHED` 到 `staging/`，導致 `Published` 篩選過濾掉低面數 `iron_chest_smoke`，只剩 1,089,678 面的 `iron_chest_partcrafter` 被自動載入 60fps 渲染而觸發 KDE graphics reset。已雙重修復 `dag_orchestrator.py` 與 `server.py`，並保證低面數 `asset_master.glb` 永遠優先排序。  
  - **WebGL 防護**：新增 `GET /api/jobs/{id}/preview_glb` 無頭 Blender 4.5 降面快取（`preview_lod.glb ≤ 50k` 面，原檔下載／匯出不變）；前端改為**按需渲染（On-Demand Rendering）**、`pixelRatio <= 1.5` 與 `webglcontextlost`/`webglcontextrestored` 狀態處理。  
  - **等比置頂 Gizmo**：遍歷 `transformControls.getHelper()` 強制 `depthTest=false`、`depthWrite=false`、`renderOrder=999`，預設比例放大至 `1.45×`，並新增 `Gizmo -` / `Gizmo +`（快捷鍵 `-` / `=`）。  
  - **`personal_unrestricted` 模式**：於 `manifest.py`、`dispatcher.py`、`server.py`、`index.html` 新增並設為 Web App 預設（放行全模型與 `partcrafter` 貼圖，仍如實記錄授權；`commercial_clean` 依舊嚴格阻擋非商用元件）。  
  - 驗證：`test_web_app.py` **5/5 通過（1.631s，含 Gizmo `depthTest===false`、`-`/`=` 縮放、`Published` 完整列出兩筆資產且 `iron_chest_smoke` 排第一）**，`test_generator_dispatcher.py` 5/5 通過，全專案 **72 項測試（71 ok / 1 skipped `VLM_QC_LIVE=1`）**。


- **P2-5A-fix（2026-12-13，防快取與 WebGL 解耦）**：`server.py` 對 `/` 與 `/static/*` 加上 `Cache-Control: no-store`、`index.html` 加 `?v=20261213v3`；`app.js` 改為先綁定事件與呼叫 `refreshHealth()`／`refreshJobs()`，最後才以 `try/catch` 初始化 WebGL，並補全域 `error`／`unhandledrejection` 監聽。Playwright `--disable-webgl` 降級測試通過（全專案 **73 項**）。  
    
- **P2-5B（2026-12-13，3D Factory Discord Bot ＋ Hub Hermes 標準委派介面）**：  
    
  - `.gitignore` 補強排除 `*.env`、`.env`、`config/discord_bot.env`（保留 `*.env.example`）。  
  - `src/discord_bot/handlers.py`（純 Python 可測，強制 `DISCORD_ALLOWED_USER_IDS` 白名單＋靜默忽略 Bot 帳號）＋ `src/discord_bot/bot.py`（`/gen3d`、`/status`、`/qc`、`/export` Slash Commands，未在全域安裝 `discord.py`，提供 `.venv-bot` 隔離安裝指示）＋ `config/discord_bot.env.example` ＋ `scripts/run_3d_factory_bot.sh`。  
  - `src/discord_bot/hermes_bridge.py`：Hub Hermes 標準 CLI/JSON 委派入口（`list`、`status`、`qc`、`submit --json '...' [--dry-run]`、`export`）＋精簡技能檔 `skills/3d-factory-hermes-delegate/SKILL.md`。  
  - `tests/test_discord_bot_and_hermes.py`（4/4 通過），全專案 **77 項測試（76 ok / 1 skipped `VLM_QC_LIVE=1`）**。


- **P2-5C（2026-12-13，Spellcast3D 獨立側車與 Web App 一鍵匯入接力）**：  
    
  - 隔離記錄：`docs/P2_5C_SPELLCAST3D_SIDECAR.md`（嚴禁複製 AGPL-3.0 原始碼進 repo，僅以 `/mnt/c/ai_tools/spellcast3d/` 獨立側車＋`exports/` 目錄橋接）。  
  - 腳本：`scripts/setup_spellcast3d_sidecar.sh`（預設 `--dry-run` 實測命中 5 組本機共模權重 `trellis2`/`moge`/`birefnet`/`flux3-image-klein`/`qwen` 建立唯讀 symlink）與 `scripts/run_spellcast3d_sidecar.sh`（綁定 `127.0.0.1:8795`＋`gpu-lease --class HIGH --tag 3d-factory:spellcast3d`）。  
  - 橋接層：`src/asset_factory/spellcast_bridge.py`＋Web App 新增 `GET /api/spellcast/exports`、`POST /api/spellcast/import`（含路徑穿越 403 防護）與左側 **`Import from Spellcast3D`** 折疊面板。  
  - `tests/test_spellcast_bridge.py`（3/3 通過，含真實 Blender 4.5 GLB 接力跑通 `staging → Tier-1 QC → published/`），全專案 **80 項測試（79 ok / 1 skipped `VLM_QC_LIVE=1`）**。


- **P2-5D（2026-12-13，動作動畫閉環＋全品類真機實產＋跨代理工具鏈實通）**：  
    
  - 動作閉環：`src/asset_factory/generators/motion_adapter.py`（唯讀封裝 `motion3d`，強制 `gpu-lease --class BATCH --tag 3d-factory:<id>:motion`＋銜接 `motion_retarget.py`），已接線進 `dag_orchestrator.py`、`create_server.py`、`src/web_app/`（`Motion Prompt`＋按需 `THREE.AnimationMixer` 播放列）與 `src/discord_bot/`（`/gen3d`＋`/animate`）。  
  - **實產 A（`modular`: `stone_wall_arch`）**：`artifacts/published/modular/stone_wall_arch/` — RTX 5080 `trellis32` 生成 `174.8s`（穩態 VRAM `505 MiB`）→ 水密修復與 `export_tangents=True` → **`3,400` 三角面、Tier-1 九道門禁全 PASS（`rc=0`）**；Tier-2 iGPU 6 視角拼圖已產出（R9700 VLM 當次呼叫回 `HTTP 400`）。  
  - **實產 B（`hero`: `knight_npc_smoke`）**：`artifacts/published/hero/knight_npc_smoke/` — RTX 5080 `trellis32` 生成 `68.43s`（`12,000` 面）；紀錄 ComfyUI `SkinTokens` 節點 traceback 後依 3-strike 規則切換至確定性 Blender 綁骨＋`skinning_harden`＋`motion_retarget`（Godot 4.7 `SkeletonProfileHumanoid`：`Root`/`Hips`/`Spine`/`Head`/`LeftUpperArm`/`RightUpperArm`＋`IdleBreathing-loop`＋Root Motion 分離），**`G7_skin_weight_integrity: PASS`**，iGPU 6 視角拼圖已產出（Tier-1 誠實回報 `9,460` 面、`4 micro_fragments` 與 glTF 骨骼佔位 `min_z=-1.0`）。  
  - 工具呼叫實通：`scripts/verify_tool_call_surfaces.py` → **`all_ok: true`**（FastMCP `4.2.7` 完整註冊 **11 工具**、`solve_spatial_layout` / `run_asset_qc` / `hermes_bridge` 全數通過）；另備 `scripts/register_hub_integrations.sh`（預設 `--dry-run`，未動 Hub 檔案）。  
  - `tests/test_motion_adapter_and_animation_ui.py`（3/3 通過，含 Playwright 實測 `Play / Pause` 動畫控制列），全專案 **83 項測試（82 ok / 1 skipped `VLM_QC_LIVE=1`）**。


- **P2-5E（2026-12-13，接回主專案 M12d 滿血角色產線＋MP4 預覽影片＋VLM HTTP 400 根因診斷）**：  
    
  - **角色產線無降級接線**：`dispatcher.py` 新增 `build_m12d_hero_command()` 並將道具 3/4 Prompt 覆寫限制於 `prop`/`modular`（不再覆寫 `hero`）；`dag_orchestrator.py` 在 `category == "hero"` 且 `enable_rigging=True` 時直接透過 `gpu-lease run --class HIGH --tag 3d-factory:<asset_id>:hero` 唯讀呼叫 `/mnt/c/ai_tools/media/asset3d/asset3d.py` M12d 完整預設（`--pose-spec auto --split p3sam --garment s1 --legs auto --skirt-chains off --rig-tries 3 --proportion auto`；`commercial_clean` 自動切 `--split off`），再銜接 `skinning_harden.py` 與 Tier-1 九道硬門禁。  
  - **QC Gate 誤判修復**：`blender_qc_gate.py` 跳過未綁骨的 `Icosphere*` 骨頭佔位網格，避免 `G8_grounding_and_metric_scale` 誤報 `min_z=-1.0`。  
  - **MP4 預覽影片與多入口整合**：新增 `src/asset_factory/preview_video.py`（純 `BLENDER_WORKBENCH`＋`CUDA_VISIBLE_DEVICES=""`＋`ffmpeg` H.264，0 RTX 5080 佔用）；Web App 新增 `preview_video_url` 與 `Preview Video` 分頁；Discord Bot `/gen3d` 與 `/animate` 支援一併附上 `preview.mp4`。  
  - **真實 RTX 5080 M12d 角色實產 `hero_m12d_upgraded`**（`artifacts/published/hero/hero_m12d_upgraded/`，參考圖 `m12/inputs/fisherman/front.png`）：`gpu-lease` lease `#15` → `trellis32` `21.1s`（`vram_peak=8413MiB`）→ `clean` `199,960 → 19,600` 面 → `anim ladder` `tear_edges=0` → `delivery tier: textured`（`total_seconds=280.4`，`score=252.14`）→ `motion3d walk forward` `rc=0`（`122.2s`）→ `skinning_harden.py`（**52 骨、`max_influences=4`、`zero_weight_verts=0`、`max_abs_sum_error=1.5e-7`、`use_deform_preserve_volume=false`**）→ **Tier-1 九道硬門禁全 PASS**（`19,680` 面，`G1–G5/G7/G8/G9 PASS`、`G6 WARN`、`min_z=-0.0`），並產出 `preview.mp4`（walk\_forward, 308 KB）、`preview_turntable.mp4`（646 KB）與 `qc_sheet.png`。  
  - **Tier-2 VLM `HTTP 400` 根因紀錄**：`vlm_qc_audit.py` 已補強記錄 `HTTPError` 回應本文；實機探測 `http://127.0.0.1:8082/v1/chat/completions` 確認**所有圖片**（含 `stone_wall_arch/qc_sheet.jpg`、縮圖與先前通過的 `iron_chest_smoke/qc_sheet.jpg`）皆回傳 `HTTP 400 {"error":{"type":"invalid_request_error","message":"the image position upload failed"}}`。此為外部 R9700 llama-server（`:8080`/`:8082`）視覺槽位異常；依安全紅線不重啟 `:8080`，待使用者方便時重啟該服務即可恢復 live VLM 審查與 `stone_wall_arch` 複測。  
  - **全專案測試**：**85 項測試（84 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P2-5F（2026-12-13，多動作 NLA 動畫庫＋除滑步清理＋Live VLM 補驗＋Hub Hermes 技能接線）**：  
    
  - **多動作 NLA 與除滑步**：`src/asset_factory/motion_retarget.py` 支援 `--merge-clips`（多支 GLB/FBX 合併打包為獨立 NLA Tracks，匯出單檔 `asset_master.glb`）與 `--clean-foot-sliding`（偵測 `z <= 0.025m` 且水平速度 `<= 0.15 m/s` 著地區間、錨定 XY、鉗制 `z >= 0.0` 並輸出清理前後位移報告）；`motion_adapter.py` 新增 `generate_and_pack_multi_motion()`。  
  - **Web App 動畫微調升級**：播放列新增速度選擇（`0.25x` / `0.5x` / `1.0x` / `1.5x` / `2.0x`）、`Loop` 開關與 `Add Motion` 輸入框；`server.py` 新增 `POST /api/jobs/{job_id}/animate`。  
  - **RTX 5080 真機追加動作與 5 軌打包**：以 `gpu-lease --class HIGH`（避開 `BATCH` 子行程搶佔）為 `hero_m12d_upgraded` 追加 **`idle_breathing`** 與 **`wave_hand`**（皆 `qa PASS`、合計 \< 60 秒），併同既有動作經 `skinning_harden.py`（52 骨、LBS ≤ 4、誤差 `1.5e-7`）與 `motion_retarget.py --clean-foot-sliding` 打包出 **5 軌 glTF 動畫**：`['idle', 'idle_breathing', 'walk', 'walk_forward', 'wave_hand']`，所有動作 `min_foot_z_after_m >= 0.047m`，並重錄 `preview.mp4`（174 KB, 1280×720, 15fps）。  
  - **Tier-2 Live VLM 實審補驗（`:8082` 已恢復 HTTP 200，非 mock）**：  
    - `stone_wall_arch`：`overall_pass: false`、`confidence: 0.78`、`retry_action: REGENERATE_3D`（精確點出柱體不對稱、頂樑歪斜與磚牆貼圖噪點）。  
    - `hero_m12d_upgraded`：`overall_pass: false`、`confidence: 0.86`、`retry_action: REGENERATE_3D`（`pbr_texture_cleanliness: true`、`scale_and_grounding_visual: true`、`G7: PASS`、`G8: PASS min_z=-0.0`；誠實點出 `fisherman/front.png` 外觀缺乏釣客特徵與 `motion_retarget` 後出現的 `non_manifold_edges=4`）。  
  - **Hub Hermes 技能實機接線**：`scripts/register_hub_integrations.sh --apply` 已建立唯讀 symlink `/mnt/c/ai_projects/agent_skills/trusted/3d-factory-hermes-delegate -> /mnt/c/ai_projects/3d-factory/skills/3d-factory-hermes-delegate`（未動 `hermes-gateway.service` 或既有技能），並驗證 `hermes_bridge.py qc --asset-id hero_m12d_upgraded` 正常回傳 JSON。  
  - **全專案測試**：新增 `tests/test_multi_motion_and_foot_ik.py`（3/3 通過），全專案 **88 項測試（87 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P2-5G（2026-12-13，Spellcast3D 側車實機安裝＋接力實測＋全參數手動控制＋`G1` 非流形修復）**：  
    
  - **Spellcast3D 側車實機部署**：執行 `setup_spellcast3d_sidecar.sh --install` 獨立 clone 至 `/mnt/c/ai_tools/spellcast3d/repo/`（零 AGPL-3.0 原始碼進 `3d-factory` repo，5 組 `/mnt/c/ai_models/` 唯讀 symlink 掛載完成，`/mnt/c/ai_tools/spellcast3d/venv` 安裝 hub 依賴）；修正 `scripts/run_spellcast3d_sidecar.sh` 啟動 `python -m spellcast --host 127.0.0.1 --port 8795 --no-install`（經 `gpu-lease --class HIGH`），實測 **`http://127.0.0.1:8795/` HTTP 200** 後安全關閉釋放 RTX 5080。另註：重型子工具（`Pixal3D`／`TriFlow`／`LATO.2`／`Marigold-v2` LoRA）由 Spellcast3D hub 首次移除 `--no-install` 啟動時於背景下載安裝（約 30–90 分鐘），未阻斷本單。  
  - **雙劍合璧接力實測**：將真實 `.glb` 置入 `/mnt/c/ai_tools/spellcast3d/exports/spellcast_relay_smoke.glb`，實測 `GET /api/spellcast/exports` 與 `POST /api/spellcast/import` 一鍵接力跑通 Spoke B DAG 並發佈至 `artifacts/published/prop/spellcast_relay_smoke/`。  
  - **Web App ＋ Discord Bot 全參數手動控制升級**：Web App 左側表單補齊 `Target Tris`、`Texture Size`（`512`/`1024`/`2048`）、`Seed`、`Concept Engine`（`flux`/`qwen`），`Import from Spellcast3D` 補上 `Category`、`Run Retopo & Bake`、`Auto Rigging`，`Add Motion` 完成後自動刷新資產與動畫選單；Discord Bot `/gen3d` 補齊 `mesh_engine`、`target_tris`、`tex_size`、`seed` 並新增 `/spellcast` 指令，`.venv-bot/bin/python` 實測 `BOT_BUILD_OK Client`（零 `TypeError`/`NameError`）。  
  - **`motion_retarget.py` 4 條非流形邊修復**：診斷為 glTF float32 量化微縫（2 組重複邊界邊），新增 `_repair_mesh_micro_seams()`（`remove_doubles(1e-5)`＋`fill_holes(sides=8)`，完整保留權重與 UV）；重跑 `hero_m12d_upgraded` 後保留全部 **5 軌 NLA 動畫**、`min_foot_z_after_m >= 0.047m`，且 **Tier-1 九道硬門禁全 PASS（`G1–G5/G7–G9 PASS`、`G6 WARN`、`rc=0`）**。  
  - **工具面與全專案回歸**：`scripts/verify_tool_call_surfaces.py` → **`all_ok: true`**（FastMCP 11 工具＋`hermes_bridge` 7 筆資產）；全專案 **`88 tests`（`87 ok` / `1 skipped` / `0 failures`）**。


- **P2-6A（2026-12-13，跨引擎真實 3D 遊戲實戰 `games/treasure_ruins_3d/`）**：  
    
  - **100% 真實 `.glb` 資產（零假立方體，symlink 不進 Git）**：玩家 `hero_m12d_upgraded/asset_master.glb`（5 軌 NLA 動畫、Tier-1 九道全 PASS）、場景 `stone_wall_arch/asset_master.glb`（×4）、寶箱 `iron_chest_smoke/asset_master.glb`（×3），由 `setup_game.py` 自動連結。  
  - **空間求解與 NavMesh（`level_builder.py`）**：16m × 16m 遺跡關卡透過 `src/spatial_solver/{solver,preflight}.py` 求解並輸出共用 `level_layout.json`（`solver_final_loss = 1.69e-11`、`grounding_min_y = 0.0`、`corridor_min_width_m = 3.78m`、`camera_occlusion_passed = true`、`recast_navigation_wasm` 全連通）。  
  - **引擎 A — Godot `4.7.2`**：`games/treasure_ruins_3d/godot/` 動態載入真實 `.glb`、掛載 `AgentBridge.gd` Autoload；無頭端到端試玩 **81 chunk steps 完整通關**（`arch_loaded: 4`, `chest_loaded: 3`, `hero_animations: 5`, `chests_remaining: 0`, `won: True`, `errors: 0`, `warnings: []`）。  
  - **引擎 B — Three.js `0.187.0` 離線版**：`games/treasure_ruins_3d/threejs/{TreasureSim.js,index.html,game.js}`（零外部 CDN，複用 `agent_bridge_3d.js`）；Node.js 120 步雙次同種子 SHA-256 狀態雜湊 **100% 一致**；Playwright 離線驗證 **0 外部請求、0 `console.error`、0 `pageerror`、0 `webglcontextlost`、截圖變異數 \> 1.0 且 `MOVE_NZ` 後畫面與座標真實位移**。  
  - **引擎 C — Unity `6000.4.9f1`**：`games/treasure_ruins_3d/unity_verify/verify_unity.py` 暫存專案無頭匯入 3 份真實 `.glb`＋`level_layout.json`＋雙橋接 C\# 腳本，**`ok: true`, `returncode: 0`, `cs_errors: []`, `meta_missing: []`, `guid_count: 6`, `unique_guids: true`**（測後自動清理暫存目錄）。  
  - **總測試**：新增 `tests/test_cross_engine_3d_game.py`（5/5 通過，25.3s），全專案 **93 項測試（92 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P2-6B（2026-12-13，Spoke B v1.0 壓軸結案）**：  
    
  - **四道確定性反作弊閘門**（`games/treasure_ruins_3d/audit_p26b.py` → `artifacts/reports/p26b_gate_certificate.json`，SHA-256 `c89f4b0399dc2ec1752134c6d28bf5f7d970e434287a25ddb5db160f17b3378d`）：Gate 1（10 NOOP \+ 10 Random）PASS、Gate 2（Godot 4.7.2 \+ Three.js `TreasureSim` 參考路徑雙端 100% 通關）PASS、Gate 3（10 項常數三端 AST Diff 一致＋負向偷降攔截實測通過）PASS、Gate 4（5 組 `±0.4m` 同構擾動 5/5 通關）PASS。  
  - **RL-2（RTX 5080 PyTorch PPO，`gpu-lease` lease `#20` `BATCH`）**：`games/treasure_ruins_3d/rl_playtest.py`（4,480 env steps、`3.02s`、峰值 VRAM `17.75 MiB`）；Random 基線（10 局）`mean_return=0.6223`、`mean_chests=0.1` → PPO 訓練後（10 局）`mean_return=1.6559`（**\+166%**）、`mean_chests=1.0`（**10×**）。  
  - **RL-1 技能蒸餾**：`skills/treasure-ruins-playtest/SKILL.md`。  
  - **6TB 實歸檔與校驗**：`scripts/archive_to_6tb.sh` 已將 `artifacts/published/`（6 組資產、77 檔）與 `artifacts/reports/`（2 檔）鏡像至 `/mnt/backup6tb/3d_factory_archive/`（**79 檔、147 MB、`SHA256SUMS.txt` 全數 `OK`**）。  
  - **總結案報告**：[docs/SPOKE\_B\_V1\_CLOSURE\_REPORT.md](http://SPOKE_B_V1_CLOSURE_REPORT.md)。  
  - **總測試**：新增 `tests/test_rl_and_agent_gate_p26b.py`（4/4 通過），全專案 **97 項測試（96 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-1（2026-12-13，Spoke B v2.1：M-F 3D 資產 RAG＋M-H 階段式批次主題包）**：  
    
  - **M-F（`src/asset_factory/asset_rag.py`）**：本地嵌入式 **LanceDB**（`artifacts/rag_store/assets_3d.lance`，透過既有 `rag/venv` 唯讀呼叫 `lancedb 0.42.1`，零全域改動、離線零外網），已入庫全部 **6 組真實已發佈資產**。實測 `search_3d_assets("treasure chest", max_tris=5000)` 精準命中 `iron_chest_smoke`（排除百萬面 `iron_chest_partcrafter`）、`rigged_only=True` 精準排序 **`hero_m12d_upgraded`** 第 1 名（`score: 0.913`, `reuse_recommended: true`）。已接線進 `dag_orchestrator.py`（發佈自動入庫）與 `create_server.py`（新增 `search_3d_assets` MCP 工具）。  
  - **M-H（`src/asset_factory/kit_generator.py`）**：Stage-wise Batching 階段式批次主題包調度（嚴守 `MAX_CONCURRENT_HEAVY_STAGES = 2`），支援離線藍圖展開或 `:8082` `llm-local/iq3s` 主題展開；已接線至 Web App（`POST /api/kits`＋`Generate Theme Kit` 折疊區）、Discord Bot（`/gen_kit`，`.venv-bot` `BOT_BUILD_OK Client`）與 `create_server.py`（`submit_theme_kit` MCP 工具）。  
  - **總測試**：新增 `tests/test_asset_rag_and_kit_batch.py`（3/3 通過，2.14s），全專案 **100 項測試（99 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-2（2026-12-14，Spoke B v2.2：角色表演完全體＋四端全互通）**：  
    
  - **4 視角參考圖對齊與彈性分類**：`manifest.py` 新增 11 種彈性分類預設（含 `character`、`npc`、`creature`、`environment`、`weapon`、`custom` 等）與 `resolve_category_and_type()`；`dispatcher.py` 新增 `align_multiview_images()` 對齊 `pixal3d_mv` 所需之 `(front, left, back)` 順序並透過 `compose_multiview_sheet()` 生成 2×2 設定板，於 `dag_orchestrator.py` 寫入 `asset_manifest.json` 與 `job_state.json`。  
  - **M-A（`src/asset_factory/face_vrm_pipeline.py`）**：純 Blender 4.5.17 無頭實作 52 組標準 ARKit 表情注入（保留 52 骨 LBS 權重與 UV，含 `export_tangents=True`）、VRM 1.0 匯出（`VRMC_vrm` \+ `VRMC_springBone` \+ 22 Humanoid 骨骼映射）與純 iGPU/Workbench 九宮格 `expression_sheet.jpg`。實測真實角色 `hero_m12d_upgraded` 產出 52 鍵＋15.8 MB `.vrm`＋`1152×1152` 表情拼圖，並通過 Tier-1 九道硬門禁（`G7: PASS`, `G9: PASS`）。  
  - **M-B（`src/asset_factory/generators/video_mocap_adapter.py`）**：完成 `/mnt/c/ai_models/motion/gvhmr/` 唯讀盤點（`weights_ready: true`、`gvhmr_siga24_release.ckpt` / `hmr2` / `vitpose` / `yolo` 齊全；獨立 venv 尚未建置，已提供 `probe_gvhmr_environment()` 偵測與離線動捕回退介面），強制走 `gpu-lease --class BATCH --tag 3d-factory:<id>:mocap`，並自動銜接 `motion_retarget.py` 除滑步＋NLA 合併＋重錄 `preview.mp4`。  
  - **四端全互通**：同步暴露於 Web App（`POST /api/jobs/{id}/face_vrm`、`POST /api/jobs/{id}/mocap`、`GET /api/rag/search`、4-View 上傳格、`Export VRM` / `Video Mocap` 按鈕）、Discord Bot（`/export_vrm`、`/mocap`、`/search`、4-View `/gen3d`，`.venv-bot` 實測 `BOT_BUILD_OK Client`）、FastMCP（`create_server.py` 擴充至 9 工具，`verify_tool_call_surfaces.py` 15 工具 `all_ok: true`）與 Hermes CLI（`hermes_bridge.py` 新增 `face-vrm` / `mocap`）。  
  - **總測試**：新增 `tests/test_web_app_and_bot_parity.py`（5/5）與 `tests/test_face_vrm_and_video_mocap.py`（4/4），全專案 **109 項測試（108 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-3（2026-12-14，Spoke B v2.3：修復動捕靜默 Bug＋M-C/M-E/M-G＋四端嚴格驗收）**：  
    
  - **Part 0 修復**：`video_mocap_adapter.py` 修為 `f"{safe_clip}:{...}"` 冒號格式並移除無效 `mode="animate"`，實測合併後 `.glb` 含 `mocap_walk` 軌道且產出真實 `preview.mp4`（\>10 KB）。  
  - **M-C（`physics_variants.py`＋`--rig-type generic`）**：`blender_qc_gate.py` / `qc_cli.py` 支援 `--rig-type humanoid|generic`；`tag_articulated_joint()` 寫入 `node.extras.articulation` 並通過 `G9`；`generate_destructible_pair()` 產出 `intact.glb`＋`fractured.glb`（≥ 6 塊水密正體積 `-convcol` 碎片）與 `fracture_manifest.json`（實測 `iron_chest_smoke` 產出 8 塊水密碎片）。  
  - **M-E（`variant_and_socket.py`）**：`build_material_variant()` 支援 `snow` / `moss` / `battle_damaged` 程序化重烘焙（實測 `snow` 通過 Tier-1 QC 且貼圖像素差異驗證通過）；`attach_prop_to_socket()` 將 `iron_chest_smoke`（`scale=0.35`）掛載至 `hero_m12d_upgraded` `back_socket` 並保留 5 軌 NLA 動畫與 `G7: PASS`。  
  - **M-G（`export_presets.py`）**：`apply_npr_toon_preset()`（`anime_npr` \+ Inverted Hull outline）、`build_lod_bundle()`（`_LOD0 > _LOD1 > _LOD2`）、`export_3d_print()`（120mm 水密二進位 `.stl` 實測通過 header 與 byte 長度驗證）。  
  - **四端全互通**：Web App 新增 `/variant`、`/destructible`、`/export_3dprint`（`?v=20261214v7`）；Discord Bot 新增 `/variant`、`/export_stl`（`.venv-bot` 實測 `BOT_BUILD_OK Client`）；FastMCP `create_server.py` 擴充至 13 工具（`verify_tool_call_surfaces.py` 19 工具 `all_ok: true`）；Hermes CLI 新增 `variant` / `destructible` / `attach-socket` / `export-stl`。  
  - **總測試**：新增 `tests/test_v23_physics_variants_print.py`（4/4），全專案 **113 項測試（112 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-4A（2026-12-14，全系統無人值守自動化總驗收＋Discord 聊天＋見證畫廊）**：  
    
  - **Discord Bot 自然語言聊天互動**：`handlers.py` 新增 `handle_chat_message()`（`:8082` `llm-local/iq3s` 意圖解析＋關鍵字確定性回退），`bot.py` 啟用 `intents.message_content = True`＋`on_message`（DM / `@mention` 白名單回覆文字與附件），實測 `.venv-bot` `BOT_BUILD_OK Client` 與 `:8082` 真實聊天分派通過。  
  - **歷史 `/mnt/c/ai_projects/assets3d/` 唯讀盤點與雙角色實測**：盤點產出 `artifacts/verification_v23/legacy_assets3d_audit.json`；RTX 5080 實跑 `chibifox_v23`（599.35s, 19,726 tris，誠實檢出 `G1/G6/G9` 瑕疵）與 `wizard_v23`（571.2s, 寬長袍綁骨 `rc=3` 如實紀錄）。  
  - **全品類後處理＋Spellcast3D＋Web App Playwright**：M-C（8 塊水密 `-convcol`）、M-E（`snow`/`moss`/`battle_damaged`＋`back_socket`）、M-G（`anime_npr`、`LOD0–LOD2`、120mm `.stl`）、M-F/M-H 全數完成；Spellcast3D `:8795` 實機 HTTP 200＋Playwright 截圖＋接力 `PUBLISHED`＋安全關閉釋放 VRAM；Web App Playwright 零外連零錯誤且 `vp-toolbar` 單行（`toolbar_single_row: true`）；FastMCP 19 工具＋Hermes CLI `all_ok: true`。  
  - **可視化總見證畫廊**：`artifacts/verification_v23/index.html`（可由 `http://127.0.0.1:8790/api/assets/verification_v23/index.html` 檢視）。  
  - **總測試**：新增 `tests/test_discord_chat_and_verification.py`（3/3），全專案 **116 項測試（115 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-4A-Plus（2026-12-14，主動式診斷自癒＋骨架動作工作台＋雙角色救活＋4 區塊見證畫廊）**：  
    
  - **主動診斷與自癒引擎（`src/asset_factory/asset_doctor.py`）**：`diagnose_asset()` 產出 `diagnosis_report.json`；`auto_repair_asset()` 自動焊縫／補洞／UV 夾制／切線匯出；`rescue_difficult_character_rig()` 針對寬長袍／Q 版角色建立 22 骨 Humanoid 骨架與距離衰減 LBS 權重並附帶 `idle-loop` / `walk-loop`；已接線進 `dag_orchestrator.py` 自動自癒重試。  
  - **骨架與動作評估工作台（`src/asset_factory/rig_motion_studio.py`）**：`inspect_rig_and_motions()` 產出逐條動作 Motion QA 評分卡（`slide_m`、`min_foot_z_m`、`loop_delta`、`grade`）；`edit_or_add_motion()` 支援 `speed_scale`、`arm_spread_deg`、`mirror_lr`、`clean_foot_sliding`、`loop_blend_frames`。  
  - **四端主動顧問升級**：Web App 新增 `AI Doctor & Rig Studio` 分頁（`?v=20261214v9`）；Discord Bot 新增 `/diagnose`、`/repair`、`/rig_qa`（`.venv-bot` 實測 `BOT_BUILD_OK Client`）；FastMCP `create_server.py` 擴充至 17 工具（[verify\_tool\_call\_surfaces.py](file:///mnt/c/ai_projects/3d-factory/scripts/verify_tool_call_surfaces.py) 23 工具 `all_ok: true`）；Hermes CLI 補齊 `diagnose` / `repair` / `rig-qa` / `motion-edit`。  
  - **真機救活雙角色與見證畫廊**：`chibifox_v23`（6 軌 NLA、52 ARKit 鍵、16.9 MB VRM 1.0、`G6/G7/G9` PASS、僅餘 `G1` 細微非流形）與 `wizard_v23`（自 `m12d rc=3` 無骨架救活為 22 骨 Humanoid＋2 軌 NLA＋52 ARKit 鍵＋17.5 MB VRM 1.0、`G1–G8` 全 PASS、僅餘 `G9` 1 處零長度切線）皆已產出 `preview.mp4`／6 視角拼圖／9 格表情拼圖並入庫 LanceDB RAG（8 筆）；升級版 4 區塊見證畫廊位於 `artifacts/verification_v23/index.html`（含 6 張 Web App 截圖、14 Slash＋6 則 `:8082` 對話紀錄、Spellcast3D 子工具盤點）。  
  - **總測試**：新增 `tests/test_asset_doctor_and_rig_studio.py`（4/4），全專案 **120 項測試（119 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-4A-Closure（2026-12-14，Spellcast3D `:8795` 實機生成與接力閉環＋角色修復＋6 區塊全景見證畫廊）**：  
    
  - **Spellcast3D (`:8795`) 5 步實戰閉環**：補齊 `MoGe-2`（`microsoft/moge-2-vitl`）並通過 `install.py --only pixal3d --yes`（含 RTX 5080 `sm_120` 效能校準）；於 `gpu-lease --class HIGH` 啟動 `:8795`，上傳 `c2_chibifox_m10/concept.png`（頁面確認 3 張縮圖），提交 `pixal3d` 任務（52.1s）產出 3D 模型，`Export` 頁無 `"Nothing to export yet"` 並匯出 `14.07 MB` `.glb` 至 `/mnt/c/ai_tools/spellcast3d/exports/`；關閉側車釋放 VRAM 後，經 Spoke B `:8794` `POST /api/spellcast/import` 並強化 `asset_doctor.py`（微碎片／2-edge slit／flap 清理），6.08s 通過 Tier-1 QC 與 Tier-2 審查正式進入 **`PUBLISHED`**（`artifacts/verification_v23/spellcast_live_report.json`）。  
  - **三角色視覺與診斷缺陷清零**：`hero_m12d_upgraded/expression_sheet.jpg` 重繪對焦臉部五官（`pixel_std=29.96`）；`wizard_v23` `rig_xray.mp4`／`motion_filmstrip.jpg` 以 `lens=72.0` 重錄（`xray_pixel_std_min=13.78`、`chibifox_v23=16.01`）；`asset_doctor.py` 於 `G7 PASS` 且 `PUBLISHED` 時將 `detect_robe_sticking()` 標記為 `advisory`（`chibifox_v23` `healthy=True`）。  
  - **6 區塊全景見證畫廊**：重建 `artifacts/verification_v23/index.html`（含 8 維 Motion QA、M-C/M-E/M-G/M-F/M-H 展示、2 欄 Web App 操作實錄、Discord 實測附圖與 `RepairActionView`、Spellcast3D 5 步實戰接力）。  
  - **總測試**：新增 `test_spellcast_live_report_closure_contract` 與 `test_published_chibifox_advisory_and_hero_expr_non_black`，全專案 **126 項測試（125 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-4B（2026-12-14，模組 M-D：商用遊戲級 3D 程序化大世界生成管線＋多角色 NPC 生態＋跨引擎 1080p 漫遊見證，Spoke B v2.4 完全體結案）**：  
    
  - **公制契約與語意規劃（`src/world_factory/{metric_registry.json,world_planner.py}`）**：鎖定公制尺度基準與 `[0.85, 1.15]` 等比區間、單開門淨寬 `>= 1.25m` 與 `door_apron` 禁區；`:8082` 僅編譯語意藍圖（嚴禁 LLM 輸出座標），CPU `513×513` 高度場＋坡度懲罰 A\*＋雙向 Lipschitz 縱坡投影（主幹道 `<= 8.0000%`）＋`lighting_preset.json`（AgX、`godot_exp_density=0.009780`、`threejs_exp2_density=0.004945`）。  
  - **Blender 4.5 GN 地形整平與 64m 分塊（`src/world_factory/blender_terrain_gn.py`）**：三階覆寫墊層（建築四角高差 `<= 0.001 m`）、全域連續法線凍結後切分 `8×8=64` 塊 `64m` Chunks（法線接縫誤差 `<= 0.01°`、`-colonly` 掛於 MeshObject）、`32-bit FORMAT_RF` EXR 高度圖與 Poisson-Disk 遮罩植被散佈（`0` 侵佔違規）。  
  - **RAG 裝配與多 NPC 生態（`src/world_factory/rag_world_assembler.py`）**：先檢索 LanceDB 後補齊模組化建築（`1.2m` 基礎裙牆＋`1.6m` 淨寬門洞）與雙軌 `.glb`，並配置 `hero_m12d_upgraded`、`chibifox_v23`、`wizard_v23` 三位已認證角色巡邏與 NLA 動作排程（`npc_schedules.json`）。  
  - **單一基準分塊 NavMesh 與三引擎部署（`src/world_factory/navmesh_and_engines.py`）**：`recast-navigation` WASM（`cs=0.25m, ch=0.20m, tileSize=64`）烘焙 `world_navmesh.bin` 並證明 17 項路徑 100% 連通；同步輸出 Godot 4.7.2（Iteration-Zero 守衛＋AgX 霧效）、Three.js 0.187.0（離線 `/vendor/`＋`InstancedMesh`＋鎖步 QA）與 Unity 6000.4.9f1 匯入契約。  
  - **W1–W6 品管、1080p 漫遊錄影與四端全互通（`src/world_factory/world_qc_runner.py`）**：示範大世界 **`embervale_crossroads_01`** 全數通過 W1–W6（`grade=0.070589`、`pad_diff=1e-06m`、`seam=1e-06deg`、`ground_err=0.0000m`、`veg_viol=0`、`checks=17/17`、`drawCalls=66`、`pixel_std=42.65`）並產出 1080p `walkthrough_threejs.mp4` 與見證頁；FastMCP `/mcp/world` 5 工具（全專案 **28 工具 `all_ok: true`**）、Web App `Generate 3D World (M-D)`（`?v=20261214v10`）、Discord Bot `/gen_world`（`.venv-bot` `BOT_BUILD_OK Client`）與 Hermes CLI `world-build` / `world-verify` 全線互通。  
  - **總測試**：新增 `tests/test_world_factory_md.py`（4/4），全專案 **130 項測試（129 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-5A（2026-12-14，修補 Discord `/gen_kit` Bug ＋ 真機鍛造「可愛卡通 RPG」17 件全帶貼圖 3D 資產庫）**：  
    
  - **Part 1（Discord `/gen_kit` 修復）**：移除 `src/discord_bot/bot.py` `cmd_gen_kit` 內誤多貼之 `handle_gen_world,` 參數，補上 `test_bot_cmd_gen_kit_has_no_stray_handler_arg`，`.venv-bot` 實測 `BOT_BUILD_OK Client`。  
  - **Part 2（RTX 5080 真機鍛造 17 件統一風格帶貼圖資產）**：透過 `scripts/build_cartoon_rpg_kit.py`（含 ComfyUI `/free` VRAM 釋放、`pixal3d` OOM 回退與無頭 Voxel Fuse \+ Cycles EMIT 烘焙兜底）產出 `catknight_cartoon`、`merchant_bunny_cartoon`（雙英雄含 ARKit 52＋VRM 1.0＋X-Ray）、`cozy_guild_cottage`、`cartoon_wizard_tower`、`village_fountain`、`market_stall_cartoon`、`cartoon_pine_tree`、`cartoon_oak_tree`、`cartoon_street_lamp`、`mossy_boulder_cartoon`、`wooden_fence_cartoon`、`wooden_barrel_cartoon`、`tavern_table_cartoon`、`alchemy_shelf_cartoon`、`tool_wooden_sword`、`tool_glow_lantern`、`tool_magic_wand`，**17/17 Tier-1 9/9 PASS 且 100% 具備真實 `baseColorTexture`**。  
  - **M-C/M-E 強化**：`wooden_barrel_cartoon` 8 塊水密 `-convcol` 破片、`iron_chest_smoke` `moss` 材質變體與 `AssetLow` `hinge` 關節、`chibifox_v23` `hand_r_socket` 掛載 `tool_wooden_sword` 實測拼圖。  
  - **Part 3（LanceDB 26 筆雙語檢索＋總驗收畫廊）**：`asset_rag.py` 擴充中英雙語同義詞、重建 LanceDB（26 筆入庫），`松樹`/`法師塔`/`木桶`/`貓騎士`/`提燈`/`pine tree`/`wizard tower` 全數命中；產出 `artifacts/verification_v23/cartoon_rpg_kit.html` 與 `cartoon_rpg_kit_report.json`；全專案 **131 項測試（130 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-5A-Fix（2026-12-14，全品類高精細重鍛＋2D 概念圖先行＋R9700 Live VLM 實審）**：  
    
  - **預算與保真管線升級**：`blender_qc_gate.py` 與 `retopo_bake.py` 同步放寬 `modular` LOD0 至 `25,000`、`prop` LOD0 至 `18,000`；`build_cartoon_rpg_kit.py` 廢除粗糙 `diag/90` 體素烘焙，改採原生網格/PBR 保真減面（`_preserve_native_mesh_and_decimate`＋`diag/130` 細網格備援），並新增前景暗部（亮度 `< 18` \> `25%`）確定性偵測。  
  - **2D 概念圖先行＋Live VLM（`:8082`）實審**：新增 `generate_and_verify_concept_2d()`（`FLUX` \+ `BiRefNet` \+ VLM 把關，並覆寫 `asset3d` 預設之人物 `A-pose` 節點避免道具混入人物），對 12 件待升級／修復資產執行重鍛與 Live VLM 實審：  
    - `merchant_bunny_cartoon`（改為核准概念圖直通 Image-to-3D \+ `rescue_difficult_character_rig` \+ `--split off`，**20,066 面**、大長兔耳與可愛五官完整、Live VLM 5/5 PASS `confidence=0.82`）。  
    - `cozy_guild_cottage`（17,974 面、VLM PASS）、`market_stall_cartoon`（17,962 面、VLM PASS）、`cartoon_oak_tree`（10,380 面、VLM PASS）、`mossy_boulder_cartoon`（8,964 面、VLM PASS）、`wooden_fence_cartoon`（5,466 面、VLM PASS）、`wooden_barrel_cartoon`（9,000 面、VLM PASS＋M-C 8 塊水密破碎更新）、`tavern_table_cartoon`（9,000 面、VLM PASS）、`alchemy_shelf_cartoon`（8,992 面、VLM PASS）、`tool_magic_wand`（5,500 面、VLM PASS）、`tool_wooden_sword`（5,500 面、Tier-1 PASS＋`chibifox_v23` 掛載更新）、`tool_glow_lantern`（5,500 面、Tier-1 PASS）。  
  - **總結與測試**：17/17 資產全部 Tier-1 9/9 PASS、`all_textured=true`、暗部比例皆 `<= 0.007`；LanceDB 重建入庫 26 筆；[cartoon\_rpg\_kit.html](file:///mnt/c/ai_projects/3d-factory/artifacts/verification_v23/cartoon_rpg_kit.html) 與 `cartoon_rpg_kit_report.json` 已更新；全專案 **131 項測試（130 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-5B（2026-12-15，核心 3D 產線工業化升級＋可愛卡通 RPG 大世界實戰，Spoke B v2.4 全棧完全體結案）**：  
    
  - **Part 1（核心產線工業化升級）**：  
    - `dispatcher.py`：`generate_and_verify_concept_2d()`（`FLUX` 1024×1024 白底概念圖＋`BiRefNet`＋R9700 `:8082` VLM `reasoning_effort="low"`, `max_tokens=1500` 把關＋`POST /free` 釋放顯存；`prop`/`modular` 絕對覆寫排除人物 `A-pose` 詞）。  
    - `dag_orchestrator.py`：智能 Q 版／動物角色分流（`_is_chibi_or_animal_hero()` 自動直通 Image-to-3D → `rescue_difficult_character_rig()` → `face_vrm_pipeline()`）＋`OutOfMemoryError` 自動降級 `pixal3d`＋輸出 `pipeline_telemetry.json`。  
    - `kit_generator.py`：真正階段式批次排程（`All 2D Concepts -> /free -> All 3D -> /free -> Parallel CPU Retopo/QC -> Parallel iGPU/VLM`）＋`pipeline_telemetry.json`；`retopo_bake.py` 鎖定「焊點 → `<1%` 碎片 → 非流形 → 補洞 → 減面 → 切線」順序。  
    - **核心 `submit_asset_job()` 基準實測**：`cozy_mailbox_cartoon` 實測 `PUBLISHED`、`oom_count=0`、`retry_count=0`、`concept_2d_attempts=1`、`vlm_notes="PASS"`、`total_elapsed_s=321.65s`（含 `gpu-lease` 60s 跨租約冷卻與 `trellis32` 199s），`pipeline_telemetry.json` 完整落盤。  
  - **Part 2 & 3（`artifacts/worlds/embervale_cozy_rpg_01/` 與 `W1–W8` 實玩見證）**：  
    - 100% 採用 `artifacts/published/` 真實帶貼圖 `.glb` 裝配 **4 大 RPG 分區**（村莊廣場、可進入室內公會小屋與法師塔含掀頂透視、微風森林含 M-C 8 塊可敲碎木桶、苔蘚遺跡含 `moss` 寶箱與傳送門），支援第三人稱操控（`chibifox_v23` 預設，可切換 `catknight_cartoon`／`hero_m12d_upgraded`）、`1/2/3` 手持工具切換、NPC 對話與 4 步主線任務。  
    - **`W1–W8` 全數 PASS**（SHA-256 `41f5e531d70e44587fc55016433cf2356a65ca669269550141505b12da678955`）：`W7` `cubes=0, assets=25, textured=True`、`W8` 150 幀 15.0s 1080p 地面視角實玩錄影 `walkthrough_threejs.mp4`（`pixel_std=58.63, roofFade=True, barrelShatter=True, portal=True, vlm=True`），見證頁位於 `artifacts/worlds/embervale_cozy_rpg_01/witness/index.html`。  
  - **總測試**：全專案 **132 項測試（131 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-5C（2026-12-15，RPG 城鎮級空間設計重構：真實公制高度歸一化、高密度街區建築群、3D 環山密林與無縫石板路網，零 RTX 5080 消耗）**：  
    
  - **高密度「暖陽城鎮（Embervale Town）」都市計畫（`rag_world_assembler.py`）**：全面導入 `target_height_m` 真實公制高度基準（13.5m 法師塔、7.3–8.2m 10 棟公會民宅、3.4m 4 座市集攤位、3.6m 噴泉、4.2m 路燈、5.2m 5 座遺跡石拱門、8.5–13.0m 275 棵松樹／橡樹），並配置 4 位沿街巡邏與生活化 NPC（`catknight_cartoon`、`merchant_bunny_cartoon`、`hero_m12d_upgraded`、`wizard_v23`）與法師塔露天煉金庭院。  
  - **Three.js 電影級渲染與地形路網（`navmesh_and_engines.py`）**：實作 `placeNormalizedToHeight()` 與 `SkeletonUtils.clone()`、160×160 頂點 3D 環山地形＋離屏 `2048×2048` 無縫鵝卵石／石板／土路／草地 Splatmap、暖陽漸層天空球與 12 朵立體雲朵、三點柔和日照、建築溫和半透明透視（廢除整棟消失）與多層符文傳送陣，並採 Catmull-Rom 沿街中線平滑運鏡。  
  - **`W1–W8` 完整認證與 180 幀 1080p 見證**：`embervale_cozy_rpg_01` 全數 PASS（SHA-256 `ab7b9758756639054473cd7da823381752de0fe1d829e5f0c50bf0824e92d484`：`buildings=15, max_h=13.5m, trees=275, drawCalls=130, pixel_std=63.28, roofFade=True, barrelShatter=True, portal=True, vlm=True`），產出 180 幀 @ 12fps（15.0s）1080p `walkthrough_threejs.mp4`；全專案 **132 項測試（131 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **P3-6-MegaAcceptance（2026-12-16，Spoke B 工業化極速升級 × 五大主題可探索 3D RPG 世界 × 100+ 全新專屬資產總驗收）**：  
    
  - **Phase 0（單一租約批次熱機＋通用編譯器＋Spring-Arm）**：`dispatcher.py` 新增 `--_worker-batch-concept2d` / `--_worker-batch-3d`；`dag_orchestrator.py` 新增確定性人形籠架回退與四階純 Voxel＋Cycles EMIT 自癒；建立 `world_theme_compiler.py`（`WorldThemeSpec`＋`spatial_solver` 零碰撞 OBB 驗證）；`navmesh_and_engines.py` 與 `world_qc_runner.py` 導入 Spring-Arm 防穿牆相機與 `cam_inside==0` / `span>=65.0m` 硬斷言。  
  - **Phase 1（100/100 全新專屬資產入庫）**：橫跨 `sakura_shrine_town_01`、`sunspire_oasis_bazaar_01`、`frostpeak_viking_harbor_01`、`neon_cyber_alley_01`、`crystal_sky_citadel_01` 五大主題各 20 件（共 **100/100 `PUBLISHED`**，LanceDB RAG 總庫 **127 筆**，雙語查詢 5/5 命中 `rag_all_hit: true`）。  
  - **Phase 2（5 座可探索 RPG 世界 `W1–W8` 全 PASS＋300 幀 25s 1080p 錄影＋Unity 6 抽測）**：5 座世界全數通過 `W1–W8`（`buildings=15, max_h=13.5m, trees=250, cam_inside=0, span=68.91m, vlm=True`），Unity 6000.4.9f1 `-batchmode` 雙世界抽測 `rc=0, cs_errors=0`。  
  - **Phase 3（總見證儀表板＋6TB 歸檔＋134 項測試全過）**：產出 `artifacts/verification_v24_mega/index.html` 與 `mega_ecosystem_report.json`（`webapp_8790_ok`、`discord_bot_ok`、`tool_surfaces_ok`、`rag_all_hit` 全 `true`）；`scripts/archive_to_6tb.sh` 歸檔至 `/mnt/backup6tb/3d_factory_archive/` 並驗證 `SHA256SUMS.txt`；撰寫 [SPOKE\_B\_V2\_MEGA\_CLOSURE\_REPORT.md](file:///mnt/c/ai_projects/3d-factory/docs/SPOKE_B_V2_MEGA_CLOSURE_REPORT.md)；全專案 **134 項測試（133 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**。


- **下一步**：正式結案 **Spoke B v2.4**，銜接下一順位共用底座專項 **`M18｜agent-autonomy-lab`**。

## Unity 驗收（2026-12-13）

- **Unity Hub 修復**：根因是使用者層 `~/.local/share/applications/unityhub.desktop` 的 `Exec` 指向不存在的 `/opt/unityhub/unityhub`（journal：status 127），Hub 本身無崩潰。實際安裝為 `/usr/lib/unityhub`（入口 `/usr/bin/unityhub`）。已新增 `~/.local/bin/unityhub-safe`（清除 NVIDIA PRIME 變數後呼叫 `/usr/bin/unityhub`），`.desktop` 改指向它（備份：`unityhub.desktop.bak-20261213`）。啟動後存活 \>30 秒。未動任何 GPU 驅動 / 共用底座。  
- **授權狀態**：Unity 6 使用 entitlement 授權（`~/.config/unity3d/Unity/licenses/UnityEntitlementLicense.xml`，2026-12-13 00:15 更新），不產生 `Unity_lic.ulf`；Licensing Client 回報 `Found 1 entitlements`。  
- **6000.4.9f1 `-batchmode` 驗收**（測試專案已清理）：  
  - 測試 1：`-batchmode -nographics -quit -projectPath ... -logFile -` → Exit 0，無 `error CSxxxx`、無 License 失敗（僅有無害訊息 `Access token is unavailable; failed to update`，隨後 `Successfully updated license`）。  
  - 測試 2：Justin 已安裝 `xvfb`（`sudo apt install xvfb`）。以 `Xvfb :97 -screen 0 1280x720x24` \+ `DISPLAY=:97` 不加 `-nographics` 執行 → Exit 0，初始化 OpenGL 4.6 / llvmpipe 渲染上下文成功（先前以 Xephyr 亦通過）。注意：在 agent 工具環境下 `xvfb-run` 會卡住（等待 SIGUSR1），請改為手動啟動 Xvfb 再設 `DISPLAY`。DR-B2 截圖與視覺 QA 可行（CPU 軟體渲染）。