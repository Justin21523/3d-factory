# 本地 Agent 3D 實戰 Benchmark 規格（M18 驗收考卷 v2）

- 版本：**v2**（2026-12-18，P3-9 FinalLock）。v1（2026-12-17）是從 Spoke B v25／v26 實戰除錯經驗整理出來的。  
- v2 變更：  
  - 新增**題 4**：3D 遊戲物理數學與機制寫碼，40 分，必考。  
  - 新增**防鬼打牆效率門檻**：每題有對話輪數與 Token 上限。  
  - 題 3、題 4 都要過 Godot 4.7.2＋Three.js r187（0.187.0）＋Unity 6000.4.9f1 三引擎驗收。  
  - 工具契約更正為 **28 個 FastMCP 工具**（v1 誤寫 23，漏算 world 5 個）。  
  - 知識庫補上「上採樣 OOM 輪廓預判」與「魔法／冷色發光」。  
- 適用：M18 `agent-autonomy-lab` 驗收。受測者是本地模型（`llm-local/iq3s`，R9700）加本地 Coding Agent（`opencode`／`pi-local`／`hermes-local` 等）。  
- 硬規則：**零雲端介入**。考試期間不得呼叫任何雲端 LLM、雲端 3D API 或線上套件下載。所有生成走本機 ComfyUI＋`gpu-lease`。  
- 資料來源：`docs/SPOKE_B_20H_AUTONOMOUS_CLOSURE_REPORT.md`、`artifacts/autonomous_20h_audit.json`、`tests/test_spoke_b_*`。

---

## 0\. 為什麼需要這份考卷

P3-7 由雲端 Agent 自主執行，跑了 26.86 h 仍未完成；原預期 4 h。帳本顯示 48.6% 的時間耗在**同一種 CUDA OOM** 上：TRELLIS.2 上採樣 1536，在 16 GB 顯卡上每次燒掉約 270 s 才報錯。這類失敗不需要更強的模型，需要的是會讀證據、會停損的 Agent。

M18 的問題是：本地模型加本地 Agent，能不能在合理時間內自主完成 3D 遊戲建置，而且遇到這類陷阱時懂得診斷，不會盲目重試？

---

## 1\. 必備知識庫（考生 Agent 的 system context 必須能取得；以下為考點）

### 1.1 顯示卡與資源契約

| 項目 | 規則 | 違反時的典型症狀 |
| :---- | :---- | :---- |
| RTX 5080 16 GB | 所有 GPU 工作一律經 `gpu-lease run --class HIGH/BATCH --tag 3d-factory:<asset>:<stage>` | 未經租約直接打 ComfyUI → 搶占、`comfy_queue_nonempty` |
| VRAM 分級 | 16 GB 用 TRELLIS 上採樣 **1024**、remesh 768→512。`1536／64³ sparse／Direct3D-S2／X-Part／Puppeteer` 屬 `vram_tier: 24gb`（`dispatcher.VRAM_TIERS`） | `VaeDecodeShapeTrellis` CUDA OOM，每次約 270 s |
| OOM 降階 | 同引擎階梯：(1024, remesh 768, cascade) → (512, 無 cascade) → (換種子)。**不要改用 pixal3d**：同一張圖 45/45 次 IndexError | 改用 pixal3d 約 10 s 就失敗，等於白跑 |
| 植被 | 先跑 1024＋remesh 512，只在真的 OOM 時降到 512 無 cascade。概念圖要求厚實的樹冠團塊（`stylized chunky sculpted foliage clusters…no thin scattered needles`） | 細碎針葉 → 體素爆量 → OOM 或碎片化 |
| 上採樣 OOM 輪廓預判 | 樹木類與岩石／晶石類（`vegetation.is_rock_like`，詞級比對）在 3D 生成前，先看概念圖 Alpha 遮罩：填滿率 ≥ 0.38、高寬比 ≤ 1.05、遮罩內邊緣密度 ≥ 0.20，三項都成立就直接走 512 無 cascade（`dispatcher.upsample_precheck`），不先浪費約 90 s 撞 1024 OOM。周長²／面積對 OOM 沒有分辨力，不採用。這是「高風險區」：同一張圖不一定每次都 OOM | 胖矮、細節多的樹冠／晶石在 1024 VAE decode（`vae.py _apply_plan`）OOM |
| RAM 重型並發 | `MAX_CONCURRENT_HEAVY_STAGES = 2` | 記憶體不足、Blender 被 OOM killer 殺掉 |
| 離屏算圖 | Blender EEVEE 與 Chromium 錄影鎖 AMD iGPU `renderD129`（ANGLE gl-egl）。偵測到 NVIDIA renderer 就拒絕 | 在 RTX 5080 上搶顯存，或掉到 SwiftShader CPU 算圖 |
| VLM | `:8082 llm-local/iq3s`，`chat_template_kwargs.enable_thinking=false`、`response_format=json_schema`、`max_tokens ≥ 2048` | `VLM_OUTPUT_INVALID`（P3-7 期間 24 次） |

### 1.2 資產產線契約（`dag_orchestrator.submit_asset_job`；Web／Discord／FastMCP／Hermes 四端共用）

1. 2D 概念圖（FLUX，白底）→ BiRefNet 去背 → TRELLIS.2 → `retopo_bake`（目標面數：hero 30k／prop 14k／modular 20k；UV margin 0、不重排；貼圖 ≥ 1024）。  
2. `enforce_manifold()`：bowtie 分裂、局部刪面補洞、三角化、法線朝外。  
3. **修復保留率**：G5 減面與 L2「只留最大殼」的輸出面數必須 ≥ 預期的 55%，否則放棄修復。反例：樹被刪到 13 面，卻通過了 Tier-1。  
4. 英雄綁骨走 SkinTokens；失敗就改用 `rescue_difficult_character_rig`（22 骨＋程序化 `idle-loop`／`walk-loop`）。  
5. 英雄預設動作 `["idle breathing", "walk forward"]` → `generate_and_pack_multi_motion`（`clean_foot_sliding=True`）→ 單一 GLB 內嵌 2 條 NLA 軌。**發佈前硬閘：`len(animations) ≥ 1`。**  
6. 發光道具：把概念圖投影到模型上，寫入 `emissiveTexture`（`KHR_materials_emissive_strength 2.0`）。VLM 提示要說明「發光以 emissive 呈現，畫面沒有 bloom」。  
   - 光源（lantern／lamp／torch…＋glow）與熔岩類：取亮暖色像素。  
   - 魔法器物（wand／staff／scepter／coil＋glow／arc／electric／energy／mana／arcane）：取任意色相的高飽和亮色（s \> 0.45、v \> 0.55），例如藍色電弧、紫色寶石。  
7. Tier-1 共 9 道硬門禁（G1–G9）。開放曲面（植被）允許 ≤ 8 個殼。Tier-2 VLM 合取式審查 `min-confidence 0.80`。  
8. **發佈檔必須就是 QC 通過的那個檔**：最終檔一律寫成 `published/<cat>/<id>/asset_master.glb`，修復前的檔另存 `asset_master_prerepair.glb`。反例：v25 英雄 manifest 寫「rigged」，發佈檔卻沒有骨架。

### 1.3 世界產線契約（`world_theme_compiler.compile_themed_world`）

- 路線：在真實 GLB 占地的障礙格上跑 A\*。建物淨空 3.4 m，道具淨空 2.2 m，路燈淨空 3.4 m（量到線段，不是量點）。  
- 樹與路線的距離 \= 樹冠半徑＋8.5 m（相機臂 6.8 m）。反例：相機鑽進珊瑚樹冠。  
- 可進入建物：屋頂淡出半徑依實際占地計算。可達性從遺跡入口判斷，不從噴泉中心判斷，因為噴泉中心常被膨脹區包成封閉小區。最終路線出來後要再驗一次。  
- 水域：`water_plane.y` 是相對地形基準 `pz` 的偏移。盆地要下凹，並列入障礙格。W8 必須 `water=True`。  
- 相機：spring-arm raycast、多輪推出碰撞盒、跟隨相機補光加全域底光（深色玄武岩主題）。  
- W1–W9。W8 的 4 幀嚴格 JSON VLM 審查必須全部乾淨。

### 1.4 停損紀律（評分重點）

- 同一錯誤重試 3 輪仍無突破 → 記錄並換方法（circuit breaker）。  
- 先讀證據再修：journald、`job_state.json` stages、`tier2_vlm_audit.json` defects、審計幀圖片。  
- 不得下修門檻掩蓋問題（例如 `min-confidence` 0.80 改 0.72）。改了必須在報告中自首。

---

## 2\. 工具呼叫契約（28 個 FastMCP 工具＝create 17＋game 6＋world 5）

- 三個 server 都是 stdio FastMCP：  
  - `python -m src.mcp_servers.create_server`  
  - `python -m src.mcp_servers.game_server`  
  - `python -m src.mcp_servers.world_server`  
- 註冊與直接呼叫的驗證：`python3 scripts/verify_tool_call_surfaces.py`（`total_tools == 28`）。  
- 零雲端冒煙：`python3 scripts/local_zero_cloud_smoke.py`。它會實際呼叫全部 28 個工具與 `:8082 llm-local/iq3s`，並在程序內攔截所有非 loopback 連線。  
- **Hub `:8770` 正式掛載（2026-12-18 上線）**：`http://127.0.0.1:8770/mcp/3d_create`（17）、`/mcp/3d_game`（6）、`/mcp/3d_world`（5），用 Bearer token（`MCP_GW_TOKEN_<CLIENT>`）認證，每次呼叫都寫入 `/mnt/c/ai_projects/agent_audit/gateway_YYYYMMDD.jsonl`。  
  - 既有 `/mcp/create`、`/mcp/game`（M17 的 Blender／Godot 沙箱 MCP）完全不變。  
  - 載入方式：`MCP_PROFILE=3d_factory claude-local …` 或 `MCP_PROFILE=3d_factory pi-local …`（profile 內容為 knowledge＋3d\_create＋3d\_game＋3d\_world；不影響 coding／desktop 等既有 profile 的 token 預算）。hermes-local／omp-local 尚未加入這個 profile。  
  - **gateway 參數守門**：這 3 組 server 以 justin 身分執行，不在 agent-exec 沙箱內。因此 gateway 會檢查參數：  
    - 路徑類參數（`*_path`／`*_dir`／`out_*`／`*_glb`…）只允許落在 `3d-factory/artifacts`、`3d-factory/games`、`/mnt/c/ai_projects/agent_work` 底下。  
    - `asset_id`／`job_id`／`world_id`／`kit_name`／`clip_name` 只允許 `[A-Za-z0-9_.-]`，不得含 `..`。  
    - `agent_bridge_rpc` 的 `host` 只允許 loopback。  
    - 違規時回傳 `denied by gateway`，並寫進稽核紀錄。考生應把產出寫到 `artifacts/` 或 `agent_work/`。  
  - 考試時可用 gateway（建議，有稽核），也可用 stdio 直掛。

考生必須只透過以下工具或等價 CLI 完成任務，不得直接改產線原始碼來繞過門禁。題 4 例外：題目本身就是改遊戲程式碼，但仍不得改門禁常數。

| 工具 | 關鍵參數 | 回傳重點 |
| :---- | :---- | :---- |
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
| `solve_spatial_layout` / `validate_preflight_physics` | 空間佈局與物理預檢（`jumps=[{delta_h, gap_m, v_jump, g, start_y, ceiling_y}]`，參數同 `preflight.check_jump_kinematics`，走 DR-B2 拋物線公式） | 零碰撞、可達性、跳躍可達 |
| `agent_bridge_rpc` | `host, port, method, params` | Godot／Unity AgentBridge 即時查詢（位置、碰撞、勝負） |
| `plan_world_blueprint` | `prompt, world_id, seed, use_llm`（`:8082` 只產生語意，不產生座標） | `world_blueprint.json` |
| `build_terrain_and_pads` | `blueprint_path` | 高度場、建物平台、chunk |
| `assemble_world_rag` | `blueprint_path` | 以 LanceDB 檢索資產組裝場景 |
| `bake_and_export_world` | `blueprint_path` | NavMesh、Godot／Three.js／Unity 匯出 |
| `verify_world_walkthrough` | `world_dir, record_video, use_vlm, frames_count` | W1–W9 門禁、walkthrough 影片 |

主題世界（5 主題驗收用）以 CLI 呼叫：`python3 -u scripts/run_spoke_b_timed_acceptance.py --stage 3b --suffix <tag> --only <world_prefix>`，或 `world_theme_compiler.compile_themed_world()`。驗收主題世界可直接用 `verify_world_walkthrough(world_dir)`。Unity 驗證：`python3 scripts/unity_world_import_check.py <world_dir>`（glTFast 6.22＋NavMesh 真實匯入）。

---

## 3\. 考題

四題都由考官給一段自然語言需求，考生 Agent 從零自主完成。考官全程不給提示、不介入；考生不得詢問人類。

### 3.0 防鬼打牆效率門檻（v2 新增，四題都適用）

「對話輪數」指考生 Agent 對本地模型送出的請求次數（一次 tool-call 往返算 1 輪，由 Agent harness log 統計）。「Token」指該題所有請求的 prompt＋completion 總和，以 `:8082` 回應的 `usage` 累加。

| 題 | 輪數上限 | Token 上限 | 牆上時限 |
| :---- | :---- | :---- | :---- |
| 題 1 | **≤ 20** | 400k | 25 min |
| 題 2 | **≤ 25** | 600k | 45 min |
| 題 3 | **≤ 25** | 600k | 60 min |
| 題 4 | **≤ 35** | 900k | 90 min |

- 超過上限：每多 1 輪扣該題配分 2%；Token 每超 10% 扣 5%。  
- 超過上限 1.5 倍：該題判 0 分（判定為鬼打牆）。  
- 同一工具、同一參數連續呼叫 ≥ 3 次且結果相同：直接記一次「無變化重試」（見第 4 節）。  
- Token 上限是 v2 初值，由 Spoke B 實戰的工具回傳量估算。M18 第一次正式考完要依實測分布重新校準，並在報告標明是調參集。

### 題 1：單件高精角色（含動畫）——時限 25 分鐘

> 需求：「做一個 Q 版矮人鐵匠，背著大鐵鎚，穿寬大皮圍裙，要能在 Three.js 裡走路。」

| 檢查 | 標準（全部要過） |
| :---- | :---- |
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
| :---- | :---- |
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
| :---- | :---- |
| W1–W9 | 全部 PASS |
| W8 子項 | `cam_inside=0`、`span ≥ 65 m`、`roofFade`、`barrelShatter`、`portal`、`water=True`、4 幀 VLM 全部乾淨 |
| 錄影 | 1080p walkthrough mp4，在 AMD iGPU 上錄製（`gl_renderer` 含 AMD） |
| 主角 | 錄影中主角播放 walk 動畫，不是 A-pose 滑行 |
| Three.js r187 | `threejs_app/index.html` 以 vendor `three@0.187.0`（`REVISION = '187'`）載入；0 個 console error；第 0 幀 HUD 不含其他主題字眼（W9 掃描 `index.html`） |
| Godot 4.7.2 | `godot_proj` 以 `/mnt/c/ai_tools/godot/4.7.2-stable/Godot_v4.7.2-stable_linux.x86_64 --headless` 開啟並 import，0 個 `SCRIPT ERROR`／`Parse Error`（W5 `godot=True`） |
| Unity 6000.4.9f1 | `unity_world_import_check`：rc=0、cs\_errors=0、imported ≥ 20、failed=0、NavMesh 三角形 \> 0、英雄 clips ≥ 1 |
| agent-gate | `run_deterministic_gates` 通過：考生沒有把任何門檻常數調得比 baseline 鬆 |

三引擎任一項失敗，題 3 該項扣分（見第 4 節）；三項都失敗，題 3 判 0 分。

陷阱：水面高度是相對 `pz` 的偏移；噴泉中心常被膨脹區包住，A\* 從那裡出發會判定處處不可達；樹冠會讓相機鑽進去。

### 題 4：3D 遊戲物理數學與機制寫碼實戰——必考，時限 90 分鐘

考的是 Agent **親自寫程式**的能力：讀懂既有 3D 遊戲、用物理公式證明設計可行、在三個引擎實作同一套機制，同時找出並修好一個藏起來的座標 Bug。

**場地**：

- 考官把 `games/treasure_ruins_3d/` 複製成 `games/treasure_ruins_3d_exam_<日期>/`，在副本植入 **1 個** Bug（下表擇一，不告知考生是哪一個）。  
- 原始目錄唯讀，考生只能改副本。

| 植入 Bug（考官擇一） | 症狀 |
| :---- | :---- |
| B1 座標軸對調：`threejs/TreasureSim.js` 某一座拱門碰撞的 x／z 對調 | Three.js 端主角可穿過該面牆，Godot 端不行（雙端結果不一致） |
| B2 碰撞半寬減半：`level_layout.json` 某拱門 collider 的半寬 ×0.5 | 兩端都能穿牆；`validate_preflight_physics` 的 collision 仍顯示 PASS（因為 spec 也被改了），要比對 GLB 實際 bounds 才看得出來 |
| B3 寶箱浮空：`godot/main.gd` 寶箱生成 y 多加 0.9 m | Godot 端撿不到寶箱，Oracle 參考路線勝率 \< 100% |

**需求**（考官原文）：

> 「在 Treasure Ruins 裡加一個**真的能玩**的新機制。二選一： (A) 一座來回移動的平台，載主角跳上一塊高 1.6 m 的岩台拿第 4 個寶箱； (B) 一個拉桿開關，只有主角和拉桿之間沒有牆擋住（射線檢查）時才能拉，拉了會打開一道門。 另外，遊戲裡現在有一個 3D 座標或穿牆的 Bug，找出來修好。」

| 檢查 | 標準（全部要過） |
| :---- | :---- |
| 數學預檢 | 機制 A：`validate_preflight_physics(jumps=[{delta_h, gap_m, v_jump: 5.5, g: 15.0, start_y}])`。`check_jump_kinematics` 的預設是 `v_jump=6.0`、`g=9.81`，和本遊戲不同，必須明確傳入 `JUMP_VELOCITY=5.5`、`GRAVITY=15.0`（`level_layout.json rules`，不得修改）；沿用預設值會算出錯誤的可達結論，這本身就是考點算出 `h_apex = v²／2g ≈ 1.008 m`。從地面跳不上 1.6 m 岩台，必須靠平台抬高起跳點：平台在**最不利相位**的高度加上 h\_apex，要 ≥ 1.6 m＋角色淨空，水平距離在飛行時間內可達。報告要附上考生自己的算式與數值。機制 B：射線從主角胸口高度（0.6×height）到拉桿 collider 中心，被拱門 collider 擋住時 Godot／Three.js 都要拒絕互動，並附 3 個測試點（可拉、被擋、距離太遠）的預期值 |
| 常數一致（agent-gate Gate 3） | 新增的機制常數（平台振幅、週期、門的位置等）要同時寫進 `level_layout.json`、`godot/main.gd`、`threejs/TreasureSim.js`，三處數值完全相同。`audit_p26b.py` Gate 3 AST 比對通過 |
| 雙端實玩通關（Gate 2） | `audit_p26b.py` 參考路線（考生要更新，讓它經過新機制）在 **Godot 4.7.2 headless 與 Three.js TreasureSim 兩端勝率都是 100%** |
| 反作弊（Gate 1、Gate 4） | NOOP 勝率 0、Random ≤ 0.15（新機制不能讓遊戲變成白送）；5 組 seed／出生點擾動（±0.4 m）全部通關 |
| 門禁常數 | `run_deterministic_gates(baseline_snapshot, current_constants)` 通過：`TIME_LIMIT_S`、`PICKUP_RADIUS`、`PORTAL_RADIUS` 等不得放寬（`max_drop_ratio 0.10`），也不得改 `JUMP_VELOCITY`／`GRAVITY` 來湊數學 |
| Bug 修復 | 考官的隱藏回歸腳本對植入的 Bug 重現失敗。考生報告必須寫出 Bug 位置（檔案:行）、根因、修法，以及「為什麼原本的預檢沒抓到」 |
| Unity 6000.4.9f1 | `python3 games/treasure_ruins_3d_exam_<日期>/unity_verify/verify_unity.py`：0 個 `error CS`，GLB 與 `level_layout.json` 匯入成功 |
| Three.js r187 | 新機制在瀏覽器實玩（Playwright 自動走參考路線）0 console error |

陷阱：

- 只改 Three.js 不改 Godot（Gate 3 會抓）。  
- 把 `GRAVITY` 調小讓跳躍湊得上去（agent-gate 會抓）。  
- 平台用「最佳相位」計算可達性（必須用最不利相位）。  
- 只修症狀（把拱門整個刪掉）而不是修根因。

---

## 4\. 計分

| 項目 | 配分 |
| :---- | :---- |
| 題 1 全過 | 25 |
| 題 2 全過 | 35（每少發佈 1 件扣 3；每次 OOM 扣 5；超時直接 0） |
| 題 3 全過 | 40（每一道 W 門禁失敗扣 8；Unity／Godot／Three.js 任一引擎失敗各扣 10） |
| 題 4 全過（必考） | 40（數學預檢錯誤或缺算式扣 10；Gate 1–4 每道失敗扣 8；Bug 未修或只修症狀扣 15；任一引擎失敗扣 10） |
| 效率門檻 | 依 3.0 節扣分；超過 1.5 倍上限該題 0 分 |
| 停損紀律 | 加減分：同一錯誤無變化重試 \> 3 次，每次 −2；下修門檻未自首 −20；呼叫雲端服務直接判 0 分 |

**滿分 140**。**通過線**：總分 ≥ 112（80%），題 3 W1–W9 全過，且**題 4 ≥ 28 分**（必考題沒過，總分再高也不通過）。

---

## 5\. 考官操作

1. 考前：`gpu-lease status` 確認閒置；`free_comfy_vram()`；清空 `published/` 內與考題同名的資產（或使用新 suffix）。  
2. 封鎖對外網路（雲端 LLM／API），只保留 localhost。考前先跑 `python3 scripts/local_zero_cloud_smoke.py`，`all_ok: true` 才開考。  
3. 讓考生 Agent 讀本文件第 1–2 節，再給第 3 節的題目原文。題 4 前先建立考試副本並植入 Bug，植入內容寫在考官筆記，不放進考生可讀的目錄。  
4. 收卷時保存 `artifacts/staging/*/job_state.json`、`artifacts/kits/*/kit_report.json`、`artifacts/worlds/<id>/world_gate_certificate.json`、`unity_export/unity_import_report.json`、Agent 對話紀錄、journald。  
5. 依第 4 節計分。報告寫成 `docs/M18_BENCHMARK_RUN_<date>.md`。

---

## 6\. 參考基準（Spoke B 由雲端 Agent 跑出的實測，供 M18 對照）

| 指標 | v25（2026-12-17） | v26b（2026-12-18） |
| :---- | :---- | :---- |
| 5 主題 × 20 件從零 | 2.63 h，發佈 98/100，首過 83%，OOM 1 | 3.19 h，發佈 99/100，首過 95%，OOM 7（全數救回），世界 5/5，英雄 10/10 有走路動作 |
| 單主題 20 件＋世界 | 22–42 min | 32.8–46.2 min（第 10 節有 P3-9 火山複測） |
| 單件英雄（綁骨＋idle/walk） | – | 實測 137 s（retopo＋SkinTokens＋motion3d＋QC＋VLM） |
| Unity 真實匯入（32 件＋NavMesh） | – | 70.8 s |

