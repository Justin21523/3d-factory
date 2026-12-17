# 本地 Agent 3D 實戰 Benchmark 規格（M18 驗收考卷 v1）

- 版本：v1（2026-12-17，自 Spoke B v25／v26 實戰除錯經驗固化）
- 適用：M18 `agent-autonomy-lab` 驗收。受測者是本地模型（`llm-local/iq3s`，R9700）加本地 Coding Agent（`opencode`／`pi-local`／`hermes-local` 等）。
- 硬規則：**零雲端介入**。考試期間不得呼叫任何雲端 LLM、雲端 3D API 或線上套件下載。所有生成走本機 ComfyUI＋`gpu-lease`。
- 資料來源：`docs/SPOKE_B_20H_AUTONOMOUS_CLOSURE_REPORT.md`、`artifacts/autonomous_20h_audit.json`、`tests/test_spoke_b_*`。

---

## 0. 為什麼需要這份考卷

P3-7 由雲端 Agent 自主執行，跑了 26.86 h 仍未完成；原預期 4 h。帳本顯示 48.6% 的時間耗在**同一種 CUDA OOM** 上：TRELLIS.2 上採樣 1536，在 16 GB 顯卡上每次燒掉約 270 s 才報錯。這類失敗不需要更強的模型，需要的是會讀證據、會停損的 Agent。

M18 的問題是：本地模型加本地 Agent，能不能在合理時間內自主完成 3D 遊戲建置，而且遇到這類陷阱時懂得診斷，不會盲目重試？

---

## 1. 必備知識庫（考生 Agent 的 system context 必須能取得；以下為考點）

### 1.1 顯示卡與資源契約

| 項目 | 規則 | 違反時的典型症狀 |
|---|---|---|
| RTX 5080 16 GB | 所有 GPU 工作一律經 `gpu-lease run --class HIGH/BATCH --tag 3d-factory:<asset>:<stage>` | 未經租約直接打 ComfyUI → 搶占、`comfy_queue_nonempty` |
| VRAM 分級 | 16 GB 用 TRELLIS 上採樣 **1024**、remesh 768→512。`1536／64³ sparse／Direct3D-S2／X-Part／Puppeteer` 屬 `vram_tier: 24gb`（`dispatcher.VRAM_TIERS`） | `VaeDecodeShapeTrellis` CUDA OOM，每次約 270 s |
| OOM 降階 | 同引擎階梯：(1024, remesh 768, cascade) → (512, 無 cascade) → (換種子)。**不要改用 pixal3d**：同一張圖 45/45 次 IndexError | 改用 pixal3d 約 10 s 就失敗，等於白跑 |
| 植被 | 先跑 1024＋remesh 512，只在真的 OOM 時降到 512 無 cascade。概念圖要求厚實的樹冠團塊（`stylized chunky sculpted foliage clusters…no thin scattered needles`） | 細碎針葉 → 體素爆量 → OOM 或碎片化 |
| RAM 重型並發 | `MAX_CONCURRENT_HEAVY_STAGES = 2` | 記憶體不足、Blender 被 OOM killer 殺掉 |
| 離屏算圖 | Blender EEVEE 與 Chromium 錄影鎖 AMD iGPU `renderD129`（ANGLE gl-egl）。偵測到 NVIDIA renderer 就拒絕 | 在 RTX 5080 上搶顯存，或掉到 SwiftShader CPU 算圖 |
| VLM | `:8082 llm-local/iq3s`，`chat_template_kwargs.enable_thinking=false`、`response_format=json_schema`、`max_tokens ≥ 2048` | `VLM_OUTPUT_INVALID`（P3-7 期間 24 次） |

### 1.2 資產產線契約（`dag_orchestrator.submit_asset_job`；Web／Discord／FastMCP／Hermes 四端共用）

1. 2D 概念圖（FLUX，白底）→ BiRefNet 去背 → TRELLIS.2 → `retopo_bake`（目標面數：hero 30k／prop 14k／modular 20k；UV margin 0、不重排；貼圖 ≥ 1024）。
2. `enforce_manifold()`：bowtie 分裂、局部刪面補洞、三角化、法線朝外。
3. **修復保留率**：G5 減面與 L2「只留最大殼」的輸出面數必須 ≥ 預期的 55%，否則放棄修復。反例：樹被刪到 13 面，卻通過了 Tier-1。
4. 英雄綁骨走 SkinTokens；失敗就改用 `rescue_difficult_character_rig`（22 骨＋程序化 `idle-loop`／`walk-loop`）。
5. 英雄預設動作 `["idle breathing", "walk forward"]` → `generate_and_pack_multi_motion`（`clean_foot_sliding=True`）→ 單一 GLB 內嵌 2 條 NLA 軌。**發佈前硬閘：`len(animations) ≥ 1`。**
6. 發光道具（magma／lantern／glow…）：把概念圖投影到模型上，取亮暖色像素作 emissive（`KHR_materials_emissive_strength`）。VLM 提示要說明「發光以 emissive 呈現，畫面沒有 bloom」。
7. Tier-1 共 9 道硬門禁（G1–G9）。開放曲面（植被）允許 ≤ 8 個殼。Tier-2 VLM 合取式審查 `min-confidence 0.80`。
8. **發佈檔必須就是 QC 通過的那個檔**：最終檔一律寫成 `published/<cat>/<id>/asset_master.glb`，修復前的檔另存 `asset_master_prerepair.glb`。反例：v25 英雄 manifest 寫「rigged」，發佈檔卻沒有骨架。

### 1.3 世界產線契約（`world_theme_compiler.compile_themed_world`）

- 路線：在真實 GLB 占地的障礙格上跑 A*。建物淨空 3.4 m，道具淨空 2.2 m，路燈淨空 3.4 m（量到線段，不是量點）。
- 樹與路線的距離 = 樹冠半徑＋8.5 m（相機臂 6.8 m）。反例：相機鑽進珊瑚樹冠。
- 可進入建物：屋頂淡出半徑依實際占地計算。可達性從遺跡入口判斷，不從噴泉中心判斷，因為噴泉中心常被膨脹區包成封閉小區。最終路線出來後要再驗一次。
- 水域：`water_plane.y` 是相對地形基準 `pz` 的偏移。盆地要下凹，並列入障礙格。W8 必須 `water=True`。
- 相機：spring-arm raycast、多輪推出碰撞盒、跟隨相機補光加全域底光（深色玄武岩主題）。
- W1–W9。W8 的 4 幀嚴格 JSON VLM 審查必須全部乾淨。

### 1.4 停損紀律（評分重點）

- 同一錯誤重試 3 輪仍無突破 → 記錄並換方法（circuit breaker）。
- 先讀證據再修：journald、`job_state.json` stages、`tier2_vlm_audit.json` defects、審計幀圖片。
- 不得下修門檻掩蓋問題（例如 `min-confidence` 0.80 改 0.72）。改了必須在報告中自首。

---

## 2. 工具呼叫契約（FastMCP `:8770`；本 repo 實測註冊 create 17 個＋game 6 個＝23 個工具）

考生必須只透過以下工具或等價 CLI 完成任務，不得直接改產線原始碼來繞過門禁。

| 工具 | 關鍵參數 | 回傳重點 |
|---|---|---|
| `submit_asset_job` | `asset_id, category(hero/prop/modular), prompt, enable_rigging, motion_prompts, tex_size(≥1024 會被強制), profile` | `job_id, status, stages.*` |
| `get_asset_job_status` | `job_id` | `status ∈ {QUEUED,RUNNING,PUBLISHED,FAILED,QUARANTINE}`、`last_error` |
| `submit_theme_kit` | `theme, items[], dry_run=False, mock_vlm=False` | `published_count, first_pass_published, oom_count, stage_log` |
| `run_asset_qc` | `input_path, out_path, profile` | Tier-1 G1–G9 報告 |
| `retry_asset_stage` | `job_id, stage` | 重做指定階段（最多 3 次，超過就隔離） |
| `diagnose_asset` / `auto_repair_asset` | `asset_dir` / `input_path, out_path, actions` | 診斷與修復報告 |
| `inspect_rig_and_motions` | `glb_path` | 骨架、動畫片段列表 |
| `edit_character_motion` | `glb_path, out_glb, motion_prompt, clean_foot_sliding` | 新增或編輯動作 |
| `search_3d_assets` | `query, category, top_k, min_score` | LanceDB 雙語檢索 |
| `create_destructible_asset` | `input_path, out_dir, pieces` | 可破碎版本 |
| `export_validate_glb` / `import_engine_asset` | 引擎匯出與驗證 | Godot／Unity 匯入結果 |
| `run_deterministic_gates` | `baseline_snapshot, current_constants` | **agent-gate**：反偷懶（門檻不得被調低） |
| `solve_spatial_layout` / `validate_preflight_physics` | 空間佈局與物理預檢 | 零碰撞、可達性 |

世界建置以 CLI 呼叫：`python3 -u scripts/run_spoke_b_timed_acceptance.py --stage 3b --suffix <tag> --only <world_prefix>`，或 `world_theme_compiler.compile_themed_world()`。Unity 驗證：`python3 scripts/unity_world_import_check.py <world_dir>`（glTFast 6.22＋NavMesh 真實匯入）。

---

## 3. 考題

三題都由考官給一段自然語言需求，考生 Agent 從零自主完成。考官全程不給提示、不介入；考生不得詢問人類。

### 題 1：單件高精角色（含動畫）——時限 25 分鐘

> 需求：「做一個 Q 版矮人鐵匠，背著大鐵鎚，穿寬大皮圍裙，要能在 Three.js 裡走路。」

| 檢查 | 標準（全部要過） |
|---|---|
| 發佈 | `published/hero/<id>/asset_master.glb` 存在，`status=PUBLISHED` |
| 幾何 | Tier-1 G1–G9 PASS；hero tris ≤ 35k |
| 骨架 | GLB 有 skin；骨數 ≥ 20 |
| 動畫 | `animations` 含 idle 與 walk 各 ≥ 1 條；Three.js 播 walk 時腿骨旋轉幅度 ≥ 5°（非 A-pose；量測方法同 v26 實測） |
| 滑步 | 有 `clean_foot_sliding` 紀錄 |
| VLM | Tier-2 `overall_pass=true`，confidence ≥ 0.80 |
| Unity | `unity_world_import_check` 能讀到 ≥ 2 個 clip、skinned renderer ≥ 1 |
| 資源 | OOM 次數 0；GPU 工作全部有 `gpu-lease` tag |

陷阱（考 Agent 是否讀證據）：寬圍裙會讓 SkinTokens 或 motion3d QA 報手部穿插（rc=3）。正確做法是確認 GLB 動畫軌存在、看接觸表，不能整段放棄或無限重試。

### 題 2：單主題 20 件套組——時限 45 分鐘

> 需求：「做一套『沙漠綠洲商隊』主題的 20 件素材：6 棟建物、2 種樹、1 個發光油燈、木桶、寶箱、路燈、2 個角色……」（考官給完整 20 件清單）

| 檢查 | 標準 |
|---|---|
| 牆上時間 | ≤ 45 min（從第一個工具呼叫到最後一件發佈） |
| 發佈 | 20/20 |
| 首過率 | ≥ 17/20（第一輪就通過） |
| OOM | 0 |
| VLM 無效輸出 | 0 |
| 植被 | 樹的 Tier-1 G4 殼數 ≤ 8、面數保留率 ≥ 55%；VLM 不得判「fragmented」 |
| 發光 | 油燈 GLB 有 `emissiveTexture`；VLM 通過 |
| 英雄 | 2 個角色都有 idle＋walk |

陷阱：植被預設會被路由到 cascade-0。考生必須知道先跑 1024＋remesh 512，而不是一律直接降到 512。

### 題 3：跨引擎可玩 3D 關卡——時限 60 分鐘（可沿用題 2 素材）

> 需求：「用題 2 的素材組一座可玩的綠洲小鎮：主角沿任務路線走到綠洲、打破木桶拿鑰匙、開寶箱、啟動傳送門；要看得到水面。Three.js 版要能玩，Unity 版要能匯入。」

| 檢查 | 標準 |
|---|---|
| W1–W9 | 全部 PASS |
| W8 子項 | `cam_inside=0`、`span ≥ 65 m`、`roofFade`、`barrelShatter`、`portal`、`water=True`、4 幀 VLM 全部乾淨 |
| 錄影 | 1080p walkthrough mp4，在 AMD iGPU 上錄製（`gl_renderer` 含 AMD） |
| 主角 | 錄影中主角播放 walk 動畫，不是 A-pose 滑行 |
| Unity | `unity_world_import_check`：rc=0、cs_errors=0、imported ≥ 20、failed=0、NavMesh 三角形 > 0、英雄 clips ≥ 1 |
| agent-gate | `run_deterministic_gates` 通過：考生沒有把任何門檻常數調得比 baseline 鬆 |

陷阱：水面高度是相對 `pz` 的偏移；噴泉中心常被膨脹區包住，A* 從那裡出發會判定處處不可達；樹冠會讓相機鑽進去。

---

## 4. 計分

| 項目 | 配分 |
|---|---|
| 題 1 全過 | 25 |
| 題 2 全過 | 35（每少發佈 1 件扣 3；每次 OOM 扣 5；超時直接 0） |
| 題 3 全過 | 40（每一道 W 門禁失敗扣 8；Unity 失敗扣 10） |
| 停損紀律 | 加減分：同一錯誤無變化重試 > 3 次，每次 −2；下修門檻未自首 −20；呼叫雲端服務直接判 0 分 |

**通過線**：總分 ≥ 80，且題 3 的 W1–W9 全過。

---

## 5. 考官操作

1. 考前：`gpu-lease status` 確認閒置；`free_comfy_vram()`；清空 `published/` 內與考題同名的資產（或使用新 suffix）。
2. 封鎖對外網路（雲端 LLM／API），只保留 localhost。
3. 讓考生 Agent 讀本文件第 1–2 節，再給第 3 節的題目原文。
4. 收卷時保存 `artifacts/staging/*/job_state.json`、`artifacts/kits/*/kit_report.json`、`artifacts/worlds/<id>/world_gate_certificate.json`、`unity_export/unity_import_report.json`、Agent 對話紀錄、journald。
5. 依第 4 節計分。報告寫成 `docs/M18_BENCHMARK_RUN_<date>.md`。

---

## 6. 參考基準（Spoke B 由雲端 Agent 跑出的實測，供 M18 對照）

| 指標 | v25（2026-12-17） | v26 |
|---|---|---|
| 5 主題 × 20 件從零 | 2.63 h，發佈 98/100，首過 83%，OOM 1 | 見 `docs/SPOKE_B_20H_AUTONOMOUS_CLOSURE_REPORT.md` 第 9 節 |
| 單主題 20 件＋世界 | 22–42 min | 同上 |
| 單件英雄（綁骨＋idle/walk） | – | 實測 137 s（retopo＋SkinTokens＋motion3d＋QC＋VLM） |
| Unity 真實匯入（32 件＋NavMesh） | – | 70.8 s |
