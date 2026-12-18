# Spoke B 20h 自主工單結案報告（2026-12-17）

- 執行者：Claude Code（12:3x 起接手 Antigravity 的 P3-7 收尾；依 Justin 指示中止 AgY 驗收腳本與 GPU 生成）  
- 期間：2026-12-17 01:22 工單起算 → 12:3x 接手 → 本報告完成時間見文末  
- 原則：所有數字均來自真實執行的 JSON 報告或 journald；未通過的項目照實列出，不改門檻掩蓋。

## 1\. 結論摘要

| 項目 | 結果 |
| :---- | :---- |
| 26.86 h 失控根因 | 已定位 9 項（RC1–RC9），全部修正並附回歸測試；**48.6% 時間耗在 TRELLIS.2 上採樣 1536 的 CUDA OOM** |
| 單資產 3D 生成 | OOM 前每件平均 270 s 失敗 → 修正後 1024 解析度、中位 \~125–165 s 成功、DAG 每件 21–28 s |
| Stage 3A（單主題 20 資產＋1 世界 ≤45 min） | 第 3 輪（上限）仍未全過；**第 4 輪確認輪 29.6 min 全數達標**（20/20、首過 19、OOM 0、VLM 無效 0、W1–W9 全過）※超出 3 輪上限，照實記錄 |
| Stage 3B（5 主題從零 ≤4 h） | **總時 2.63 h ✅**；發佈 98/100 ❌；首過 83/100（83% \< 85%）❌；OOM 1 ❌；VLM 無效輸出 0 ✅；未處理例外 0 ✅；世界 W1–W9 **1/5** ❌ |
| 3B 後修正＋世界重編（不計時，資產沿用從零結果） | **5/5 世界 W1–W9 全過**；Unity 2 座 rc=0／cs\_errors=0；跨世界差異 OK（10 對）；2 件缺件補做仍失敗，用角色替代 |
| 全專案單元測試 | **164 項：163 OK／1 跳過（需真實 VLM 端點）／0 失敗** |
| **v26b 從零重跑（12-17 21:37 → 12-18 00:49，見第 9 節）** | **總時 3.19 h ✅**；發佈 **99/100** ❌（法杖）；首過 **95/100** ✅；OOM 7 次（全數降級救回）❌；VLM 無效 0 ✅；世界 W1–W9 **5/5** ✅；英雄 10/10 有 idle＋walk ✅；Unity 2 座真實匯入 ✅；全專案測試 185 項 OK（1 跳過） |
| **P3-9 FinalLock（12-18 上午，見第 10 節）** | 火山單主題 `_v26c` 從零 **41.96 min ✅、20/20 ✅、OOM 0 ✅、W1–W9 ✅**；法杖補做 PUBLISHED（VLM 0.95）；28/28 MCP 工具零雲端冒煙 `all_ok` ✅；考卷 v2；全專案測試 199 項 OK（1 跳過） |

**誠實評語**：3D 生成速度與穩定性已回到合理範圍（5 主題 100 件資產從零 2.63 h，原本 AgY 跑 20+ h 未完成）。但 3B「從零一次過」的硬門檻沒有全部達標：首過率 83%、2 件資產未發佈、4 座世界在 W8（VLM 4 幀審計／屋頂淡出）失敗。失敗原因都是真實缺陷（不是 VLM 誤判），已修正並重編世界驗證，但**修正後沒有再從零重跑整個 3B**（時間不允許），這一點請以「3B 從零：未全數通過」看待。

## 2\. 時間帳本（AgY 期間 26.86 h，journald 實測）

| 類別 | 次數 | 時數 | 佔比 |
| :---- | :---- | :---- | :---- |
| 3D 生成以 CUDA OOM 結束（TRELLIS.2 upsample 1536） | 160 | 13.06 h | 48.6% |
| 3D 生成成功（含項目間空檔，上界） | 206 | 9.23 h | 34.4%（中位 147.5 s） |
| 2D 概念圖（FLUX） | 282 | 0.38 h | 1.4% |
| pixal3d 備援 \~10 s 即 IndexError | 45 | 0.14 h | 0.5% |
| 其他 ComfyUI 失敗（rig 暫存檔缺失等） | 20 | 0.09 h | 0.3% |
| GPU 閒置：CPU 重拓撲／修復／Tier-1、iGPU 拼圖、VLM、租約冷卻、崩潰重啟 | – | 3.95 h | 14.7% |

完整稽核：`artifacts/autonomous_20h_audit.json`。

## 3\. 根因與修正（RC1–RC9）

| ID | 根因 | 修正（檔案） |
| :---- | :---- | :---- |
| RC1 | `Trellis2UpsampleStage` 1536 超出 16 GB，在 `VaeDecodeShapeTrellis` OOM，每次燒 \~270 s | `generators/dispatcher.py`：`install_trellis_vram_profile` 強制 1024、remesh 768→512、移除 AO/normal 烘焙節點、單件 300 s 逾時＋`/interrupt`；低 VRAM 無 cascade 路徑（直接解 512 shape latent） |
| RC2 | OOM 後備援 pixal3d 對同一張圖 \~10 s 必 IndexError | `run_3d_with_fallback`：同引擎 (768,cascade)→(512,無 cascade)→(512,新種子)；植被類 `low_vram_first`；移除 pixal3d |
| RC3 | `retopo_bake` 目標面數過低（modular 2000）把 20 萬面壓成非流形殼 | `retopo_bake.py`：30k/14k/20k ＋ `enforce_manifold()`（bowtie 分裂、局部刪面補洞、三角化、法線朝外） |
| RC4 | UV `island_margin=0.02`＋`pack_islands` 把 UV 面積壓到 \<1% | margin 0、不重排（uv\_area 0.41–0.51）；kit 貼圖 512→1024 |
| RC5 | Voxel 修復層把幾何熔成團塊（純 voxel 路徑 0/54 發佈） | `dag_orchestrator.py`：`DAG_VOXEL_FALLBACK=0` 預設關閉 |
| RC6 | 無 kit 級重做；DAG 內單件重生搶租約 | `kit_generator.py`：批次重做最多 2 輪（新種子、舊輸入封存 `.roundN`）；DAG 不再單件生成 |
| RC7 | QC 拼圖誤導 VLM（白色尺規、標籤壓物、太陽光方向反、線框全黑） | `blender_qc_sheet.py`：移除尺規、標籤帶＋shift\_y、光向修正、clay＋細線框 |
| RC8 | VLM 呼叫未關 thinking、無 schema → 24 次 `VLM_OUTPUT_INVALID` | `vlm_qc_audit.py`：`enable_thinking:false`、`json_schema` response\_format、max\_tokens ≥ 2048、400 時退回無 schema |
| RC9 | 世界編譯器寫死道具／路線、任務路線穿噴泉、跨度不足、工具依高度縮放、缺資產即中止、Playwright 瀏覽器缺失、SwiftShader CPU 錄影、VLM 只看 1 幀 | 新 `route_planner.py`（真實 GLB 占地 A\*）、道具沿路線生成、可進入建物造訪、角色替代、系統 Chromium＋ANGLE gl-egl 鎖 AMD `renderD129`（偵測到 NVIDIA 即拒絕）、4 幀嚴格 JSON VLM 審計卡 W8 |

其他：`rigging_adapter.py` 補建 `p24b` 暫存目錄（SkinTokens 綁骨實測 25 s 成功，不再一律退回 cage\_fallback）；`world_qc_runner` W8 必須 VLM 通過；`--min-confidence` 還原為 HEAD 的 0.80（AgY 曾下修至 0.72）。

## 4\. Stage 3A（單主題 `goldrush_mesa_mining_town_01`）

| 輪 | 開始 | 耗時 | 發佈 | 首過 | OOM | 結果 |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| r1 | 12:59 | 42.5 min | 19/20 | 19 | 3 | W8 VLM：仙人掌真的 9.8 m（absurd scale） |
| r2 | 13:48 | 42.1 min | 19/20 | 18 | 3 | W8：替代仙人掌 8 m |
| r3 | 14:33 | 38.8 min | 20/20 | 17 | 2 | W8：VLM 誤判（屋頂淡出透明）→ 校準 prompt |
| r4（確認輪，**超出 3 輪上限**） | 15:17 | **29.6 min** | **20/20** | **19** | **0** | **全數 PASS** |

VLM prompt 校準的負面對照：r1 真實的 9.8 m 仙人掌幀仍被判 absurd\_scale；相機在殼內的幀仍被判 clipping；但「近距離噴泉」幀從 flag 變成 pass，嚴格度略降，照實記錄。

## 5\. Stage 3B（五主題從零，`--suffix _v25`）

### 5.1 從零計時結果（`artifacts/timed_acceptance/stage_3b_v25.json`）

| 主題 | 耗時 | 發佈 | 首過 | OOM | W1–W9 | 失敗原因 |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| clockwork\_steampunk\_port\_01 | 28.4 min | 20/20 | 18 | 0 | ✅ | – |
| elven\_bioluminescent\_grove\_01 | 31.5 min | 20/20 | 16 | 1 | ❌ W8 | VLM：相機貼近大型燈柱（camera clipping） |
| volcanic\_obsidian\_forge\_01 | 42.3 min | 19/20 | 16 | 0 | ❌ W8 | VLM：深色玄武岩建物被壓成全黑剪影（crushed black）；熔岩提燈 3 次都被 VLM 判「核心沒有發光」 |
| coral\_atlantis\_lagoon\_01 | 22.1 min | 20/20 | 19 | 0 | ❌ W8 | roofFade=False：建物占地 11 m，寫死的 8.5 m 觸發半徑走不到 |
| witch\_autumn\_hollow\_01 | 33.3 min | 19/20 | 16 | 0 | ❌ W8 | VLM：路線貼著南瓜攤建物，畫面半邊被占滿（absurd scale），cam\_inside=1；楓樹被修復階段刪成 13 面 |
| **合計** | **2.63 h** ✅ | **98/100** ❌ | **83%** ❌ | 1 ❌ | **1/5** ❌ |  |

- VLM 無效輸出 0、未處理例外 0。  
- Unity 抽測（僅通過的 1 座）：`clockwork_steampunk_port_01_v25` rc=0、cs\_errors=0。  
- RAG（LanceDB 重建 395 筆）：中英雙語命中率 80%（16/20）。4 次未命中都是中文「木桶」查詢，而這些主題的 barrel 角色實際是油桶、孢子甕、礦渣桶、藥水桶；英文查詢 10/10 命中、中文「寶箱」5/5 命中。  
- 跨世界差異：從零輪只有 1 座通過，無法比較。  
- 原始審計幀與證書已保存在 `artifacts/timed_acceptance/v25_original_witness/`。

### 5.2 3B 後的根因修正（均附回歸測試 `tests/test_spoke_b_v25_fixes.py`）

1. **建物路線淨空**：`world_theme_compiler.BUILDING_CLEARANCE_M = 3.4`（道具仍是 2.2 m）。第三人稱相機在角色後方 6.8 m，2.2 m 淨空會讓牆面占滿半個畫面。  
2. **屋頂淡出觸發半徑依實際占地計算**：`interior_radius_m = max(原值, 半占地 + 3.4 + 2.2)`。  
3. **跟隨相機補光**：three.js 範本新增 `camFill`（DirectionalLight 0.6，每幀跟隨相機），避免深色反照率主題的背光面被壓成全黑。  
4. **修復階段面數保留率保護**：G5 減面上限與 L2「只留最大殼」若輸出面數低於預期的 40%，就放棄該修復（`REPAIR_MIN_FACE_RETENTION`）。楓樹就是被 G5 減面＋丟棄小殼刪成 13 面，結果反而通過 Tier-1，最後才被 VLM 擋下。  
5. **造訪點可達性錨點**：屋頂淡出的造訪點原本從噴泉中心判斷可達性，但噴泉、桌子的膨脹區會把中心包成封閉小區（女巫主題「全部走不到」）。改為從遺跡入口（路線必經點）判斷；最終路線規劃後再驗證一次，若造訪點被沿路道具封住，就在最終障礙格上重挑並重新規劃（珊瑚主題）。  
6. **路燈淨空**：路燈 4 m 高，改用建物等級的 3.4 m 淨空，距離量到路線「線段」（原本只量 6 m 間距的加密點）。  
7. **相機推出改多輪迭代**：推出一個碰撞盒後可能落進相鄰建物（女巫 cam\_inside=1），最多迭代 4 輪；仍在盒內時退回角色正後上方的短臂相機。  
8. **全域底光**：`AmbientLight 0.3`，跟隨相機補光調到 0.9（火山主題第一次重編後，樹幹仍被判 crushed black）。  
9. 熔岩提燈：VLM 要求「發光核心」，但 TRELLIS 產出的 PBR 不含 emissive，屬於模型能力限制。換種子補做仍失敗（414 s），照實列為未發佈。楓樹換種子補做後，開放曲面清理仍過不了 Tier-1（262 s），同樣未發佈。

### 5.3 修正後補做與世界重編（不計入 3B 從零計時）

報告：`artifacts/timed_acceptance/stage_3b_v25_world_recompile.json`（最終版，所有修正都已生效）。中間各次重編的報告保存在 `v25_original_witness/`：

- pass1：修正 1–4 之後 2/5 通過；  
- pass2：修正 5–8 之後 4/5 通過；  
- pass3：只重編女巫；  
- 最終版：5 座全部以同一版程式碼重編。

| 世界 | 重編秒數 | W1–W9 | W8 細節 | 角色替代 |
| :---- | :---- | :---- | :---- | :---- |
| clockwork\_steampunk\_port\_01\_v25 | 137.7 | ✅ | cam\_inside=0、span 79.2 m、roofFade、VLM 4 幀乾淨 | – |
| elven\_bioluminescent\_grove\_01\_v25 | 140.8 | ✅ | cam\_inside=0、span 78.6 m、roofFade、VLM ✅ | – |
| volcanic\_obsidian\_forge\_01\_v25 | 135.5 | ✅ | cam\_inside=0、span 76.0 m、roofFade、VLM ✅ | tool\_2 熔岩提燈 → 黑曜戰斧 |
| coral\_atlantis\_lagoon\_01\_v25 | 137.2 | ✅ | cam\_inside=0、span 92.3 m、roofFade、VLM ✅ | – |
| witch\_autumn\_hollow\_01\_v25 | 135.7 | ✅ | cam\_inside=0、span 89.7 m、roofFade、VLM ✅ | tree\_primary 楓樹 → 扭曲樺樹 |

- 5 座世界全部以 AMD iGPU（ANGLE radeonsi raphael）錄製 1080p 實玩影片。  
- Unity 6000.4.9f1 `-batchmode` 抽測 2 座：steampunk、elven 都是 rc=0、cs\_errors=0（僅編譯層級，見第 7 節）。  
- 跨世界差異：5 座、10 對全部 OK（平均最近鄰距離 4.13–9.18 m，門檻 4.0 m）。  
- RAG：重建 395 筆，命中率 80%。未命中的 4 筆都是中文「木桶」查詢（理由見 5.1）。

## 6\. Phase 4 驗證

| 項目 | 結果 |
| :---- | :---- |
| `python3 -m unittest discover -s tests -v` | 164 項，OK（skipped=1：`VLM_QC_LIVE=1` 實機端點），0 失敗；在 GPU 閒置時執行（iGPU 拼圖測試會檢查 RTX 5080 是否閒置） |
| `scripts/verify_tool_call_surfaces.py` | `all_ok: true` |
| Web App `:8790`（Playwright） | 0 console 錯誤、0 HTTP 失敗；面板與 3D 預覽正常。Spellcast3D 顯示 OFFLINE（:8795 未啟動） |
| 見證畫廊 `artifacts/verification_v24_mega/index.html`（Playwright） | 5 支 1080p 影片都可播放（readyState 4、25 s、1920 寬）、2 張計時 SVG 圖表、40/40 張審計縮圖載入、0 console 錯誤；含「3B 從零原始失敗幀」區塊。AgY 舊版保存為 `index_p37_agy_previous.html` |
| 6TB 歸檔 | `scripts/archive_to_6tb.sh` 完成（19.5 GiB，增量 1 m 58 s）；`/mnt/backup6tb/3d_factory_archive/SHA256SUMS_SPOKE_B_20H.txt` 涵蓋 2504 個檔案（計時報告、畫廊、稽核、v25/t3a\_r4 世界與已發佈資產），於 6TB 端 `sha256sum -c` 全數 OK |
| Git | 本機 commit（未 push）；`scratch/` 為 12-15 既有檔案，不納入 |
| 扁平備份 | `ai-backup-edits --repo /mnt/c/ai_projects/3d-factory` → `~/Downloads/` |
| GPU | 結束時 `free_comfy_vram()`＋`gpu-lease status` 確認 RTX 5080 閒置（見文末） |

### 時間總覽（12:3x 接手後）

- 12:3x–12:59：中止 AgY、鑑識、修 RC1–RC9、bench 3/3  
- 12:59–15:47：Stage 3A 四輪  
- 15:47–18:25：Stage 3B 從零（2.63 h）  
- 18:25–19:22：3B 失敗分析、修正 1–9、補做 2 件、重編 4 次  
- 19:22 起：Phase 4

## 7\. 已知限制（照實列出）

- **3B 從零未全過**：首過 83%、從零發佈 98/100、4/5 世界在 W8 失敗。修正後只重編世界、補做缺件，沒有再從零跑一次 5 主題。  
- **3A 用了第 4 輪**，超出工單的 3 輪上限。  
- **植被品質**：仙人掌、棉白楊等樹冠走 cascade-0 低 VRAM 路徑加開放曲面清理，能發佈，但樹冠呈碎片狀，品質中等。  
- **VLM prompt 校準**使世界審計嚴格度略降（負面對照見第 4 節）。  
- **Unity 只做編譯層級驗證**：離線環境沒有 glTFast，未經同意不下載，因此未做 GLB 匯入場景驗證。  
- **Spellcast3D（:8795）未啟動**，Web App 顯示 OFFLINE；不是本人啟動的服務，未擅自啟動。  
- **英雄角色動作為空**：綁骨已修好（SkinTokens），但 kit 沒有傳入動作 prompt，`motions: []`。  
- 未下載 Playwright 瀏覽器（改用系統 Chromium）。  
- 未改動 `/mnt/c/ai_tools`、`/mnt/c/ai_models`、Hub 服務（:8080/:8082/:8770）、`drive-git-sync`、GPU 驅動與安全核心。未 `git push`。

## 8\. 收尾狀態（2026-12-17 19:27）

- `free_comfy_vram()` 已執行；`gpu-lease status`：RTX 5080 util 0%、VRAM 1046/16303 MiB（ComfyUI 常駐基線），ComfyUI 佇列閒置，無未知 GPU 程序。  
- 無殘留的驗收、Blender、Chromium 程序。:8790 Web App 與 Discord bot 不是本人啟動，未動。  
- Git：本機 commit `3baf5a2`（未 push）。本節以後續 commit 補記。

## 9\. v26 修正輪與 v26b 從零重跑（2026-12-17 晚間 → 12-18）

依 Justin 指示（先修 4 大項再從零跑 `_v26`），並同意安裝 Unity 套件。第 7 節中「英雄動作為空」「Unity 只做編譯層級驗證」兩項限制，已在本輪解決。

### 9.1 修正內容（均附測試 `tests/test_spoke_b_v26_prep.py`）

| 主題 | 修正 |
| :---- | :---- |
| **發佈 bug（重大）** | `_move_to_published` 先前複製的是修復**前**的 `asset_master.glb`：v25 英雄雖然綁骨成功，發佈檔卻沒有骨架。改為發佈最終階段 GLB，並把修復前檔保留為 `asset_master_prerepair.glb` |
| 英雄動作 | 英雄預設 `motion_prompts=["idle breathing","walk forward"]` → `generate_and_pack_multi_motion(clean_foot_sliding=True)`，失敗時改用 `rescue_difficult_character_rig`；發佈前門禁 `HERO_NO_ANIMATION`。motion3d 的 rc=3（動作已寫入，但自身 QA 標記手部／撕裂）記為 `qa_warn` 並放行；以 `merge_clips=None` 修正重複的 `_1/_2` 軌 |
| 英雄路由 | M12d（asset3d）寫死 1536 上採樣，英雄預設改走 dispatcher（`DAG_HERO_PIPELINE=m12d` 可切回） |
| 樹木 | 概念圖加上 chunky foliage 提示；先跑 1024 上採樣＋remesh 512，真的 OOM 才降級；修復時面數保留下限 0.55；開放曲面殼數上限 8 |
| 植被分類器 | `vegetation.py` 改成以詞為單位比對（v26 第一輪因 "oak" 木料被判成樹而中止，見 9.2） |
| VRAM 分級 | `1536 / 64^3 / Direct3D-S2 / X-Part / Puppeteer` 標為 `vram_tier: 24gb` |
| 發光道具 | 新增 `emissive_glow.py`：把概念圖正交投影到網格（輪廓 IoU 選軸、法線朝向遮罩），暖色像素寫入 emissive 貼圖，並設 `KHR_materials_emissive_strength 2.0`；VLM prompt 加上發光說明。範圍限燈具或熔岩類 |
| 水體 | 水面改為相對 `pz`；挖出盆地，路線、建物與網格都避開；splatmap 的 3×3 色塊改成細顆粒弧線；W8 新增水面可見檢查，並輸出 `water_view.jpg` |
| 樹與路線 | 樹冠與路線距離 ≥ max(10, 樹冠半徑＋8.5 m)，相機不再穿進樹冠 |
| 四端統一 | Web `:8790`／Discord／FastMCP `:8770`／Hermes CLI 共用 `dag_orchestrator.submit_asset_job`（單元測試以 `is` 鎖定）；`tex_size` 下限 1024；單件 `/gen3d` 也走 VRAM profile 與降級階梯 |
| Unity | 安裝 `com.unity.cloud.gltfast 6.22.0`、`ai.navigation 2.0.17`、`cinemachine 3.1.8`、`inputsystem 1.20.2`、`newtonsoft-json 3.2.2`（Justin 同意）。新增 `SpokeBWorldBuilder.cs`（glTFast 匯入、碰撞體、NavMesh bake、動畫片段統計）與 `scripts/unity_world_import_check.py`。**未安裝 URP** |
| 規格文件 | `docs/LOCAL_AGENT_3D_BENCHMARK_SPEC.md`：零雲端考題 3 題。工具數寫成 **23**（create 17＋game 6）——**此說法錯誤，見 10.5 更正：實為 28（另有 world 5）** |

### 9.2 v26 第一輪中止（照實記錄）

- `_v26` 在第 1 主題結束後中止，是我的 bug：植被判斷用子字串比對，"oak barrel／oak table" 被判成樹。  
  - 結果加了樹葉 prompt，木桶變成盆栽，VLM 判退。  
  - 兩次 OOM 也出在這裡。  
  - 世界缺木桶，因此 `FileNotFoundError`。  
- 另外發現 elm⊂helmet、oak⊂cloak、tree⊂street 等誤判。  
- 紀錄：`artifacts/timed_acceptance/stage_3b_v26_aborted.log`、`stage_3b_v26_aborted_after_theme1.json`。  
- 修正後改用 `--suffix _v26b` 從零重跑。

### 9.3 v26b 從零結果（`artifacts/timed_acceptance/stage_3b_v26b.json`）

| 主題 | 時間 | 發佈 | 首過 | OOM | 世界 | 水面 | 英雄動作 |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| clockwork\_steampunk\_port | 35.6 min | 19/20 | 19 | 0 | W1–W9 ✅ | ✅ 180 幀 | 2/2 idle＋walk |
| elven\_bioluminescent\_grove | 35.7 min | 20/20 | 20 | 2 | ✅ | ✅ 33 幀 | 2/2 |
| volcanic\_obsidian\_forge | **46.2 min** ❌ | 20/20 | 17 | 2 | ✅ | ✅ 199 幀 | 2/2 |
| coral\_atlantis\_lagoon | 32.8 min | 20/20 | 20 | 1 | ✅ | ✅ 198 幀 | 2/2 |
| witch\_autumn\_hollow | 40.9 min | 20/20 | 19 | 2 | ✅ | n/a（主題規格無水） | 2/2 |
| **合計** | **3.19 h ✅** | **99/100 ❌** | **95% ✅** | **7 ❌** | **5/5 ✅** | 4/4 ✅ | **10/10 ✅** |

- VLM 無效輸出 0、未處理例外 0；跨世界差異 OK；RAG 17/20（3 個未命中都是中文「木桶」查詢）。  
- **Unity 真實匯入**（steampunk、elven）：  
  - 兩座都是 rc 0、C\# 錯誤 0、匯入 32 件、失敗 0；  
  - NavMesh 三角形分別為 653 與 1178；  
  - 每座有 8 個動畫片段，英雄都有 idle＋walk；  
  - 各約 14 s。  
- **法杖失敗**（`steam_tesla_coil_wand_v26b`）：  
  - VLM 三輪都說缺少發光的藍色電弧環，其中一輪是 Tier-1 分離殼 8\>1。  
  - 法杖不在發光處理範圍（只處理燈具與熔岩），TRELLIS 也做不出發光電弧。  
  - 世界改用扳手替代。為保持從零計時的一致，跑的途中沒有改程式。  
- **OOM 7 次全部救回**（gen\_failed 0）：  
  - 都發生在 TRELLIS.2 VAE decode（`vae.py:_apply_plan`），由 ComfyUI journal 時間比對到資產：  
    - 樹 5 次：glow willow、ember ash ×2、staghorn、gnarled birch；  
    - 岩石 2 次：luminous crystal、moss pumpkin rock。  
  - 這符合「樹先試 1024，真的 OOM 才降 512」的設計，但門檻「OOM 0」照實判為未過。  
  - 若要歸零，樹可以直接從 512 開始，但會犧牲細節。  
- **火山主題超時 1.2 min**：3 件首輪判退後重做（3D 階段 330 s），加上 ember ash 樹兩次 OOM。  
- motion3d 對 10 隻英雄的 QA 多有手部／撕裂警告（rc=3），動作已寫入且 Three.js／Unity 都能播放，但手部品質未逐一人工檢查。

### 9.4 驗證與收尾

- 全專案單元測試 **185 項 OK（1 跳過，需真實 VLM 端點）**，在 GPU 閒置下執行。  
- 圖庫 `artifacts/verification_v24_mega/index.html` 已重建；Chromium 實測 71 張圖 0 張破圖、8 支影片、0 個 console 錯誤，含 v26b、水面截圖、Unity 段落。  
- 6TB：`scripts/archive_to_6tb.sh` rsync 完成；新增 `/mnt/backup6tb/3d_factory_archive/SHA256SUMS_SPOKE_B_V26B.txt`（2522 個檔：v26b worlds／kits／published、timed\_acceptance、gallery），`sha256sum -c` 對 6TB 與本機來源兩邊都通過。

## 10\. P3-9 FinalLock（2026-12-18 上午）：0 OOM 輪廓預判、法杖冷色發光、HUD 初值、28 工具與 M18 v2 考卷

依 Justin 工單，不重跑 5 主題，只驗證受影響項目，加上火山單主題計時。

### 10.1 上採樣 OOM 輪廓預判（`dispatcher.upsample_precheck`）

- **範圍**：樹木類，加上岩石／晶石類（新增 `vegetation.is_rock_like`，詞級比對；stone／obsidian 是材質字，不算）。  
- **方法**：在 3D 生成前讀 `concept_rgba.png` 的 Alpha 遮罩。填滿率 ≥ 0.38、高寬比 ≤ 1.05、遮罩內 Canny 邊緣密度 ≥ 0.20 三項都成立，就直接走 512（無 cascade），否則照常走 1024。kit 的 `stage_log` 新增 `precheck_512` 與 `oom_assets`，供事後稽核。  
- **校準**：OOM 標籤由 ComfyUI journal 的 OOM 時間比對到下一個寫出的 raw GLB。  
  - 調參集（v26b 100 件）：範圍內 17 件，**命中 6/6、誤判 3**。  
  - 保留集（3A r1–r3、v25、v26，只算實際跑過 1024 的 184 件）：範圍內 16 件，**命中 1/1、誤判 4**。  
- **工單指定的周長²／面積（compactness）與碎片度**：有計算並記錄，但**沒有分辨力**，不納入判斷。棕櫚樹 C=49 沒 OOM，晶石 C=1.6 反而 OOM。  
- **限制（照實列出）**：  
  - 同一張概念圖不一定每次都 OOM：v25 晶石 OOM、v26 同一張圖沒 OOM；v26 垂柳沒 OOM、v26b 垂柳 OOM。所以這是「高風險區」，不是保證。  
  - 範圍外的 OOM（柵欄、架子、英雄、壓力錶架，保留集 7 件）從輪廓預測不到，仍靠 `run_3d_with_fallback` 降級救回。  
  - 誤判的代價：見 10.3，鐵木樹被送去 512 後碎成 25 殼，首輪 Tier-1 被退。  
- 也查過 ComfyUI TRELLIS2 節點有沒有自動的 token 上限：程式註解有提到，但這版沒實作，`vae.py` decode 也沒有分塊參數。`ai_tools` 唯讀，沒有修改。

### 10.2 魔法／冷色發光（`emissive_glow.py`）

- **發光意圖**：`MAGIC_NOUNS`（wand／staff／scepter／coil）**加上** `ENERGY_WORDS`（glow／arc／electric／energy／mana／arcane…），兩者同時出現才算。copper coil pipe、staff room table 不會觸發。  
- **投影**：`concept_projection_emissive(mode="bright")` 取任意色相的高飽和亮色（s \> 0.45、v \> 0.55）寫入 `emissiveTexture`。概念圖另加提示：發光部分畫粗、畫亮、高對比。  
- **法杖實測**：`steam_tesla_coil_wand_v26b`，同 prompt、同 seed 3571，經單件 kit 走完整產線，116 s 首輪就 PUBLISHED。  
  - Tier-1：G1–G5、G8、G9 PASS；G6 WARN；G7 SKIP（沒有骨架）。  
  - Tier-2 VLM：confidence 0.95，defects 為空。  
  - emissive：bright 投影、IoU 0.763、projected\_ratio 0.033；發佈的 `asset_master.glb` 含 `emissiveTexture`＋`KHR_materials_emissive_strength`。  
  - **這是 v26b 跑完後補做的，不算 v26b 從零首過。** 若補計，v26b 為 100/100 發佈，首過仍是 95。  
- 五主題中會觸發新魔法意圖的有：法杖、紫晶月杖、龍焰杖、海螺權杖、蓮花杖。

### 10.3 火山單主題從零計時（`--suffix _v26c --only volcanic`，`artifacts/timed_acceptance/stage_3b_v26c.json`）

| 項目 | 目標 | 結果 |
| :---- | :---- | :---- |
| 耗時 | ≤ 42 min | **41.96 min ✅**（v26b 是 46.2 min） |
| 發佈 | 20/20 | **20/20 ✅** |
| OOM | 0 | **0 ✅**（ComfyUI journal 同時段 0 筆 OutOfMemoryError） |
| W1–W9 | 全過 | **全過 ✅**（W8 `water=True(201f)`、VLM 乾淨；W9 已改掃 `index.html`） |
| 首過 | — | 17/20（85%）。首輪判退的 3 件：鐵木樹 Tier-1 `disconnected_shells 25 > 8`（預判誤判走 512 的代價）；武器架、龍紋寶箱為 VLM 退件。重試 1 輪全數發佈 |
| 英雄 | idle＋walk | 2/2 ✅ |
| Unity | 真實匯入 | rc 0、C\# 錯誤 0、匯入 32 件、失敗 0、英雄有動畫 ✅ |

- 預判送去 512 的有：灰燼樹（v26b OOM 兩次）、鐵木樹（誤判）。  
- 龍焰杖同時有暖色與魔法意圖，走 warm 投影（projected\_ratio 0.111）。  
- 時間只比上限少 2 秒，餘裕很小，照實記錄。

### 10.4 HUD 第 0 幀

- `index.html` 的任務列初值改成 `Loading quest...`，工具列改成 `Tool 1/2/3`。載入 manifest 後改為本主題的守護者名稱，以及由 asset\_id 產生的工具名（`tool_display_label`，例如 Obsidian War Axe）。  
- 舊的「Moss Chest／East Ruins」任務字串改成 `${relicSpeaker}`。  
- 舊版 W9 只掃 `cozy_rpg_app.js` 與 `assembled_scene.json`，**沒掃 `index.html`**，所以這個殘留一直沒被抓到。現已加入掃描，並加上 Cat Knight／Village Plaza／Moss Chest／East Ruins 等字串。v26c 世界第 0 幀已確認為 `Loading quest...`，W9 PASS。

### 10.5 28 個 MCP 工具與零雲端冒煙

- **更正**：第 9 節寫的「23 個，不是 28」是錯的。repo 一直都註冊 28 個（create 17＋game 6＋world 5），`verify_tool_call_surfaces.py` 也是以 28 驗收。  
- **新發現的真缺口**：沒有任何 Python 環境能真正把這些 server 跑起來。ai\_env 沒有 fastmcp；gateway venv 有 fastmcp 卻沒有 numpy／trimesh，原本的驗證只在 gateway venv **列出工具名稱**。  
  - 處理方式：建立 repo 內隔離的 `.venv-mcp`（`--system-site-packages` 共用 ai\_env 的 numpy／trimesh／cv2），從 PyPI 安裝 `fastmcp==4.1.8`。gateway 鎖定的 4.2.7 需要 Python ≥ 3.11，ai\_env 是 3.10。ai\_env 本身沒有變動，pydantic 仍是 2.13.4。`.venv-*/` 已在 `.gitignore`。  
- **新增 `scripts/local_zero_cloud_smoke.py`**：以真正的 MCP stdio 傳輸（`python -m src.mcp_servers.<server>`）逐一 call\_tool 全部 28 個工具。參數用真實已發佈資產；`agent_bridge_rpc` 連的是現場啟動的 Godot 4.7.2 headless AgentBridge。  
  - 零雲端守門：server 程序以 `sitecustomize` 掛 `sys.addaudithook`，攔截非 loopback 的 `socket.connect`／`getaddrinfo`，並把 proxy 指向 `127.0.0.1:9`。  
  - 負面對照：連 1.1.1.1 與 pypi.org 都被擋下並記錄，連 :8082 正常。  
- **結果**（`artifacts/smoke_p39/local_zero_cloud_smoke_report.json`）：  
  - **28/28 工具 OK、`:8082 llm-local/iq3s` OK、Hermes CLI（list／qc）OK、非 loopback 連線 0 次 → `all_ok: true`**。  
  - 第一次跑是 27/28：我的冒煙參數把 jumps 鍵名寫錯（`end_y`），考卷 v2 的同一處也一起更正成 `check_jump_kinematics` 的參數。  
  - 第一次也發現：工具回傳 `ok:false`／`passed:false`（128 m 小世界 NavMesh 不可達）會被誤判為成功。已改為一併檢查內層回傳；世界改用預設 512 m 後 W1–W6 全過。  
  - 其中 `submit_theme_kit` 與 `extract_video_mocap` 是以 `dry_run=True` 呼叫（前者完整跑一次要 40 分鐘，後者需要影片），屬於「介面可呼叫」層級，不是完整生產。  
- `verify_tool_call_surfaces.py` 改用 `.venv-mcp`，並實際呼叫 world `plan_world_blueprint`：`all_ok: true`、28 個工具。  
- Hub `:8770` gateway 的 `/mcp/create`、`/mcp/game` 目前對應的是 `ai_tools` 下的 Blender／Godot MCP，不是這 28 個工具。要掛上 gateway 屬於 Hub 設定，依工單不能動 `:8770`，留給 Justin 決定。

### 10.6 考卷 v2（`docs/LOCAL_AGENT_3D_BENCHMARK_SPEC.md`）

- 新增**題 4（40 分，必考）**：在 Treasure Ruins 3D 二選一實作移動平台跳躍或射線開關，並修好考官植入的 B1／B2／B3 座標或穿牆 Bug。  
  - 驗收：`validate_preflight_physics` 數學預檢（必須明確傳入 `v_jump=5.5`、`g=15.0`，`h_apex ≈ 1.008 m`）；`audit_p26b.py` Gate 1–4（Godot 4.7.2 headless＋Three.js 雙端參考路線勝率 100%、AST 常數一致、擾動通關）；`run_deterministic_gates`；Unity `verify_unity.py`。  
- 新增**防鬼打牆效率門檻**：輪數上限依題為 20／25／25／35，Token 上限為 400k／600k／600k／900k。超過扣分，超過 1.5 倍判 0。Token 上限是初值，第一次 M18 正式考完要依實測重新校準。  
- 題 3、題 4 都要求 Godot 4.7.2＋Three.js r187＋Unity 6000.4.9f1 三引擎驗收。滿分 140，通過線 112，且題 4 至少 28 分。

### 10.7 其他發現

- 2026-12-18 08:25 左右，v25／v26b 共 10 座世界的 `witness/walkthrough_threejs.mp4`、`index.html` 被改名成帶編號的 `walkthrough_threejs<N>.mp4`／`index<N>.html`。**不是本產線所為**，看起來是外部手動整理。我沒有改回原名；圖庫改為原檔名不存在時以 glob 找編號檔，12 支影片都能播放。6TB 上原檔名的版本仍在。

### 10.8 驗證與收尾

- 全專案 `python3 -m unittest discover -s tests -v`：**199 項 OK（1 項跳過，需真實 VLM 端點）**。新增 `tests/test_spoke_b_p39_final_lock.py`，共 14 項。  
- 圖庫：Chromium 實測 78 張圖 0 張破圖、12 支影片、0 個 console 錯誤；新增 P3-9 區塊（法杖前後對照、QC sheet、28 工具冒煙表）。  
- 6TB：`scripts/archive_to_6tb.sh` 完成；新增 `SHA256SUMS_SPOKE_B_P39.txt`（1274 個檔：v26c、法杖補做、smoke\_p39、timed\_acceptance、圖庫），6TB 與本機來源兩邊都驗證通過。

### 10.9 Hub `:8770` 正式掛載與 Claude Code 資料夾信任（2026-12-18 上午，Justin 批准）

**掛載 28 個工具**（`/mnt/c/ai_tools/mcp-gateway/gateway.py`）

- **備份**：`gateway.py.bak_p39_3dfactory`（與原檔 sha256 相同）、`profiles.bak_p39_3dfactory.tgz`。  
- **還原**：`cp gateway.py.bak_p39_3dfactory gateway.py && systemctl --user restart mcp-gateway`。  
- **新增路徑**：`/mcp/3d_create`（17）、`/mcp/3d_game`（6）、`/mcp/3d_world`（5）。後端是 `3d-factory/.venv-mcp/bin/python -m src.mcp_servers.<x>_server`，`cwd` 為 repo；每個 client 一個實例，閒置 600 s 後回收。稽核沿用既有的 AuditMW。  
- **新增 profile**：`profiles/claude-local.3d_factory.json`、`profiles/pi-local.3d_factory.json`（knowledge＋3 組）。這兩個 launcher 是直接讀 profile 檔，程式不用改。hermes-local／omp-local 的 profile 清單寫死在 launcher 裡，hermes 的 MCP servers 又是全域設定，加進去可能讓既有 profile 一起載入這些工具，所以本次不接。  
- **安全補強**：既有 `/mcp/create`、`/mcp/game` 都在 agent-exec 沙箱內執行，但這 3 組 server 以 justin 身分執行，而且接受任意路徑參數，沙箱內的 Agent 可能藉此寫到沙箱外。因此新增 `SpokeBGuardMW` 限制路徑、ID 與 host（規則見考卷第 2 節）。  
  - 離線測了 10 組規則，合法放行、越界與 `../` 都被擋下。  
  - 實機測試：`export_3d_print_stl` 寫到 `src/evil.stl` 被擋，檔案確認沒有產生；`agent_bridge_rpc` 連外部 IP 被擋。兩筆都有寫入稽核。  
- **重啟驗證**：`systemctl --user is-active mcp-gateway` → `active`。  
  - 既有 knowledge 4、create 10、game 4、desktop 14、web-read 8 個工具，重啟前後清單完全相同。  
  - 新路徑列出 17／6／5 個工具。  
  - 經 HTTP 實際呼叫 `search_3d_assets`（ok、3 筆）、`solve_spatial_layout`（converged）、`plan_world_blueprint`（`planner_source: llm-local/iq3s`），都成功。  
- **順手修掉的既有 bug**：`world_planner` 呼叫 `:8082` 時沒有關閉 thinking，且上限只有 450 token／8 s，所以**一直都會逾時，並靜默回退成決定性語意**（`planner_source: deterministic_fallback_offline`）。這次在 gateway 實測時看到才發現；10.5 的冒煙雖然 28/28，其實也是回退的結果。已改成 `enable_thinking: false`、1024 token、60 s，並加上測試鎖定。重跑 stdio 冒煙：28/28、`world_planner_source: llm-local/iq3s`。

**`~/.local/bin/claude-trust-projects`**

- **用途**：掃描 `/mnt/c/ai_projects/` 第一層子資料夾（略過隱藏資料夾、symlink 與檔案），把 `~/.claude.json` 的 `projects[path].hasTrustDialogAccepted` 設為 true。  
- **安全機制**：  
  - 寫入前備份成 `~/.claude.json.bak.<ts>`，以暫存檔原子取代並保留 600 權限。  
  - 寫入後逐欄比對，除了目標欄位外其他都沒變；比對不符就自動從備份還原。  
  - 偵測到 Claude Code 行程時拒絕寫入（除非加 `--force`）。  
  - 另有 `--dry-run`，以及 `--include-root`（連 `/mnt/c/ai_projects` 本身也設為信任）。  
- **dry-run 結果**：20 個子資料夾中，16 個會新設為信任，4 個本來就已信任。偵測到 5 個 Claude Code 行程，所以實際寫入要等 session 全部結束後由 Justin 手動執行。執行前後 `~/.claude.json` 的 sha256 不變，也沒有產生備份檔。  
- **要注意的發現**：工單點名的 `3d-factory`、`workstation_ops`、`agent-autonomy-lab` **原本就已經是信任狀態**。如果開這三個專案時仍跳出「不安全」，原因不在這個欄位。可能的方向是網頁版（雲端 session 透過 Remote Control 使用本機資料夾）另有一份資料夾清單，由桌面 App 的「Settings → Claude Code → Remote Control」管理，這點沒有實際驗證。這個腳本能解決的，是其他子資料夾和未來新 Spoke 第一次開啟時的信任提示。  
- **`init-gdrive-sync`**（`~/.local/bin/init-gdrive-sync`，唯讀檢查，未修改）：**不適合**接在信任腳本結尾。  
  - 它必須在單一 Git repo 內執行，並帶 Drive 資料夾名稱。  
  - 它會改 `.gitignore`、設定 `core.hooksPath`，並裝上會自動 `git push origin HEAD` 的 post-commit hook。  
  - 它會寫 `drive-git-sync` 的 systemd 單元。  
  - 這和「不 push」、「drive-git-sync 等 Justin 手動授權」兩項規則衝突。