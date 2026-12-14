# **商用遊戲級 3D 程序化大世界生成管線深度工程架構（Spoke B M-D｜2025–2026 開源基準）**

要在單機工作站（AMD Ryzen 9 9950X ＋ 64GB DDR5 RAM ＋ NVIDIA RTX 5080 16GB ＋ AMD Radeon AI PRO R9700 32GB ＋ AMD iGPU renderD129）上，穩定產出真正可用於商用遊戲開發的 3D 程序化大世界，最核心的工程決策是徹底剝離「語意規劃」與「空間幾何計算」的職責  
1  
。2026 年 NeurIPS 論文 *WorldCoder-Bench*（arXiv:2606.01869）實證指出，單靠純視覺檢查代理審核 3D 場景，會將高達 45.6% 具嚴重缺陷的產出誤判為通過  
1  
。本架構以 Spoke B 既有底座（/mnt/c/ai\_projects/3d-factory）為核心，設計四層確定性生成管線：由 R9700 常駐的本地 Qwen3.8-27B 僅負責將自然語言編譯為符合統一公制尺度契約（Metric Scale Registry）的結構化世界藍圖 world\_blueprint.json；隨後由純 CPU 無頭 **Blender 4.5.17 LTS Geometry Nodes** 執行縱坡受限道路樣條、階梯式覆寫地形整平墊層（Hierarchical Overwrite Flattening Pads）、統一連續法線分塊與碰撞網格輸出；再經由本地嵌入式 **LanceDB（**assets\_3d.lance**）** 實作「先檢索後生成（Retrieve-Before-Generate）」的嚴格公制裝配與 RTX 5080 gpu-lease 階段式補件；最後部署至 **Godot 4.7.2**、**Three.js 0.187.0** 與 **Unity 6000.4.9f1**，搭配分塊全域 NavMesh、LOD0–LOD2＋Octahedral Impostor 效能優化、六道確定性品管閘門（W1–W6）及 AMD iGPU 無頭漫遊錄影完成閉環見證  
1  
。  
在針對 512 m × 512 m（64 塊 64 m × 64 m Chunks、8 棟臨路建築與 2,500 棵林木）合成起伏地形執行的數值模擬驗證中，本架構之雙向 Lipschitz 縱坡包絡投影可將主幹道最大縱坡從原始地形的 25.09% 嚴格壓限至 8.0000%，三階段階梯式覆寫則將建築地基四角高差從最高 2.411 m 收斂至 0.000000 m（對主幹道車行面最大擾動僅 0.055 mm），切塊前凍結全域法線使相鄰區塊法線接縫誤差從 8.1833° 降至 0.000001°，且植被排除遮罩達成道路、門廊與建築違規皆為 0  
3  
。依據本報告針對同規模城鎮所建構的參數化資源預算模型〔推估〕，導入實例化批次與八面體公告板後，同屏 Draw Calls 可由 5,706 降至 115（降幅 98.0%），KTX2 壓縮執行期 VRAM 約 1,405 MB（1.37 GB），雙工頭無頭建置尖峰系統記憶體約 26.3 GB / 64.0 GB（保留 37.7 GB 餘裕）  
3  
。  
落地時必須正視三項關鍵技術與版本邊界：第一，2026 年備受矚目的騰訊 *WorldClaw*（arXiv:2608.05248）截至 2026 年 8 月公開評測仍未釋出程式碼或權重，且後續亦無公開下載，本管線僅汲取其架構模式，所有執行層皆改以 100% 離線開源工具實作  
4  
；第二，**Godot 4.7.2** 原生 glTF 匯入器仍拒收 KHR\_draco\_mesh\_compression 與 EXT\_meshopt\_compression，且核心尚未內建 KHR\_materials\_variants，全線必須維持「未壓縮 Master .glb 供 Godot/Unity ＋ Meshopt/KTX2 .web.glb 供 Three.js」的雙軌資產契約  
1  
；第三，**Unity 6000.4.9f1** 的 URP 尚未內建原生 AgX 色調映射（官方遲至 2026 年 10 月 Unity 6.7 Beta 6000.7.0b1 才合入），跨引擎光影一致須以 Full Screen LUT Renderer Feature 補齊  
8  
。  
下表總結整套四層管線與工作站四條異質運算通道的硬體隔離分工與檔案契約，確保 LLM 推論、3D 資產生成與離屏視覺 QA 互不搶佔資源  
1  
：

| 管線層級 | 專屬硬體運算通道 | 核心執行引擎與演算法 | 輸出標準化產物契約 |
| :---- | :---- | :---- | :---- |
| **Stage 1：語意世界規劃與拓撲實例化** | AMD R9700 32GB（:8082 LLM）＋ Ryzen 9 9950X CPU | 雙階段意圖抽取／藍圖規劃、Metric Scale Registry、A\* 坡度懲罰路網、OBB 地塊切分 1 | world\_blueprint.json、kit\_manifest.json、lighting\_preset.json 2 |
| **Stage 2：地形整平、分塊與空間貼地** | Ryzen 9 9950X ＋ 64GB DDR5 RAM（純 CPU，上限 2 重型並發） 1 | 無頭 Blender 4.5.17 LTS Geometry Nodes（三階覆寫墊層、Set Mesh Normal 統一法線、64 m Chunks）、spatial\_solver＋BVH Raycast、CoACD 凸分解 1 | 64 塊 chunk\_\*.glb、terrain\_height\_rf.exr、\-colonly 碰撞體、scatter\_instances.json 14 |
| **Stage 3：資產 RAG 裝配與批次補件** | 9950X（LanceDB 嵌入式）＋ RTX 5080 16GB（gpu-lease 獨佔排程） 1 | LanceDB assets\_3d.lance 混合檢索（≥ 0.82 直接復用）、kit\_generator.py 階段式補件、LOD0–LOD2 與 Octahedral Impostor 烘焙 1 | 雙軌 master.glb／web.glb（KTX2/Meshopt）、Impostor 圖集、綁骨 NPC 與動作庫 1 |
| **Stage 4：多引擎部署與無頭見證品管** | AMD iGPU renderD129（離屏視覺 QA／錄影）＋ RTX 5080（60fps 壓測） 1 | recast-navigation WASM ＋ Godot NavigationServer3D 分塊烘焙、W1–W6 閘門、Xvfb Vulkan／Playwright image2pipe 漫遊錄影 1 | Godot 4.7.2／Three.js 0.187.0／Unity 6000.4.9f1 專案、1080p 見證 MP4、SHA-256 憑證 1 |

## **一、統一公制尺度契約與語意城鎮／生物群落分區（Metric Scale & Semantic Zoning）**

### **1.1 2025–2026 開源大世界與佈局前沿基準評析**

2025 至 2026 年間，3D 程序化世界生成已從早期依賴隨機噪聲或純生成模型的脆弱流程，收斂至「大型模型負責高階語意與拓撲約束 ＋ 確定性幾何求解器負責物理落地 ＋ 檢索與模組化管線負責局部細節」的混合範式  
10  
。將六組代表性前沿基準與遊戲業 PCG 標準逐一對照其開源授權與單機可落地性，可清楚界定本管線應直接復用與應嚴格迴避的元件：

| 參考基準與時間 | 核心架構機制 | 開放原始碼／硬體可行性 | 本管線直接汲取之設計模式 | 關鍵限制與工程規避策略 |
| :---- | :---- | :---- | :---- | :---- |
| **Infinigen / Infinigen Indoors ＋ ProcFunc**（2023–2026） 20 | 全程序化 Blender 節點資產與五類約束語言（對稱、空間關係、數量、物理、可達性）；2026 年 *ProcFunc* 封裝為可組合 Python 抽象函式 20 。 | **BSD 授權開源**，【純 CPU 現在可做】(commercial\_clean) 21 。 | 汲取其階層式約束求解順序（地塊規劃 → 大型結構 → 細節道具）與五類空間約束 DSL，並延續 Blender 節點化地形與生態思維 2 。 | 原生面向靜態視覺合成資料集，缺乏遊戲級碰撞體、LOD 與 Draw Call 預算控管 23 ；須另接 CoACD、LOD 簡化與 MultiMesh 批次化。 |
| **InfiniDream**（arXiv:2610.26853，2026 年 10 月） 24 | 於 Infinigen 之上引入符號約束資產生成與 Director/Composer/Critic 代理，於 100 物件與 20 場景任務展現感知指標提升 24 。 | GitHub 開源（論文 CC BY 4.0），但開源 Qwen 後端（vLLM ＋ Qwen Code 0.25.3）官方標記為實驗性質且未經端到端實機驗證 25 。 | 借鏡其「符號化參數接口（避免讓 LLM 直接修改整份龐大節點程式碼導致精確度崩壞）」與 STRICT=1 放置門禁設計 25 。 | 單場景線上重寫節點耗時 1.5–4 小時（基準場景 20–60 分鐘）且依賴雲端 Claude 25 ；本管線改以預封裝穩定節點群組供本地模型填寫 JSON。 |
| **WorldClaw**（騰訊 Hunyuan3D，arXiv:2608.05248，2026 年 8 月） 4 | 三階段由粗到細流程：![][image1]（拆為意圖分析與場景規劃代理）→ ![][image2]（區域感知高度場）→ ![][image3]（散佈資產走 3D 程式碼、主體走生成模型）；輸出 RGB / Instance / Normal / Depth 四通道閉環修正 10 。 | **僅論文與展示頁**，截至 2026 年 8 月公開評測仍無開源程式碼或權重 4 。 | 完整採納其「意圖抽取不擅自腦補 vs. 規劃代理補全」雙代理分離、散佈植被走程序化程式碼／關鍵地標走資產庫分流，以及四通道診斷渲染契約 10 。 | 無法直接部署運行 4 ；改由本機 R9700 Qwen3.8-27B、Blender 4.5 GN 與 LanceDB 自研等價確定性管線。 |
| **SceneOrchestra**（ECCV 2026，arXiv:2604.19907） 18 | 以兩階段訓練＋交錯蒸餾讓編排器一次輸出「完整工具呼叫軌跡（Full Tool-Call Trajectory）」，免除每擺一件物體就渲染審查一次的高延遲迴圈 18 。 | 專案頁與 GitHub 倉庫已建立（yunhe24/sceneorchestra） 18 。 | 汲取其單趟完整軌跡規劃（One Planned Rollout）哲學：Qwen3.8-27B 一次產出完整世界藍圖與區域裝配指令，將渲染審計收斂至關鍵里程碑 18 。 | 訓練與評測集中於室內房間場景 18 ；戶外開放世界須將工具軌跡改接地形整平、道路樣條與分區求解器。 |
| **HOG-Layout**（CVPR 2026，arXiv:2604.10772）與 **GTA**（arXiv:2611.23727） 19 | HOG-Layout 建立父子階層圖，VLM 僅預測平面 XY 座標，Z 軸由父物體與尺寸自動推算，並支援 plan/add/delete/move 編輯 19 ；GTA 以遞迴 Holon 樹支援平行自頂向下分解與自底向上裝配 35 。 | CVPR 2026 公開論文，檢索與編輯介面模組化程度高 19 。 | 強制貫徹「LLM/VLM 禁止輸出絕對 Z 軸高度」原則：所有建築與道具僅給定平面關係與朝向，高程 100% 委由整平墊層與向下 Raycast 鎖定 19 。 | HOG-Layout 預設平地室內地板；戶外起伏地形須將「父平面」升級為第 2 節之整平墊層與高度場表面。 |
| **MajutsuCity**（CVPR 2026）與 **遊戲業 PCG 標準** 11 | MajutsuCity 採四階段語言驅動城鎮與五項原子編輯，論文報告佈局 FID 較 CityDreamer 降 83.7%、較 CityCraft 降 20.1% 37 ；遊戲業 PCG 採坡度懲罰 A\* 尋路、Catmull-Rom 樣條與 OBB 地塊切分 11 。 | 遊戲業標準 PCG 演算法 100% 純 CPU 確定性開源實作，【純 CPU 現在可做】 11 。 | 作為本管線的幾何骨幹：以 A\* 坡度懲罰生成主幹道／支道、沿路切分 OBB 建築地塊、以 4 m × 3 m 模組網格與門廊退縮鎖定空間 11 。 | 需將自然地形坡度與地塊深度耦合，避免在過陡斜坡硬切大墊層導致失真填挖土方 42 。 |

### **1.2 統一公制尺度契約（Metric Scale Registry）**

遊戲環境美術製作與外包規範長期指出，個別資產的尺度或紋素密度（Texel Density）誤差在單獨檢視時幾乎不可見，一旦並排擺在同一條街道上便會立即顯露廉價拼湊感與物理卡死  
40  
。延續 Spoke B 既有跨引擎轉換標準（Blender Z-Up 匯出經 Rx(-90°) 轉為 glTF 2.0／Godot／Three.js 右手系 Y-Up，1 單位 \= 1.0 公尺）  
1  
，本管線於 src/world\_factory/metric\_registry.json 鎖定全專案公制尺度基準，涵蓋遊戲業通行建築／角色指標以及本架構所建議之嚴格自動化公差契約：

| 空間／資產類別 | 強制公制尺度基準 | 網格對齊與樞軸規則（Pivot Rule） | 物理與導航保護意圖 |
| :---- | :---- | :---- | :---- |
| **玩家／人形 NPC 基準** | 身高 1.70–1.80 m（標準基準 1.80 m）、膠囊半徑 0.45 m、視點高度 1.50–1.70 m 1 。 | 樞軸位於腳底中心 min\_y \= 0.0（Blender min\_z \= 0.0），面向標準前向 1 。 | 作為全場景比例尺與所有門洞、街道及 Recast NavMesh 侵蝕半徑的唯一母數 44 。 |
| **模組化建築系統** | 預設 4.0 m（寬）× 3.0 m（高）牆段模數（次級對齊 0.5 m），牆厚 0.25–0.30 m，標準樓層淨高 3.0–4.0 m 40 。 | 模組牆件樞軸固定於底面同側網格角點；獨立建築樞軸位於地基中心 z \= 0，且向下延伸 0.8–1.5 m 基礎裙牆（Foundation Skirt） 40 。 | 確保不同批次產出之牆、窗、屋頂無縫拼接，且地形微坡邊緣絕不漏縫懸空 40 。 |
| **門廊、階梯與淨空** | 單開門淨寬 ≥ 1.25 m、淨高 ≥ 2.20 m（主出入口依 Double-Size Rule 採雙開 ≥ 2.50 m × 2.60 m）；階梯踏高 ≤ 0.18 m、踏深 ≥ 0.30 m（坡度 30°–35°）；門前淨空退縮 ≥ 3.0–3.5 m 1 。 | 門檻與墊層高差 ≤ 0.12 m（超過自動補階或緩坡），門前標記獨立 door\_apron 禁區 OBB 1 。 | 在 Recast cs \= 0.25 m 兩側各侵蝕 0.50 m 後，1.25 m 門洞仍保有 ≥ 0.25 m 連通縫，確保 100% 門廊導航可達 3 。 |
| **城鎮道路與廣場** | 參考遊戲地形工具標準（如 Terrain Designer 預設）：主幹道寬 6.0–8.0 m（最大縱坡 ≤ 8% ≈ 4.57°）、支道寬 3.5–4.5 m（最大縱坡 ≤ 14% ≈ 7.97°）；中央廣場直徑 36–48 m；道路淨空高 ≥ 3.2 m 1 。 | 樣條控制點採公制世界座標，兩側預留 2.5 m 路肩排除緩衝帶（僅允於路緣外側放置路燈、招牌與長椅） 3 。 | 徹底杜絕狹窄死路與角色會車卡死，並提供清晰的視覺動線層級 42 。 |
| **街道與互動道具** | 路燈高 3.2–4.0 m；寶箱 0.9 × 0.6 × 0.65 m；木桶／箱子 0.65–1.0 m；長椅座高 0.45 m；喬木高 6.0–14.0 m、最小間距 6.0 m 1 。 | 底面中心樞軸 min\_z \= 0.0；禁止引擎端非均勻縮放，本管線契約建議將等比微調容許範圍嚴鎖於 \[0.85, 1.15\] 1 。 | 徹底消除 AI 資產「寶箱比門大」或「矮樹放大十倍貼圖糊化」的比例失真 1 。 |
| **紋素密度與 PBR 契約** | 環境與建築鎖定 10.24 px/cm（即 1024 px/m，本管線契約建議容許誤差 ±15%），主角與近距互動道具最高 20.48 px/cm；材質遮罩統一 ORM 打包（R=AO, G=Roughness, B=Metallic） 1 。 | UV0 零重疊（2048 px 貼圖 padding \= 6 px），法線貼圖統一 OpenGL Y+，Albedo 為 sRGB、Normal／ORM 為 Linear 1 。 | 消除街道上相鄰建築貼圖銳利度突變，並統一三大引擎著色器解讀行為 40 。 |

### **1.3 自然語言 → 結構化世界藍圖的確定性編譯架構**

整合 *WorldClaw* 的雙代理意圖／規劃分離  
10  
、*SceneOrchestra* 的單趟軌跡輸出  
18  
與 *HOG-Layout / GTA* 的父子階層解耦  
19  
，本管線於 R9700 32GB（127.0.0.1:8082，Qwen3.8-27B）與 9950X CPU 之間建立六步驟確定性藍圖編譯流程，刻意剝奪 LLM 直接輸出任何 3D 絕對座標 ![][image4] 與旋轉角的權限，使其專注於高階語意與拓撲設計  
1  
：

1. **意圖抽取代理（R9700 LLM，**temperature \= 0.1**）**：嚴格只萃取使用者文字中明述的生物群落、建築文化、關鍵地標、任務點數量、NPC 職業與光影氛圍，不擅自腦補衝突約束  
2. 10  
3. 。  
4. **語意分區與軌跡規劃代理（R9700 LLM，JSON Schema 約束解碼）**：補齊完整世界拓撲，輸出生物群落分布權重、關卡泡泡圖（Bubble Map：西門入口 → 主幹道 → 中央廣場 → 鐵匠鋪／酒館／神殿 → 任務寶箱區 → 東門出口）  
5. 51  
6. 、各建築語意角色與預期公制地塊規模、NPC 巡邏節點語意、lighting\_preset.json 氛圍設定，以及統一風格詞的 kit\_manifest.json  
7. 2  
8. 。  
9. **區域感知基礎高度場生成（9950X 純 CPU，固定** world\_seed**）**：依據生物群落 Voronoi 權重遮罩與 Domain-Warped 多八度 fBm 生成 513 × 513 浮點高度場（512 m × 512 m，格距 1.0 m），於中央廣場預留基準平台並於世界邊界建立自然山嶺或水域圍欄  
10. 3  
11. 。  
12. *坡度懲罰 A 最小代價路網搜尋（9950X 純 CPU）*\*：在基礎高度場上以坡度與水體懲罰作為邊權重：  
13. ![][image5]  
14. 自動尋找連接城門、中央廣場與各地標的最自然主幹道與支道，並以 Catmull-Rom 樣條重採樣平滑平面彎道曲率  
15. 41  
16. 。  
17. **沿路 OBB 建築地塊切分與門廊定向（9950X 純 CPU）**：沿道路樣條切線與法線於道路兩側配置建築 OBB 地塊（主幹道預留 3.5 m 門前退縮，支道預留 2.5 m；大型街區採 OBB 短軸遞迴切分）  
18. 3  
19. ，自動計算朝向道路的 door\_apron OBB 與對應路面基準墊層高程 z\_pad \= z\_road \+ 0.12 m  
20. 3  
21. 。  
22. **藍圖凍結與雜湊簽章（9950X 純 CPU）**：將上述確定性拓撲、樣條控制點、地塊清單、植被規則與 NPC 名冊寫入不可變 world\_blueprint.json 並計算 SHA-256，作為下游 Blender Geometry Nodes、LanceDB RAG 與三引擎匯入器的單一真相來源。

以下為鎖定實作之 world\_blueprint.json 核心結構契約：

```json
{
  "schema_version": "world_blueprint.v1.0",
  "world_id": "embervale_crossroads_01",
  "world_seed": 20261214,
  "license_profile": "commercial_clean",
  "metric_grid": {
    "world_size_m": [512.0, 512.0],
    "vertex_spacing_m": 1.0,
    "chunk_size_m": 64.0,
    "chunk_grid": [8, 8],
    "elevation_range_m": [0.0, 32.0]
  },
  "terrain_biomes": [
    { "id": "town_core", "center_xy": [256.0, 256.0], "radius_m": 110.0, "roughness": 0.15, "splat_layer": "cobble_dirt" },
    { "id": "pine_forest", "center_xy": [140.0, 380.0], "radius_m": 220.0, "roughness": 0.45, "splat_layer": "forest_moss" },
    { "id": "rocky_ridge", "center_xy": [420.0, 120.0], "radius_m": 160.0, "roughness": 0.78, "splat_layer": "granite_scree" }
  ],
  "plazas": [
    { "id": "central_plaza", "center_xy": [256.0, 256.0], "radius_m": 22.0, "falloff_m": 10.0, "target_z_m": 14.20 }
  ],
  "roads": [
    {
      "id": "main_east_west",
      "tier": "main",
      "width_m": 6.0,
      "falloff_m": 5.0,
      "max_grade_pct": 8.0,
      "shoulder_keepout_m": 2.5,
      "control_points_xyz": [[40.0, 256.0, 11.4], [148.0, 284.0, 13.1], [256.0, 256.0, 14.2], [364.0, 228.0, 13.6], [472.0, 256.0, 12.1]]
    }
  ],
  "building_parcels": [
    {
      "parcel_id": "bldg_blacksmith_01",
      "semantic_role": "blacksmith_shop",
      "rag_query": "medieval stone timber blacksmith workshop building",
      "center_xy": [162.4, 294.8],
      "yaw_rad": -1.42,
      "footprint_m": [10.0, 8.0],
      "target_height_m": 6.5,
      "pad_z_m": 13.22,
      "pad_flat_margin_m": 1.2,
      "pad_falloff_m": 2.3,
      "doorway_world_xy": [163.1, 289.3],
      "doorway_apron_m": [2.5, 3.0],
      "require_foundation_skirt": true
    }
  ],
  "props_and_interactables": [
    { "id": "quest_chest_01", "semantic_role": "quest_target", "rag_query": "iron bound wooden treasure chest", "zone_ref": "bldg_blacksmith_01", "relation": "beside_door_right", "max_tris": 5000, "target_height_m": 0.65 }
  ],
  "vegetation_rules": {
    "species": [
      { "id": "spruce_tree", "rag_query": "stylized conifer spruce tree", "min_spacing_m": 6.0, "max_slope_deg": 30.0, "scale_jitter": [0.85, 1.15], "impostor_lod_dist_m": 90.0 }
    ],
    "exclusion_buffers_m": { "road": 2.5, "plaza": 2.0, "building_eaves": 2.0, "doorway_apron": 0.5 }
  },
  "npc_roster": [
    {
      "npc_id": "npc_guard_01",
      "rag_query": "medieval knight guard rigged humanoid",
      "rigged_only": true,
      "target_height_m": 1.78,
      "spawn_xy": [244.0, 256.0],
      "behavior": "patrol_loop",
      "waypoints_ref": ["central_plaza", "bldg_blacksmith_01.doorway", "main_east_west.west_gate"],
      "idle_dwell_sec": [4.0, 8.0]
    }
  ],
  "lighting_preset_ref": "lighting_preset.json",
  "kit_manifest_ref": "kit_manifest.json"
}
http://googleusercontent.com/visual_element_1python
import bpy, bmesh, json, numpy as np
from mathutils.bvhtree import BVHTree

def build_terrain_gn_and_chunks(blueprint_path: str, out_dir: str):
    bp = json.load(open(blueprint_path))
    W, H = bp["metric_grid"]["world_size_m"]        # 512.0, 512.0
    step = bp["metric_grid"]["vertex_spacing_m"]    # 1.0
    chunk_m = bp["metric_grid"]["chunk_size_m"]     # 64.0
    nx, ny = int(W / step) + 1, int(H / step) + 1   # 513, 513

    # 1. 純 CPU 執行雙向 Lipschitz 道路限坡 + 3-Stage Hierarchical Overwrite 壓印高度場
    Z_final, splat_rgba = compute_hierarchical_heightfield(bp)

    # 2. 建置單一完整 513x513 基礎地形 Mesh（Z-Up）並寫入無損 32-bit float EXR 高度圖
    mesh = bpy.data.meshes.new("WorldTerrainMaster")
    obj = bpy.data.objects.new("WorldTerrainMaster", mesh)
    bpy.context.collection.objects.link(obj)

    bm = bmesh.new()
    verts = [[bm.verts.new((ix * step, iy * step, float(Z_final[iy, ix])))
              for ix in range(nx)] for iy in range(ny)]
    for iy in range(ny - 1):
        for ix in range(nx - 1):
            bm.faces.new((verts[iy][ix], verts[iy][ix + 1], verts[iy + 1][ix + 1], verts[iy + 1][ix]))
    bm.to_mesh(mesh)
    bm.free()

    # 3. 掛載 Blender 4.5 Geometry Nodes 凍結全域連續法線（避免切塊後邊界法線斷裂）
    mod = obj.modifiers.new("TerrainUnifiedNormals", "NODES")
    nt = bpy.data.node_groups.new("GN_TerrainUnifiedNormals", "GeometryNodeTree")
    nt.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    nt.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    mod.node_group = nt
    n_in, n_out = nt.nodes.new("NodeGroupInput"), nt.nodes.new("NodeGroupOutput")
    n_smooth = nt.nodes.new("GeometryNodeSetShadeSmooth")
    n_norm = nt.nodes.new("GeometryNodeInputNormal")
    n_store = nt.nodes.new("GeometryNodeStoreNamedAttribute")
    n_store.data_type, n_store.domain = "FLOAT_VECTOR", "POINT"
    n_store.inputs["Name"].default_value = "unified_normal"
    nt.links.new(n_in.outputs["Geometry"], n_smooth.inputs["Geometry"])
    nt.links.new(n_smooth.outputs["Geometry"], n_store.inputs["Geometry"])
    nt.links.new(n_norm.outputs["Normal"], n_store.inputs["Value"])
    nt.links.new(n_store.outputs["Geometry"], n_out.inputs["Geometry"])

    # 4. 建立 BVHTree 供空間求解後向下 Raycast，並依 64m 網格切分 8x8 Chunks
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    bvh = BVHTree.FromObject(eval_obj, depsgraph)

    for cy in range(int(H / chunk_m)):
        for cx in range(int(W / chunk_m)):
            x0, x1, y0, y1 = cx * chunk_m, (cx + 1) * chunk_m, cy * chunk_m, (cy + 1) * chunk_m
            # 切分後以 GeometryNodeSetMeshNormal (mode='FREE') 寫回 unified_normal 再匯出 GLB
            slice_and_export_chunk(obj, x0, x1, y0, y1, f"{out_dir}/chunk_{cx}_{cy}.glb")
    return bvh
```

每個區塊切分完成後，呼叫 bpy.ops.export\_scene.gltf(..., export\_yup=True, export\_tangents=True, export\_normals=True, export\_materials='EXPORT') 輸出標準右手系 Y-Up .glb  
53  
，並將 Z\_final 同步輸出為單通道 32-bit 浮點 EXR（terrain\_height\_rf.exr），供下游三大引擎建構高效能物理高度場  
15  
。

### **2.3 跨引擎地形與物件碰撞網格生成契約**

商用大世界嚴禁將數十萬面視覺網格直接充當物理碰撞體。依據實體運動屬性，本管線定義三軌確定性碰撞網格契約，並明確標記 2026 年跨引擎實測已揭露的高風險地雷：

| 幾何類別 | Godot 4.7.2（Jolt Physics） | Three.js 0.187.0（Rapier3D WASM） | Unity 6000.4.9f1 | 必防實作地雷與驗證規則 |
| :---- | :---- | :---- | :---- | :---- |
| **連續地形碰撞** | HeightMapShape3D 載入 32-bit FORMAT\_RF EXR；第三方 scenario-godot-3d-world 2026 年 10 月於 Godot 4.7.2 實測 257×257 建置僅 **0.8 ms**，400 點 Raycast 平均誤差 0.004 m、零遺漏 15 。 | @dimforge/rapier3d-deterministic-compat（Rust enhanced-determinism）之 ColliderDesc.heightfield(nrows, ncols, heights, scale) 1 。 | 簡化分塊 MeshCollider 或正規化 \[0, 1\] 之 TerrainData ＋ TerrainCollider。 | Godot 呼叫 update\_map\_data\_from\_image(img, 0.0, 1.0) 固定傳 (0.0, 1.0)（誤傳 (-1000, 1000\) 曾實測將 10 m 誤放大為 19,000 m 致 390/400 射線失準） 15 ；Rapier 強制列主序（Column-Major）高度陣列，匯入必做轉置避免物理地形旋轉 90° 55 ；Godot 4.7 Jolt 對 ConcavePolygonShape3D 預設回傳 face\_index \= \-1，需顯式開啟 enable\_ray\_cast\_face\_index 15 。 |
| **靜態建築與硬表面** | Blender 自動生成簡化碰撞代理，於 **MeshObject 節點名稱**掛載 \-colonly（Trimesh）或 \-convcolonly（凸包） 14 。 | 匯出輕量獨立碰撞幾何或由 world\_colliders.json 建置 Rapier 靜態 trimesh／cuboid 集合。 | CrossEngineGlbImporter.cs 解析 \-colonly／\-convcolonly 並掛載對應 MeshCollider。 | **Godot Issue** \#115869 **紅線**：Godot glTF 匯入器對 \-colonly／\-convcolonly **僅識別 MeshObject 節點名，完全忽略 MeshData 名稱**；Tier-1 Lint 強制檢查 obj.name 後綴 1 。 |
| **可動機關與可破壞道具** | 純 CPU 呼叫開源 **CoACD** Python 綁定（threshold \= 0.05、上限 32 凸包） 13 ，命名 \*\_hull\_00-convcolonly 生成複合凸包剛體 1 。 | 讀取 CoACD 凸包頂點建立 RAPIER.ColliderDesc.convexHull() 複合剛體 60 。 | 匯入為非凸動態剛體之多子節點凸包 MeshCollider(convex=true)。 | 2026 年 10 月 *I2CD*（arXiv:2610.03453）實測指出 CoACD 遇破面非流形網格精度驟降且耗時可達 6.1–13.8 秒／件，故必排在 Tier-1 水密流形檢核通過後方可執行 61 。 |

### **2.4 空間求解器 ＋ 向下 Raycast 精確貼地與語意遮罩避讓**

地形整平與 BVHTree 建立完成後，場景實體依「建築地基 → 街道與任務道具 → 生態植被」三階確定性順序落地  
1  
。首先是建築鎖定：每棟建築依 building\_parcels 放置，於 BVHTree 對其底面 OBB 四角與中心共 5 點自 ![][image6] 向下發射 Raycast；在階梯式覆寫墊層上 5 點高差為 0.000 m，樞軸直接鎖定於 min(z\_hits) \- 0.01 m（向下微嵌 1 cm 避免斜角透光）  
3  
。  
第二階處理廣場長椅、路燈、攤位、招牌與任務寶箱等街道道具，全面交由 Spoke B 既有確定性 spatial\_solver 兩階段求解  
1  
。前置階段由 **OR-Tools / Z3** 檢核離散空間約束與禁區衝突（所有道路、廣場動線、door\_apron 與建築足跡均標為不可侵犯 keepout 區域），若規劃超載則回傳精確衝突編號 unsat\_core\_ids 觸發微調而不強行塞入；連續最佳化階段由 **SciPy SLSQP** 最小化帶號距離穿透懲罰（Spoke B 先前於 6 m × 5 m 房間原型實測可將刻意互穿物件穩定收斂至 final\_loss \= 1.51e-12、間隙達毫米級）  
1  
。求解出 XY 座標後，再對地形 BVHTree 向下 Raycast 取得最終 Z 高程與表面法線。對於草叢、倒木等需貼合坡度的道具，實作法線對齊時須避開 up.cross(normal) 在水平地面（normal \== up）回傳零向量導致矩陣退化的陷阱，於 abs(up.dot(normal)) \> 0.9999 時顯式回傳單位旋轉矩陣；路燈、樹木與建築等重力直立體則一律鎖定鉛直軸不隨坡面傾倒  
15  
。  
第三階執行生態植被散佈，先在 513 × 513 網格合成確定性布林排除遮罩 veg\_forbidden，將道路半寬＋2.5 m 路肩、中央廣場＋2.0 m 緩衝、建築 OBB＋2.0 m 屋簷淨空、門廊 door\_apron＋0.5 m 緩衝，以及最終坡度 \> 30°（草叢與灌木門檻 \> 25°）或水體區域聯集封鎖  
3  
。隨後在允許區域執行 Bridson Poisson-Disk 藍噪聲採樣（或於 Blender 4.5 GN 中以 Distribute Points on Faces 設 POISSON 乘上遮罩屬性）  
3  
。於 512 m × 512 m 數值模擬中，此規則成功放置 2,500 棵最小間距 6.0 m 之喬木，逐棵審計結果為道路違規 0、門廊違規 0、建築侵佔 0  
3  
。所有散佈結果不展開為獨立 .glb 節點，而是按 64 m Chunk 分桶輸出為輕量 scatter\_instances.json，交由引擎端 GPU Instancing 一次繪製  
15  
。

## **三、LanceDB 3D 資產 RAG 裝配、全域 NavMesh 與多角色 NPC 生態**

### **3.1 結合 LanceDB 的「先檢索後生成」場景裝配與雙軌格式契約**

本管線直接接軌 Spoke B v2.1 已實機驗證的嵌入式 **LanceDB 0.42.1**（2026 年 11 月釋出，Apache 2.0，存於 artifacts/rag\_store/assets\_3d.lance，透過既有 /mnt/c/ai\_tools/rag/venv/bin/python 離線運行、免 Docker 與伺服器）  
1  
，落實「先檢索、缺件才生成（Retrieve-Before-Generate）」大世界資產裝配  
2  
。每件進入 published/ 的資產皆同步寫入三軌索引——OpenShape 3D 點雲語意向量、6 視角正交縮圖視覺向量，以及 asset\_manifest.json 結構化純量欄位（category、tris、height\_m、rigged、animations、arkit\_52、license\_profile、tier1\_passed、tier2\_passed）  
1  
。在 LanceDB 0.42.1 中，.where(...) 預設採**前置過濾（Prefiltering）**，會在向量距離搜尋與 BM25 全文檢索前先剔除不合規項目，再以預設 RRFReranker 融合排序  
64  
。  
商用裝配檢索強制實施三條規則。第一是**授權隔離**：若世界藍圖指定 commercial\_clean，SQL Prefilter 硬鎖 license\_profile \= 'commercial\_clean'，徹底防堵 CC-BY-NC 權重產物混入商業專案  
1  
。第二是**公制與品管前置過濾**：檢索 1.78 m 守衛 NPC 時直接帶入 rigged \= true AND tier1\_passed \= true AND tier2\_passed \= true AND height\_m \>= 1.51 AND height\_m \<= 2.05；命中且相似度達 Spoke B M-F 復用門檻 **≥ 0.82** 時以 0 秒冷啟動直接復用（P3-1 原型預設 min\_score \= 0.75，商用裝配收緊至 0.82），且僅允在 \[0.85, 1.15\] 內做等比微調  
1  
。第三是**缺件階段式批次補件（Stage-wise Batching）**：所有未命中資產彙整至 kit\_manifest.json 交由 kit\_generator.py（M-H）依同階段集中批次執行（Batch 2D FLUX.2-klein-4B-NVFP4 ＋ BiRefNet → Batch 3D TRELLIS.2-4B-FP8 ＋ StableDelight → Batch CPU 重拓撲／UV／Cycles OptiX 烘焙 → Batch SkinTokens／M12d 綁骨與 Kimodo 動作重定向 → Batch Tier-1/Tier-2 QC），全程透過 gpu-lease 獨佔 RTX 5080 16GB 並嚴守 MAX\_CONCURRENT\_HEAVY\_STAGES \<= 2 保護 64GB RAM  
1  
。  
針對 Spoke B P3-4A 真機實測曾誠實暴露的雙角色失敗案例——Q 版狐狸（chibifox\_v23）耳尾出現 23 條非流形邊，以及法師寬長袍（wizard\_v23）裙擺黏連導致 asset3d.py 3 次綁骨失敗（rc \= 3）  
1  
——大世界 NPC 補件產線增設兩道工程護欄：有機角色重拓撲強制先經 bmesh 清除孤立碎片與 Voxel Remesh 封孔再行 QuadriFlow（確保零非流形）  
1  
；長袍或披風型 NPC 強制啟用分件生成或以 56 骨 SkeletonProfileHumanoid 素體加掛獨立外殼，且單件連續 3 次未過雙層 QC 即降級復用 RAG 庫最接近之已認證角色搭配 M-E 材質變體，絕不讓破模流進大世界  
1  
。  
裝配完成的資產須依照 2026 年跨引擎 glTF 2.0 擴充支援邊界執行雙軌交付，徹底避免「在 Three.js 正常、進 Godot 全部讀不到頂點或進 Unity 凹凸反轉」的跨引擎災難  
1  
：

| 資產特性／glTF 擴充 | Blender 4.5.17 LTS | Godot 4.7.2 | Three.js 0.187.0 | Unity 6000.4.9f1（glTFast） | 本管線雙軌處置契約 |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **幾何壓縮（Draco / Meshopt）** | 支援匯出 Draco；5.1 以下**不支援匯入** Meshopt 6 。 | **原生皆不支援**，遇 extensionsRequired 即拒收 1 。 | **皆支援**（r185+ 自動定位解碼器；動畫角色應選 Meshopt） 50 。 | 裝官方擴充套件支援匯入 7 。 | 固定產出 master.glb（未壓縮幾何，供 Godot／Unity／存檔）＋ web.glb（gltf-transform 壓 EXT\_meshopt\_compression 供 Three.js） 1 。 |
| **貼圖壓縮（**KHR\_texture\_basisu **KTX2）** | 外部 gltf-transform／toktx 打包 50 。 | **原生支援**（gltf\_document\_extension\_texture\_ktx.cpp） 71 。 | **原生支援**（KTX2Loader 指向本機 /vendor/basis/） 1 。 | 裝 com.unity.cloud.ktx 支援 69 。 | Albedo 採 ETC1S（sRGB）、Normal 與 ORM 採 UASTC ＋ Zstd（Linear）防塊狀失真；依 Spoke B 實測基準可省約 **79.2% 貼圖 VRAM** 1 。 |
| **材質變體（**KHR\_materials\_variants**）** | 支援匯入與匯出 6 。 | 核心未列入預設支援（2026-10-25 原始碼核對） 6 。 | 需外掛或讀取 userData.gltfExtensions 經 parser.getDependency('material', idx) 切換 6 。 | **glTFast 原生支援匯入** 6 。 | 同時寫入 KHR\_materials\_variants 與 variants\_map.json；Godot 4.7.2 以客製 GLTFDocumentExtension 載入並呼叫 set\_surface\_override\_material() 77 。 |
| **切線與碰撞後綴** | 強制 export\_tangents=True；節點掛 \-colonly／\-convcolonly 14 。 | 依 MeshObject 節點名建碰撞（避 \#115869） 14 。 | 直接讀取 OpenGL Y+ 切線空間法線。 | 具 gltfast\#63 **切線鏡像 Bug**（凹凸反轉） 1 。 | Unity CrossEngineGlbImporter.cs 匯入必轉切線 (-x, y, \-z, \-w) 並建碰撞體 1 。 |

### **3.2 跨引擎全域分塊 NavMesh 烘焙與無縫縫合**

大世界導航網格若採單一全域 Recast 體素網格烘焙，記憶體與局部更新成本將無法承受；但若直接切塊烘焙而未精算體素對齊，相鄰 64 m 區塊交界處會因 Agent 半徑侵蝕留下約 1 公尺寬的隱形鴻溝  
79  
。本管線以單一數學基準鎖定三大引擎之分塊體素參數：地形 Chunk 邊長 64.0 m，水平體素 cs \= 0.25 m（每塊精確 256 × 256 體素零餘數），垂直體素 ch \= 0.20 m，人形膠囊半徑 0.45 m、身高 1.80 m、最大爬階 0.45 m、最大坡度 42°。因 Recast 會將半徑無條件進位為整數體素，實際邊界侵蝕寬度為 2 格體素（0.50 m）  
3  
。  
在 **Three.js 0.187.0 與離線 Pre-Flight 端**，本架構採 Node.js／瀏覽器共用之 recast-navigation **WASM（v0.38+）**（早年 Python PyRecastDetour 僅支援 Windows 且停更數年，已在 Spoke B DR-B2 審計中淘汰）  
1  
。靜態大世界以 generateTiledNavMesh 烘焙（若含動態機關門或可破壞障礙物則切為 generateTileCache 支援動態障礙）  
16  
，設定 tileSize \= 64 體素（即 16.0 m，每塊 64 m 地形區塊恰好切為完整 4 × 4 個 Recast 子瓦片無錯位）  
3  
。門檻、階梯與跳台透過 offMeshConnections 陣列注入連結，離線以 exportNavMesh() 序列化為二進位 world\_navmesh.bin（Uint8Array），瀏覽器啟動時僅需毫秒級 importNavMesh() 載入即可開始尋路，多 NPC 群體避障則由 Detour Crowd 以 crowd.update(1 / 60, deltaTime, 10\) 固定步長插值驅動  
16  
。  
在 **Godot 4.7.2 端**，每塊 64 m 區塊配置一個 NavigationRegion3D，其 NavigationMesh 設定 PARSED\_GEOMETRY\_STATIC\_COLLIDERS 與 SOURCE\_GEOMETRY\_GROUPS\_WITH\_CHILDREN（僅納入 nav\_static 群組以免誤烘 NPC）  
82  
。為抵銷邊界 2 格體素侵蝕，鎖定 border\_size \= 4 × 0.25 \= 1.00 m，同時將 filter\_baking\_aabb 於 X 與 Z 兩端各外擴 border\_size 至 **66.00 m × 66.00 m**（內縮修剪後的多邊形邊緣即精準貼合 64.00 m Chunk 界線）  
3  
，並呼叫 NavigationServer3D.map\_set\_edge\_connection\_margin(map\_rid, 0.35)（≥ cs）自動縫合相鄰邊緣  
3  
。執行期須留意兩項 Godot 4.7.2 伺服器規範：map\_get\_path() 為執行緒安全（navigation/pathfinding/max\_threads 預設 4，並發查詢不得共用同一可變參數／結果物件），但 parse\_source\_geometry\_data() 必須在主執行緒執行（bake\_from\_source\_geometry\_data() 可排至背景執行緒）  
85  
；此外場景剛載入首幀地圖尚未完成同步，所有 NPC 與驗證腳本必設「Iteration-Zero 守衛」輪詢等待 map\_get\_iteration\_id(map\_rid) \> 0 且最近點落於出生點 2.0 m 內方才派發路徑  
46  
。Godot 4.7 亦已修復 map\_get\_closest\_point\_normal 未正規化缺陷（GH-119022）  
87  
。  
在 **Unity 6000.4.9f1 端**，各 64 m Chunk 掛載 NavMeshSurface，設 collectObjects \= Volume、useGeometry \= PhysicsColliders、overrideVoxelSize \= true（0.25f）與 overrideTileSize \= true（64），並以 NavMeshLink 對應 offMeshConnections，使三引擎導航拓撲完全同構  
88  
。

### **3.3 多角色 NPC 生態、動畫切換與跨引擎光照預設（**lighting\_preset.json**）**

從 LanceDB 裝配至大世界的主角與多元 NPC 全面統一為 Spoke B 56 骨 SkeletonProfileHumanoid 骨架（涵蓋 Idle、Walk、Run、Interact、Wave 動作軌與選配 ARKit 52 表情 BlendShapes）  
1  
。在 **Godot 4.7.2** 中，每位 NPC 以 CharacterBody3D（Jolt Physics，floor\_snap\_length \= 0.45、floor\_max\_angle \= deg\_to\_rad(45.0)）  
46  
掛載開啟避障的 NavigationAgent3D，於物理幀透過 set\_velocity() 與 velocity\_computed 信號接收 safe\_velocity 後執行 move\_and\_slide()（避障僅修正局部速度而不改動全域路徑）  
46  
；動畫由 AnimationTree 狀態機搭配 BlendSpace1D 依實際水平速率平滑混合 Idle ↔ Walk ↔ Run 並聯動播放倍速以防滑步。在 **Three.js 0.187.0** 中，同原型多隻 NPC 必須呼叫 SkeletonUtils.clone(gltf.scene) 獨立複製骨架並各配專屬 AnimationMixer（唯讀共享 gltf.animations 陣列）  
68  
；狀態切換呼叫 next.reset().play(); current.crossFadeTo(next, 0.35, true)（移動切換開 warp \= true 對齊步頻，切換至揮手或待機則關 false）  
91  
，計時器遵循 r183+ 規範改用 new THREE.Timer()（取代棄用的 THREE.Clock）  
68  
，並於長距離移動後更新 skinnedMesh.computeBoundingSphere() 避免角色遭視錐誤剔除  
92  
。  
跨引擎環境光影、天空盒與霧效由 lighting\_preset.json 搭配 2K 等距柱狀 HDRI 統一驅動  
2  
。在 commercial\_clean 模式下由物理大氣著色器烘焙無版權 HDRI 與 Sky Dome；personal\_unrestricted 模式可額外接入量化版 **HunyuanWorld-1.0**（RTX 5080 16GB 可執行量化版，高解析全景重建留待 RTX 3090 24GB 擴充）產出 360° 分層天空盒與遠景幾何代理  
2  
。跨引擎視覺一致必須精確對齊三項底層差異：第一是 **AgX 色調映射**——Blender 4.5、Godot 4.7.2（Environment.TONE\_MAPPER\_AGX ＋ tonemap\_agx\_contrast）  
77  
與 Three.js 0.187.0（THREE.AgXToneMapping ＋ r180 自 RGBELoader 更名之 HDRLoader）  
94  
皆已原生支援 AgX，能避免 ACES／Filmic 的高飽和「六色塌陷」  
8  
；但 **Unity 6000.4.9f1** 的 URP 尚未內建原生 AgX（官方直至 2026 年 10 月 Unity 6.7 Beta 6000.7.0b1 才導入）  
8  
，故於 6000.4.9f1 鎖定版上須改以 HDR Grading Mode 搭配 Full Screen AgX LUT Renderer Feature（或 HDRP External LUT）對齊色彩曲線  
9  
。  
第二是**霧效指數公式換算**——Godot 4.7 深度霧著色器（scene\_forward\_clustered.glsl）採一次指數衰減 ![][image7]  
97  
，而 Three.js THREE.FogExp2 採二次指數平方衰減 ![][image8]  
100  
。為避免兩端霧濃誤差達 2 倍，lighting\_preset.json 以物理「2% 透射率能見度距離 ![][image9]」作為唯一母數並預先寫出換算值（對應第 2.1 節視覺圖底層曲線）  
3  
：  
![][image10]  
第三是**渲染器與光源單位對齊**：Godot 4.7.2 唯有 **Forward+** 支援 Volumetric Fog、SDFGI 與 SSAO（Mobile／Compatibility 不支援），基準驗證須鎖定 Forward+，並開啟 use\_physical\_light\_units 讀取 Lux；Three.js 則以 sun\_intensity\_relative 搭配 PMREMGenerator 處理 HDRI 反射並將 scene.background 與霧色對齊以防地平線斷層  
77  
。

```json
{
  "schema_version": "lighting_preset.v1.0",
  "preset_name": "golden_afternoon_clear",
  "tonemapper": {
    "mode": "AgX",
    "exposure": 1.05,
    "agx_contrast": 1.15,
    "unity_6000_4_fallback": "urp_agx_lut_feature"
  },
  "sky_and_hdri": {
    "hdri_exr_path": "env/golden_afternoon_2k.exr",
    "hdri_rotation_deg": 35.0,
    "ambient_intensity": 0.65,
    "sky_dome_mode": "procedural_equirect"
  },
  "sun": {
    "azimuth_deg": 225.0,
    "elevation_deg": 32.0,
    "color_hex": "#FFF1D6",
    "kelvin": 5200,
    "godot_lux": 85000.0,
    "threejs_intensity": 2.8,
    "shadow_max_distance_m": 160.0,
    "pssm_splits": [0.1, 0.25, 0.55, 1.0]
  },
  "fog": {
    "visibility_2pct_m": 400.0,
    "color_hex": "#D8E4EE",
    "godot_exp_density": 0.009780,
    "threejs_exp2_density": 0.004945,
    "height_fog_enabled": true,
    "height_fog_base_m": 4.0,
    "volumetric_fog_forward_plus_only": true
  }
}
http://googleusercontent.com/visual_element_2bash
# 1. AMD iGPU (RADV) + Xvfb 1080p 確定性 Movie Maker 全區漫遊錄影（RTX 5080 0% 負載）
MESA_VK_DEVICE_SELECT="${IGPU_PCI_ID}!" xvfb-run -a -s "-screen 0 1920x1080x24" \
  godot --path /mnt/c/ai_projects/3d-factory/artifacts/worlds/${WORLD_ID}/godot_proj \
  --rendering-driver vulkan --resolution 1920x1080 \
  --write-movie /tmp/${WORLD_ID}_walkthrough.avi \
  --fixed-fps 30 --quit-after 900 \
  res://scenes/world_walkthrough_qa.tscn

# 2. 轉檔為瀏覽器原生 H.264 MP4 並以 ffprobe 驗證精確等於 900 幀
ffmpeg -y -i /tmp/${WORLD_ID}_walkthrough.avi -c:v libx264 -preset medium -crf 20 \
  -pix_fmt yuv420p -movflags +faststart artifacts/worlds/${WORLD_ID}/walkthrough_godot.mp4
ffprobe -v error -count_frames -select_streams v:0 \
  -show_entries stream=nb_read_frames -of csv=p=0 artifacts/worlds/${WORLD_ID}/walkthrough_godot.mp4
```

在 **Three.js 0.187.0** 端，必須避開兩大無頭瀏覽器陷阱：第一，舊版 chrome-headless-shell 會停用 GPU 合成，應全面改用 Playwright channel: "chromium"**（**\--headless=new**）** 搭配 Vulkan ANGLE 鎖定 AMD iGPU（WebGPU 若黑屏則自動退回 Xvfb \--headed）  
1  
；第二，嚴禁使用 Playwright 內建 record\_video\_dir——根據開源基準專案 paulirish/chrome-capture 對 Playwright 原始碼的剖析，該錄影器寫死了 25 FPS 上限與 35 ms Screencast ACK 節流（上限 28.57 fps），且單執行緒 MJPEG 轉 VP8 會在 context.close() 時卡頓 7–20.5 秒並大量重複補幀  
104  
。正確作法是在 SimCore.js／RenderShell.js 分離架構下停用 requestAnimationFrame，由頁面暴露確定性逐幀函式 window.\_\_WORLD\_QA\_\_.renderFrame(t)（單趟同步推進 Rapier3D、Detour Crowd、NPC AnimationMixer 與漫遊鏡頭，呼叫 renderer.render() 並於同微任務讀回 Canvas 幀，避開 preserveDrawingBuffer: false 跨幀黑屏）  
1  
，直接透過 Node.js stdin 以 image2pipe 串流餵入 FFmpeg（零磁碟暫存圖檔、零掉幀、強制標記 BT.709 色彩）  
17  
：

```sh
ffmpeg -y -f image2pipe -vcodec png -framerate 30 -i - \
  -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p -colorspace bt709 \
  -movflags +faststart artifacts/worlds/${WORLD_ID}/walkthrough_threejs.mp4
```

在 **Unity 6000.4.9f1** 端，延續 Spoke B DR-B2 定案之雙平面控制：編輯器匯入與建置走官方 **Unity CLI（1.0.0-beta.17）**（\-batchmode 保底；執行 Unity Test Framework EditMode／PlayMode 嚴禁加 \-quit）  
1  
；無頭漫遊錄影則移去 \-nographics，於 Xephyr／Xvfb ＋ MESA\_VK\_DEVICE\_SELECT=\<iGPU\_ID\>\! 下由 AgentBridgeRuntime.cs 以 SimulationMode.Script 鎖步推進並以 AsyncGPUReadback 擷取 RenderTexture 串流至 FFmpeg，同時在 OnDestroy() 強制呼叫 AsyncGPUReadback.WaitAllRequests() 根治 Unity 6 PlayMode 退出崩潰（UUM-143136）  
1  
。

### **4.3 Spoke B 工單 P3-4B 落地契約、FastMCP 介面與雙卡演進分工**

為使本地 Coding Agents（OpenCode／Pi／Hermes 主腦）以及既有 Web App（:8790）與 Discord Bot 無痛驅動整座大世界工廠，建議於 /mnt/c/ai\_projects/3d-factory/ 依下列檔案架構與 FastMCP（:8770 /mcp/world）工具契約落地工單 P3-4B（模組 M-D）：

| 專案模組路徑 | 對應 FastMCP 工具（:8770 /mcp/world） | 核心工程職責與輸出 |
| :---- | :---- | :---- |
| src/world\_factory/metric\_registry.json ＋ world\_planner.py | plan\_world\_blueprint(prompt, world\_size\_m=512, seed, license\_profile) | 呼叫 R9700 執行雙階段藍圖編譯 ＋ 純 CPU A\* 路網與 OBB 地塊切分，輸出 world\_blueprint.json、kit\_manifest.json 與 lighting\_preset.json 2 。 |
| src/world\_factory/blender\_terrain\_gn.py | build\_terrain\_and\_pads(blueprint\_path) | 無頭 Blender 4.5.17 LTS 執行三階覆寫整平、統一法線 64 m 分塊、\-colonly／CoACD 碰撞網格、spatial\_solver 貼地與植被散佈，回傳 W1／W2 預檢報告 1 。 |
| src/world\_factory/rag\_world\_assembler.py | assemble\_world\_rag(blueprint\_path, reuse\_threshold=0.82, auto\_generate\_missing=True) | 呼叫 asset\_rag.py（assets\_3d.lance）執行先檢索後生成裝配，缺件批次派發 kit\_generator.py（RTX 5080 gpu-lease），同步輸出雙軌 .glb 與八面體 Impostor 1 。 |
| src/world\_factory/navmesh\_and\_engines.py | bake\_and\_export\_world(world\_id, targets=\["godot", "threejs", "unity"\]) | 離線 Node.js recast-navigation WASM 分塊烘焙與 W3 連通證明，同步產出三引擎可執行大世界專案與 lighting\_preset.json 套用腳本 1 。 |
| src/world\_factory/world\_qc\_runner.py | verify\_world\_walkthrough(world\_id, record\_mp4=True, run\_rtx5080\_perf=True) | 執行 W1–W6 閘門、AMD iGPU 雙引擎 1080p 漫遊錄影、R9700 四通道 VLM 審計、SHA-256 審計憑證與 artifacts/worlds/\<world\_id\>/witness/index.html 視覺畫廊 1 。 |

在硬體演進分工上，整套 512 m × 512 m 商用程序化大世界生成管線（涵蓋藍圖規劃、Blender 4.5 GN 地形整平與分塊、LanceDB RAG 檢索、TRELLIS.2 FP8 ＋ SkinTokens ＋ Kimodo 批次補件、OptiX 貼圖與八面體 Impostor 烘焙、跨引擎分塊 NavMesh、W1–W6 品管與 AMD iGPU 漫遊錄影）在現有 **RTX 5080 16GB ＋ Ryzen 9 9950X 64GB RAM ＋ R9700 32GB** 配置下皆屬 **【RTX 5080 16GB 現在可做】**，且參數化建置尖峰記憶體控制在 26.3 GB／64.0 GB  
1  
。當未來加裝第三張 **RTX 3090 24GB**（**【需 RTX 3090 24GB 擴充】**）後，可進一步將高解析 1024 BF16 地標建築生成、VoxHammer 原生 3D 局部遮罩編輯、重型非人形生物綁骨，以及 personal\_unrestricted 模式下高解析 **HunyuanWorld-1.0** 360° 全景重建卸載至 RTX 3090，使 RTX 5080 16GB 專責高速 FP8 道具批次補件與 DR-3 RL-2 強化學習自動試玩進化閉環  
1  
。

#### **Works cited**

1. Spoke B｜3D Factory：跨引擎 3D 資產與 AI 遊戲系統, uploaded:Spoke B｜3D Factory：跨引擎 3D 資產與 AI 遊戲系統  
2. [https\://drive.google.com/open?id=1rxnFcS12ofvk7F2iwRfmjNtBzOG5nALeZ-aBMTidF3o](https://drive.google.com/open?id=1rxnFcS12ofvk7F2iwRfmjNtBzOG5nALeZ-aBMTidF3o)  
3. unknown\_url  
4. WorldClaw Review (2026): Tencent Hunyuan's Agentic 3D Open, [https\://kompozy.io/reviews/worldclaw](https://kompozy.io/reviews/worldclaw)  
5. Hunyuan3D-WorldClaw: 3D Generation from Tencent Hunyuan, [https\://www\.quantaailabs.com/ai-news/release/hunyuan3d-worldclaw](https://www.quantaailabs.com/ai-news/release/hunyuan3d-worldclaw)  
6. [https\://digitalgarden.si/tools/gltf-extension-support-matrix/](https://digitalgarden.si/tools/gltf-extension-support-matrix/)  
7. Draco vs Meshopt (meshoptimizer): glTF Compression Compared, [https\://compress-glb.com/blog/draco-vs-meshopt/](https://compress-glb.com/blog/draco-vs-meshopt/)  
8. New AgX Tonemapper in 6.7 Beta \- Unity Discussions, [https\://discussions.unity.com/t/new-agx-tonemapper-in-6-7-beta/1740649](https://discussions.unity.com/t/new-agx-tonemapper-in-6-7-beta/1740649)  
9. meenphie/AgX-Tonemapping-Unity \- GitHub, [https\://github.com/meenphie/AgX-Tonemapping-Unity](https://github.com/meenphie/AgX-Tonemapping-Unity)  
10. WorldClawAgentic 3D Open-World Generation at Scale \- arXiv, [https\://arxiv.org/html/2608.05248v1](https://arxiv.org/html/2608.05248v1)  
11. Procedural Generation For Dummies: Lot Subdivision \- Martin Evans, [https\://martindevans.me/game-development/2015/12/27/Procedural-Generation-For-Dummies-Lots/](https://martindevans.me/game-development/2015/12/27/Procedural-Generation-For-Dummies-Lots/)  
12. Everything new in Blender 4.5 \- CG Cookie Blog, [https\://blog.cgcookie.com/posts/everything-new-in-blender-4-5/](https://blog.cgcookie.com/posts/everything-new-in-blender-4-5/)  
13. CoDimRecon: Agentic Reconstruction of Sim-Ready 3D Scenes with, [https\://arxiv.org/html/2609.36024v2](https://arxiv.org/html/2609.36024v2)  
14. GLTF importer picks up \-col and \-convcol suffix on meshes ... \- GitHub, [https\://github.com/godotengine/godot/issues/115869](https://github.com/godotengine/godot/issues/115869)  
15. [https\://github.com/scenario-labs/skills/blob/main/skills/game-engines/godot/scenario-godot-3d-world/references/procedures.md](https://github.com/scenario-labs/skills/blob/main/skills/game-engines/godot/scenario-godot-3d-world/references/procedures.md)  
16. GitHub \- isaac-mason/recast-navigation-js: WebAssembly port of, [https\://github.com/isaac-mason/recast-navigation-js](https://github.com/isaac-mason/recast-navigation-js)  
17. A pure-code beat-synced showcase-video Agent Skill ... \- GitHub, [https\://github.com/Moessif/code-video-showcase](https://github.com/Moessif/code-video-showcase)  
18. SceneOrchestra: Efficient Agentic 3D Scene Synthesis via Full Tool, [https\://yunhe24.github.io/sceneorchestra/](https://yunhe24.github.io/sceneorchestra/)  
19. HOG-Layout: Hierarchical 3D Scene Generation, Optimization and, [https\://openaccess.thecvf.com/content/CVPR2026/papers/Jiang\_HOG-Layout\_Hierarchical\_3D\_Scene\_Generation\_Optimization\_and\_Editing\_via\_Vision-Language\_CVPR\_2026\_paper.pdf](https://openaccess.thecvf.com/content/CVPR2026/papers/Jiang_HOG-Layout_Hierarchical_3D_Scene_Generation_Optimization_and_Editing_via_Vision-Language_CVPR_2026_paper.pdf)  
20. Jerry Lingjie Mei \- cs.Princeton, [https\://www\.cs.princeton.edu/\~lm5483/](https://www.cs.princeton.edu/~lm5483/)  
21. Beining Han \- alphaXiv, [https\://www\.alphaxiv.org/@beining-han](https://www.alphaxiv.org/@beining-han)  
22. Infinigen Indoors: Photorealistic Indoor Scenes using Procedural, [https\://www\.alphaxiv.org/abs/2406.11824](https://www.alphaxiv.org/abs/2406.11824)  
23. Procedural Scenes for Embodied AI Benchmarks \| Dreamlands, [https\://dreamlands.ai/blog/scaling-omnigibson-behavior-and-maniskill-benchmarks/](https://dreamlands.ai/blog/scaling-omnigibson-behavior-and-maniskill-benchmarks/)  
24. Open-Ended Photorealistic 3D Worlds Through Procedural Generation, [https\://arxiv.org/abs/2610.26853](https://arxiv.org/abs/2610.26853)  
25. InfiniDream: Open-Ended Photorealistic 3D Worlds through ... \- GitHub, [https\://github.com/yichuanH/InfiniDream](https://github.com/yichuanH/InfiniDream)  
26. Open-Ended Photorealistic 3D Worlds Through Procedural Generation, [https\://www\.youtube.com/shorts/vzoh1OixQVU](https://www.youtube.com/shorts/vzoh1OixQVU)  
27. Open-Ended Photorealistic 3D Worlds Through Procedural Generation, [https\://arxiv.org/html/2610.26853v1](https://arxiv.org/html/2610.26853v1)  
28. \[2608.05248\] WorldClaw: Agentic 3D Open-World Generation at Scale, [https\://arxiv.org/abs/2608.05248](https://arxiv.org/abs/2608.05248)  
29. WorldClaw — Agentic 3D Open-World Generation at Scale, [https\://tencent-hunyuan.github.io/Hunyuan3D-WorldClaw/](https://tencent-hunyuan.github.io/Hunyuan3D-WorldClaw/)  
30. fal-worldclaw \- blendi-remade \- GitHub, [https\://github.com/blendi-remade/fal-worldclaw](https://github.com/blendi-remade/fal-worldclaw)  
31. Efficient Agentic 3D Scene Synthesis via Full Tool-Call Trajectory, [https\://arxiv.org/abs/2604.19907](https://arxiv.org/abs/2604.19907)  
32. ‪Kelin Yu‬ \- ‪Google Scholar‬, [https\://scholar.google.com/citations?user=zVdZJRwAAAAJ\&hl=en](https://scholar.google.com/citations?user=zVdZJRwAAAAJ&hl=en)  
33. SceneOrchestra: Efficient Agentic 3D Scene Synthesis via ... \- GitHub, [https\://github.com/yunhe24/sceneorchestra](https://github.com/yunhe24/sceneorchestra)  
34. HOG-Layout: Hierarchical 3D Scene Generation, Optimization and, [https\://arxiv.org/abs/2604.10772](https://arxiv.org/abs/2604.10772)  
35. GTA: Generative Tower of Agents for Scalable Holonic Scene ... \- arXiv, [https\://arxiv.org/html/2611.23727v1](https://arxiv.org/html/2611.23727v1)  
36. You Won't Believe How Easy City Streets Can Be in UE5 Using PCG, [https\://dev.epicgames.com/community/learning/tutorials/VxP9/unreal-engine-you-won-t-believe-how-easy-city-streets-can-be-in-ue5-using-pcg](https://dev.epicgames.com/community/learning/tutorials/VxP9/unreal-engine-you-won-t-believe-how-easy-city-streets-can-be-in-ue5-using-pcg)  
37. MajutsuCity: Language-driven Aesthetic-adaptive City Generation, [https\://openaccess.thecvf.com/content/CVPR2026/papers/Huang\_MajutsuCity\_Language-driven\_Aesthetic-adaptive\_City\_Generation\_with\_Controllable\_3D\_Assets\_and\_CVPR\_2026\_paper.pdf](https://openaccess.thecvf.com/content/CVPR2026/papers/Huang_MajutsuCity_Language-driven_Aesthetic-adaptive_City_Generation_with_Controllable_3D_Assets_and_CVPR_2026_paper.pdf)  
38. HeightField Flatten \- SideFX, [https\://www\.sidefx.com/docs/houdini/nodes/sop/heightfield\_flatten](https://www.sidefx.com/docs/houdini/nodes/sop/heightfield_flatten)  
39. MajutsuCity, [https\://longhz140516.github.io/MajutsuCity/](https://longhz140516.github.io/MajutsuCity/)  
40. Game Environment Art Outsourcing Guide \- Lemon Sky Studios, [https\://www\.lemonskystudios.com/insights/game-environment-art-outsourcing](https://www.lemonskystudios.com/insights/game-environment-art-outsourcing)  
41. Procedural road generation using A\* in an infinite world \- Reddit, [https\://www\.reddit.com/r/proceduralgeneration/comments/1sx1act/procedural\_road\_generation\_using\_a\_in\_an\_infinite/](https://www.reddit.com/r/proceduralgeneration/comments/1sx1act/procedural_road_generation_using_a_in_an_infinite/)  
42. Terrain Designer — Node-Based Terrain & Landscape Generator, [http\://huseyinsarpkilic.com/docs/terrain-designer/TerrainDesigner\_Documentation.pdf](http://huseyinsarpkilic.com/docs/terrain-designer/TerrainDesigner_Documentation.pdf)  
43. MODULAR ARCHITECTURE FOR 3D GAME ENVIRONMENT ART, [https\://repositorio-aberto.up.pt/bitstreams/963ee036-dce8-4d61-9ae7-a46a04081db6/download](https://repositorio-aberto.up.pt/bitstreams/963ee036-dce8-4d61-9ae7-a46a04081db6/download)  
44. Metrics \| The Level Design Book, [https\://book.leveldesignbook.com/process/blockout/metrics](https://book.leveldesignbook.com/process/blockout/metrics)  
45. Creating Modular Game Art For Fast Level Design, [https\://www\.gamedeveloper.com/production/creating-modular-game-art-for-fast-level-design](https://www.gamedeveloper.com/production/creating-modular-game-art-for-fast-level-design)  
46. 3D Pathfinding in Godot 4: Complete Setup \- Vav Labs, [https\://vav-labs.com/blog/3d-pathfinding-in-godot/](https://vav-labs.com/blog/3d-pathfinding-in-godot/)  
47. Learning to See. A Beginner's Battle with Scale and Grid… \| \- Medium, [https\://medium.com/@skaviplay/learning-to-see-8f90aaf079c8](https://medium.com/@skaviplay/learning-to-see-8f90aaf079c8)  
48. The Perfect Modular Grid Size \- Mesh Masters, [https\://meshmasters.com/2933-2/](https://meshmasters.com/2933-2/)  
49. Modular Concepts for Game and Virtual Reality Assets \- Intel, [https\://www\.intel.com/content/dam/develop/external/us/en/documents/modularityforgames.pdf](https://www.intel.com/content/dam/develop/external/us/en/documents/modularityforgames.pdf)  
50. How to Optimize GLB Files for the Web: Draco, Meshopt, and KTX2, [https\://app.cinevva.com/guides/optimize-glb-for-web](https://app.cinevva.com/guides/optimize-glb-for-web)  
51. What Is Level Design? A Beginner's Guide to Designing Video, [https\://vfs.edu/learn/games/level-design](https://vfs.edu/learn/games/level-design)  
52. Procedural Terrain \| Sebastian Weiss, [https\://sebastian-weiss.eu/wp-content/uploads/2016/08/Procedural-Terrain-Paper.pdf](https://sebastian-weiss.eu/wp-content/uploads/2016/08/Procedural-Terrain-Paper.pdf)  
53. \[4.5\] .blend files created in Blender 3.4 completely fail to import, [https\://github.com/godotengine/godot/issues/111265](https://github.com/godotengine/godot/issues/111265)  
54. Three.js 医院三维大屏实战：Codex \+ Blender MCP \+ React 从建模, [https\://blog.csdn.net/weixin\_42588877/article/details/171891099](https://blog.csdn.net/weixin_42588877/article/details/171891099)  
55. Colliders \- Rapier physics engine, [https\://rapier.rs/docs/user\_guides/templates/colliders/](https://rapier.rs/docs/user_guides/templates/colliders/)  
56. ColliderDesc \| @dimforge/rapier3d \- Rapier physics engine, [https\://rapier.rs/javascript3d/classes/ColliderDesc.html](https://rapier.rs/javascript3d/classes/ColliderDesc.html)  
57. How to create a rapier.js heightfield from a threejs 3d plane, [https\://stackoverflow.com/questions/76908070/how-to-create-a-rapier-js-heightfield-from-a-threejs-3d-plane](https://stackoverflow.com/questions/76908070/how-to-create-a-rapier-js-heightfield-from-a-threejs-3d-plane)  
58. Forge Export (Grade A) \- Claude Skill \| Skills Directory, [https\://www\.skillsdirectory.com/skills/luminary19-forge-export](https://www.skillsdirectory.com/skills/luminary19-forge-export)  
59. Physics-Based Self-Supervised Grasp Pose Detection \- MDPI, [https\://www\.mdpi.com/2075-1702/13/1/12](https://www.mdpi.com/2075-1702/13/1/12)  
60. convex-decomposition · GitHub Topics, [https\://github.com/topics/convex-decomposition?o=asc\&s=forks](https://github.com/topics/convex-decomposition?o=asc&s=forks)  
61. I2CD: Direct Image-to-Convex Decomposition forSimulation-Ready, [https\://arxiv.org/html/2610.03453v1](https://arxiv.org/html/2610.03453v1)  
62. Blender 初心者質問スレッド Part53 \- ２ちゃんねる, [http\://toro.2ch.sc/test/read.cgi/cg/1719258808/](http://toro.2ch.sc/test/read.cgi/cg/1719258808/)  
63. Godot 3D Optimization Guide (2026): Making Godot 4.x 3D Games, [https\://www\.strayspark.studio/blog/godot-3d-optimization-guide-2026](https://www.strayspark.studio/blog/godot-3d-optimization-guide-2026)  
64. LanceDB Tutorial: Embedded Vector Database in Python \- FreakyJolly, [https\://freakyjolly.com/lancedb-tutorial/](https://freakyjolly.com/lancedb-tutorial/)  
65. Hybrid Search in LanceDB: Vector \+ BM25 \+ RRF (Python 2026), [https\://www\.youtube.com/watch?v=JSGQkyKZ8Rg](https://www.youtube.com/watch?v=JSGQkyKZ8Rg)  
66. Metadata Filtering in LanceDB, [https\://docs.lancedb.com/enterprise/v1-16-1/search/filtering](https://docs.lancedb.com/enterprise/v1-16-1/search/filtering)  
67. 3d-vibe-coding-handbook/book/index.html at master \- GitHub, [https\://github.com/alchaincyf/3d-vibe-coding-handbook/blob/master/book/index.html](https://github.com/alchaincyf/3d-vibe-coding-handbook/blob/master/book/index.html)  
68. three.js glTF loading — Agent Skill \- GitHub Pages, [https\://gamedev-skills.github.io/awesome-gamedev-agent-skills/web-engines/threejs-gltf-loading/](https://gamedev-skills.github.io/awesome-gamedev-agent-skills/web-engines/threejs-gltf-loading/)  
69. KhronosGroup/UnityGLTF: Runtime glTF 2.0 Loader for Unity3D, [https\://github.com/KhronosGroup/UnityGLTF](https://github.com/KhronosGroup/UnityGLTF)  
70. KTX2 Texture Compression in Three.js: Basis, ETC1S vs UASTC, [https\://threejsresources.com/guides/ktx2-texture-compression](https://threejsresources.com/guides/ktx2-texture-compression)  
71. gltf\_document\_extension\_texture, [https\://github.com/godotengine/godot/blob/master/modules/gltf/extensions/gltf\_document\_extension\_texture\_ktx.cpp](https://github.com/godotengine/godot/blob/master/modules/gltf/extensions/gltf_document_extension_texture_ktx.cpp)  
72. Godot 4.7 资产流水线自动化：用Scenario skills 打通批量导入, [https\://blog.csdn.net/gitblog\_00600/article/details/156217253](https://blog.csdn.net/gitblog_00600/article/details/156217253)  
73. Blender 5.0 to Unreal Engine 5: What Changed in the Asset Pipeline, [https\://www\.strayspark.studio/blog/blender-5-unreal-engine-asset-pipeline-2026](https://www.strayspark.studio/blog/blender-5-unreal-engine-asset-pipeline-2026)  
74. Adding Variants to a GLB model – NiksCourses, [https\://niklever.com/tutorials/adding-variants-to-a-glb-model/](https://niklever.com/tutorials/adding-variants-to-a-glb-model/)  
75. GLTFLoader – three.js docs, [https\://threejs.org/docs/pages/GLTFLoader.html](https://threejs.org/docs/pages/GLTFLoader.html)  
76. Adding support for the glTF 2.0 KHR\_materials\_variants extension, [https\://github.com/mrdoob/three.js/issues/17808](https://github.com/mrdoob/three.js/issues/17808)  
77. awesome-gamedev-agent-skills \- Godot 3D Essentials (4.x) \- GitHub, [https\://github.com/gamedev-skills/awesome-gamedev-agent-skills/blob/main/skills/godot/godot-3d-essentials/SKILL.md](https://github.com/gamedev-skills/awesome-gamedev-agent-skills/blob/main/skills/godot/godot-3d-essentials/SKILL.md)  
78. GLTFDocumentExtension \- Godot Docs, [https\://docs.godotengine.org/en/stable/classes/class\_gltfdocumentextension.html](https://docs.godotengine.org/en/stable/classes/class_gltfdocumentextension.html)  
79. Navigation Cell Border Size always rounded up, instead of being set, [https\://forum.godotengine.org/t/navigation-cell-border-size-always-rounded-up-instead-of-being-set-to-0/80559/4](https://forum.godotengine.org/t/navigation-cell-border-size-always-rounded-up-instead-of-being-set-to-0/80559/4)  
80. Using navigation meshes \- Godot Docs, [https\://docs.godotengine.org/en/latest/tutorials/navigation/navigation\_using\_navigationmeshes.html](https://docs.godotengine.org/en/latest/tutorials/navigation/navigation_using_navigationmeshes.html)  
81. CHANGELOG.md \- isaac-mason/recast-navigation-js \- GitHub, [https\://github.com/isaac-mason/recast-navigation-js/blob/main/CHANGELOG.md](https://github.com/isaac-mason/recast-navigation-js/blob/main/CHANGELOG.md)  
82. GUI paths (scenario-godot-gameplay, Godot 4.7.2 editor) \- GitHub, [https\://github.com/scenario-labs/skills/blob/main/skills/game-engines/godot/scenario-godot-gameplay/references/gui-paths.md](https://github.com/scenario-labs/skills/blob/main/skills/game-engines/godot/scenario-godot-gameplay/references/gui-paths.md)  
83. 使用導航網格 \- Godot Docs, [https\://docs.godotengine.org/zh-tw/4.x/tutorials/navigation/navigation\_using\_navigationmeshes.html](https://docs.godotengine.org/zh-tw/4.x/tutorials/navigation/navigation_using_navigationmeshes.html)  
84. Connecting navigation meshes \- Godot Docs, [https\://docs.godotengine.org/en/stable/tutorials/navigation/navigation\_connecting\_navmesh.html](https://docs.godotengine.org/en/stable/tutorials/navigation/navigation_connecting_navmesh.html)  
85. Godot NavigationServer3D: Path Queries & Map Sync \- Vav Labs, [https\://vav-labs.com/blog/navigationserver3d-in-godot/](https://vav-labs.com/blog/navigationserver3d-in-godot/)  
86. 使用导航网格 \- Godot Docs, [https\://docs.godotengine.org/zh-cn/4.x/tutorials/navigation/navigation\_using\_navigationmeshes.html](https://docs.godotengine.org/zh-cn/4.x/tutorials/navigation/navigation_using_navigationmeshes.html)  
87. Dev snapshot: Godot 4.7 beta 3, [https\://godotengine.org/article/dev-snapshot-godot-4-7-beta-3/](https://godotengine.org/article/dev-snapshot-godot-4-7-beta-3/)  
88. Class NavMeshSurface \| AI Navigation \| 1.1.7 \- Unity 6.6 User Manual, [https\://docs.unity3d.com/Packages/com.unity.ai.navigation@1.1/api/Unity.AI.Navigation.NavMeshSurface.html](https://docs.unity3d.com/Packages/com.unity.ai.navigation@1.1/api/Unity.AI.Navigation.NavMeshSurface.html)  
89. NavMesh building components API \- Unity 6.6 User Manual, [https\://docs.unity3d.com/es/2018.4/Manual/NavMesh-BuildingComponents-API.html](https://docs.unity3d.com/es/2018.4/Manual/NavMesh-BuildingComponents-API.html)  
90. 使用NavigationAgent — Godot Engine (4.x) 正體中文(台灣) 文件, [https\://docs.godotengine.org/zh-tw/4.x/tutorials/navigation/navigation\_using\_navigationagents.html](https://docs.godotengine.org/zh-tw/4.x/tutorials/navigation/navigation_using_navigationagents.html)  
91. React Three Fiber glTF Animations: useAnimations Guide, [https\://threejsresources.com/blog/react-three-fiber-gltf-animations](https://threejsresources.com/blog/react-three-fiber-gltf-animations)  
92. threejs-skills/skills/threejs-animation/SKILL.md at main \- GitHub, [https\://github.com/CloudAI-X/threejs-skills/blob/main/skills/threejs-animation/SKILL.md](https://github.com/CloudAI-X/threejs-skills/blob/main/skills/threejs-animation/SKILL.md)  
93. Environment — Godot Engine (4.7) documentation in English, [https\://docs.godotengine.org/en/4.7/classes/class\_environment.html](https://docs.godotengine.org/en/4.7/classes/class_environment.html)  
94. GLB black or too dark in three.js: common causes and fixes \| 3D Asset, [https\://3d-asset.com/guides/threejs-glb-black-too-dark/](https://3d-asset.com/guides/threejs-glb-black-too-dark/)  
95. threejs-r186: a Claude skill · Skills Library \- Bartosz Sokoliński, [https\://space-ei.sokolinski.com/skille/en/s/threejs-r186-2406bc](https://space-ei.sokolinski.com/skille/en/s/threejs-r186-2406bc)  
96. Implement AgX as a tonemapper \- godot-proposals \- GitHub, [https\://github.com/godotengine/godot-proposals/discussions/7545](https://github.com/godotengine/godot-proposals/discussions/7545)  
97. Add exponential fog · Issue \#24596 · godotengine/godot \- GitHub, [https\://github.com/godotengine/godot/issues/24596](https://github.com/godotengine/godot/issues/24596)  
98. godot/drivers/gles3/shaders/scene.glsl at master \- GitHub, [https\://github.com/godotengine/godot/blob/master/drivers/gles3/shaders/scene.glsl](https://github.com/godotengine/godot/blob/master/drivers/gles3/shaders/scene.glsl)  
99. Vulkan: Fixed Fog is no longer radial and fades according ... \- GitHub, [https\://github.com/godotengine/godot/issues/52707](https://github.com/godotengine/godot/issues/52707)  
100. three.js 指数平方雾FogExp2：场景距离感与大气深度的完整指南原创, [https\://blog.csdn.net/gitblog\_00112/article/details/154484398](https://blog.csdn.net/gitblog_00112/article/details/154484398)  
101. build/three.cjs · r137 · Владимир / three-js · Mos.Hub, [https\://hub.mos.ru/emiia.ai/three-js/-/blob/r137/build/three.cjs](https://hub.mos.ru/emiia.ai/three-js/-/blob/r137/build/three.cjs)  
102. Light3D — Godot Engine (4.4) documentation in English, [https\://docs.godotengine.org/en/4.4/classes/class\_light3d.html](https://docs.godotengine.org/en/4.4/classes/class_light3d.html)  
103. Fog \- Three.js, [https\://threejs.org/manual/pages/fog.html](https://threejs.org/manual/pages/fog.html)  
104. chrome-capture/benchmarks/README.md at main \- GitHub, [https\://github.com/paulirish/chrome-capture/blob/main/benchmarks/README.md](https://github.com/paulirish/chrome-capture/blob/main/benchmarks/README.md)  
105. Claude Video Generation with Opus 5.5: Guide \+ MP4 Script, [https\://awesomeclaude.ai/claude-video](https://awesomeclaude.ai/claude-video)  
106. How to Create Motion Design Videos with AI in Antigravity (Free, [https\://www\.youtube.com/watch?v=jBkPVdwZ2HA](https://www.youtube.com/watch?v=jBkPVdwZ2HA)  
107. Building a 2.5D Parallax Animation Studio in a Single Claude Code, [https\://help.apiyi.com/en/claude-code-2-5d-parallax-motion-studio-deterministic-mp4-export-en.html](https://help.apiyi.com/en/claude-code-2-5d-parallax-motion-studio-deterministic-mp4-export-en.html)

[image1]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAG8AAAAVCAYAAABIfLDHAAAHBElEQVR4XsWZB+wVRRDG5wQVRVGwK+ofsRuxF9AogrGXYC8xYBc1Foyi2IJdsVc0tpjYW+xYY8REUYMtamwRLGDsJmrs+v1u7nh77b17/0f5ku/d3ezs3N7u7OzsPrPZjigvSFAlb4G4Wp26dXTmFcK2lbSzUByVaXWO2W909lsEdca8RXEDnSiWiGKUyEtE9VFwgNpItJtWalpYje43qtvo8DW9xMVkpbmZRil36PduFJa0oSAoAgNri+tUcHVxKbFHWqE5aryxHcTmouX1s5bF7Yny7Qu5srjgbG9DcywsjhBP4L7mmxcSjxWPNOpXVaqSJ5hP3FR8RZwh3d91/UR8NeEb4hTxenGQ2KOFvRza0wYVNU4TJ4t/i/+atyltI/dvid+Ij4pr5q1U2KyB6ppJyQLicPEScdWg2JrVTbC0eIW09jG3023g2deKH4h7IkhevYh4oPi5+JjYx8VzCslby7+7l+Q/mjtYz0DOSr+CrpeJt4p9g7KOUd6UWegSrxH3yMmttGZWxMTZTHxQ3DhTkkOJJUdSQDh6VtdnzGdYWGFZc8/+1Tx8ViPs+8o31kXBwEriT5ITGcowUrw8L2wLScObtr8hZ7bsJsFD1n2HWU6cIF5kcbhvHzRnqDhdvNmKs4u15H1p/WCVg1f1pSE61jlU/E28MJBp0bfNk/uDzDtiboGwd4c4Pl/Q/DMymF/cS3zKCmG3HhhxvJbBOSNXxtQeLX4p3mYeRkuQbW3jqcVXVBUX5aRxT+v6l7hGIiOBGmyN2TY48o6YY8g1i86eKg7LimeB0I7jbyfuLq5vnhgOydnhGyaZ67SNJcWLxY/E/QL54uaLMV5xn7iBVScsDDKzYMV6jPpH7rkNlBgORL10/5muf5p3CG3Z0bzduzbUylBiuHPgONuK74hd2aIYzCjad754vHlmydp4vzgu0APriU+Ip+bktTBQ34dXTxevMn8ZPEU8TxwrrmvZJMFyncLs3VAcVZMjVXtnqw8G/QtxpnnbztLr7zVfi/vUGB9Sc5yxe2tT0T7fe6L4tuWWkkR1a/P84XTzyYF4on7JlndIdRMQSR4Wr7SyN2WQKY43lZuIM8y3C+w7DktIlkk2VAyViY3AFJ7GHmtIG4wTozzKWx+xnn1vvmWh7jApHqXraxmt8CELHOtc8eB8QaZSiYGGKFOIM7A9eNNyOULkEYV20p+0Na14g/iHeWYfYoB4p3m+kd0ylLQnBMr7SulnXSdELdXnErKt4Il0mi3CRokAGc4yMdBrBnQJ/WyHqlH/69mYEwZZ83rnynYyjwi8KxyoyeJ7VohgcRatLU50uxVtNQWhhOxtunk2101ErAGED05B6lAbaXVo0lkt+oyjp6mRZ5r9Am28nwSgBCUWo3imXJ0XV6LERADefY75zGOtD0FE+FocE/kgg2XEaVa+lRkg3iXeYvmZ1wJ4xnPmHsRJSxvIfB0dTNbEwuyMuEaN5yyPEfdO6rYCnonHfmzFbUwK1qBtIg9XrNP7G6cyUbx5XjTRYS+VDh52xokHmHd2+u0sIcwYjrpIOA43d+r8Wkknj7aSNc8agzfKPJEDtIcDBo7RAsR9yJr3iPlMbu4yAVAk0/nOPA2v6pgiwlf4PVloP93jRTUYcc3G/qLN9O4I886g4/H4DGLVKM7+sEkYZeFfRdxCvFvc0rwTiTDp4HFe+7J5BMCJGDBCFskF9VmDWK/o2MfN0/ywhdjbSpJ3zd8bYrj5Wkz+QC6gzDh60TxTHhjopUizzZPzBSmy3eGNoVHE5n/Eb83T2BGpZtjSpihRLBG1RrYST8zOSbqbZr6/Y6uAh14X6IVgYM8Uz06eWVs4/SAFxzHDwWOg2J8xuwh/ZHt9kzaQXSNbggeJXjB3hHQWpWAgXrdi9kiCR8J3U+ShkBk/zTjoKF/TsM3p1i75gioQi/G+9N8Ermw68+FhLqDyT0jWCTy/0cbIVtO1K1QKQOgmNU8HDzxgnhUyEOHgaY8WsTHe3jx04rj9krKxkQ94mmU/b43ZG4KjLQ7COVPNfwKhur/5rCQkf2oeFpmJIQj3ZPXYwV7RUlvoqPI8RX7w6Aw8mk08s/BSa6wrhLULIj/sHmqezaZbGGZeOHjMvLLBYyDYq7Lk4Gg5zOpI/jWYab7uEd5DpBnzGEvtF/q/IOgGCjYKgs7QuTlOYRg8OpsrGdxJ5usYs4sl4kPzNZR0fop4iPlhBB14nMWzIHrJ/K8mwhiJy1fm4bfLiq1EdqOER5eUAWQ4zC/mp0KhDgPJ+vikla+F7aFhuawd3UNTS2FhfF8QVKNYnM688eYd09M8kQF4NTMFIqM29/MlOsxMrqEe9yRi3FNefKPLyFAZ/EE5FWYaDkOi8p+5E4SnSpwa3WP+p0CZ7QTZov8BkU7/d6soKHwAAAAASUVORK5CYII=>

[image2]: <data:image/png;base64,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>

[image3]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAJgAAAAVCAYAAAC67CcnAAAJaUlEQVR4Xs2aB8wtRRXH//MUpVlAsIPfB0jxgaiAioWgoIh5sSU8FTE8aWJDhNjAQrOBDbFE0AiCBQWChRoTfWBQFLEbGwrYfYrYDZZ4fnt2753dndmd+333of/kn7s75Uw7c86Z2StNEKaP88a8RM9LzvpAom+JpNsZiR4kkirk0osxJiCRn0gaRK98LyGPGYpWqMrPWun2RK6DdXoip4PxEknE7S5RxCBy45oFg9WXntnGyByk09OpbYwIHkFxteKCWSBhY+PdWinLxLiI8RIRKHxP4x26GW3MJLMCAu9qvJ9x0fjA+ndz44qm0Oxi54KNjCsLuKPxLnWd9YglzwJzeZjxhaqFRJLuY9xJvTEFfh9k3Na4mYYa7+dsKK/bnaeVof1OuzuYgE3sF55vz7srWvcS9Jt3kI7QhxqPMJ5mfL/xQuNFxlOMOyvS6LSgRGp3CseQL8oEfMn4W+M/reCP7ffLEa83/tr4O+NTmko9cXVCLz1GLjORnkgaAou92vh2+Ybp4ljjF4x/Nv7b+DVNx/cV41XGk4zbqLzp/Y2/N37HeJ1c5i+NtxlvCC77WuO36/THyJVqF2vhYrlyLgsIu5fxYOO5xhOM29XpdzQ+1rjWeIFxa5UOrKxUMSK9+LRcyZi4OPsexuPkk/ikKG8YcT8H+zyYWQIE7GL8rPEBnbwYWF+U4GdyawWoy/NR9rDOft+llIKmu/hx4+mWyQbd1Hh/43uMbFCUnVobGPeRKxmGpJH0AuMn5ManRroRkMvBZB9v/KrxUPku6+IQ46/k1g2lG0GuqRpLz6Zv7O4fyOOYDgIWmB3+8G7O/wFQiFfIPcOQ29nPeKNcCeq1mMzIg42/MV4uD2PGcGfjWqu9ZZT2MLklRMZDonSUCAMTKz/18AzlG7aDO8m1+Aa5W4w0FUwGRqd+YvyM0go4Owa0aAALctdxdZTGBsFlgO2Nz4reHb22egkjmLV8Evc1Xm+S9uxmdPAm4x+NT1M7yKYTj5RvsEvlXmcMlD+xk7av3Dp+SG3F20ruvWK5KOiZxrM1uCni+Zk+80QQf4094VYw3wlUFchDCb+ppOXIo6o9l/Wp8Ax57PC++h3JexuPqd8x/2biw3oJ8ouH0S9IClYAy8shqpXRKf9J+RixLnEO7o0QgHjqZPnij+GJYo2njeAKDzLeKo+reW9gGyDspfb64q3wXt8ybhGlJ9AfNLvjRca/WdYH/L1fqAZaf7M8UMwpGJVZWHZCxNB5nxBlYLdMh59rfppOPPB347GWtKu8X6ca3zApkUFO9JJQLGxSkLk+K7iCxYvaBXHW540/lce7NQJXBs9UFYwH4i9i5KUAOXgqvNFzq5S6i5khheCKTvlHdDPHwEAxtRYwB7R0gkRjrzTeIg+wN0yWcG0nRlhTSA4VqzQ84TFwzezePxlfa31gN58nD+p9smoke/e/wLQjzM135cH7UAeJv74vD7YZ30trvkYeW/K8OCk9Owj0UWBisD06eTlgCH6k6GReCkzsuuCW6dHdzAh3l8de/zA+X5kgP7BLQ9WZR81ArFBSXhvVirCjib9YAOrubXyZuEYJnZhreaCxp8stxpxcbWCMP5dv0CGgRH+w8u+Wz/VhNZ8jP91tkNfNImCFiL+4frr3gKLHMNdZucg1nfRRYBH+Ijd/aHYOT5XHX9yVbKuh/TcX5MQH4q//yN15A06Lb5Ur92yoyrcr1W/8oLhYCzZXq9SszdTASv/C+LFuRgcE3rcZH69WgB9/Yir53JQESo4V4gBxhso9B5e/X5dfDI+g3TNOkJjtG5U3lxyFmRRM5OowHFginbuoHeUKW8KFul4JzreiKBiT34D24qN2IUabXJC7hgLrqgJxlZybjJdVb2mNJYjmjgyPkjhwjTcyhODxnVnIgHyum0qBBSP2PrSbMQYbdDjFyM33ixMDYMAny0+Olh99O6vQK8+OQFEpW0rcUEtpe1IdHCyYGI7oG2fKrAh+KcwtOYcXTpaQieVQwR0UruZV8rFsKj9lvcR4pPx0dZT8pPpq4+s1PTmxaYgZn13/Uh9rTsCMXFw2shkT6R1ULvI64zd46WQ2WCVfyHOE+4qQq1CDjUCbY9dHC8bPyb8IcH1RCuTjwQgbxhF1lkfujQj6+FzQmGXI54G3yS/j1qj1/Ss73BVyl7IIQ/07QizkirbMtguon7F2twZ35zlQlIX5iPzz1vPkioaJ5527PK5lUCgUg+9suFusBYrBxSZ1OKgcLT8AcenI2K+Rn9yI9Z5gLb1TrmQcfsjjzopFRh6KwlzEYE6pwykSz5HCCfLrgyNNfu6k3sWCfENdLT9Rd9uNwZoSf10pt0olYE4JQ1CwyMvVqxIvVAYMnNtvjvqXyO9gPmr1zpLHIAhlpw+goJUUyqpxL/NhuRX9l/GvcmU5PS4UAanvlV9bMIm40B1UBdgBK3W4lcDivFxsqFAF3Sz4gcYPyicTa0PcSd6CPNjm5NqAhcIasTmpx5w1Vot5O0BN/DQdI0+7yRWsiusiYBlQZg4BHGK+Jz9UodyZWZokc+1APEVcxfg2ajJqsFsttKjmbK2qb7i6Jfj3zjPl3x2H9IW5YEMy/5t38oqB1rMQTBK7lF8Gxw71iZoJiW7mMFI0+CmO/rCoK+tfrFDuW16jYATpzVcJYjQWD4Xj5npLK4VV4gTLpsKavUMexDYL9GTjp4wLJvAt8hN0A6wpE87GRMHOli80aCtYG5ThBLxP9TYd+2b2zCaIx7h9GI53G9AOd4knyr9gpCwfa8qc0UYjH5e/qN4pubcguN3zjG9W0jr2yhdiqfXmjnZHct2K0rkYRMFwcc1ks1FQMO6YAAuN+yduYnezudidm0RyVoVaweSLgoI1E8z7F+WTn1Kw1UoqWEB5+eaLXCxDYkC9hAnyORVw1XwpWJ4S9IuykX8oDxsK0BdQhqXWmzsGO8Lk4m4IlIkpj5MvPJWwVueKOChU/xAg9mMnX2XZ6+Q35xfLDwnEZsRxNxlfJw8RiLHOsLoE/3YwqqwXikaMygLgRg6Xn8qvkMd13cWmH1gRYqD0ybce3uAoa0RlGBsHj8Vp0tzARmTTdMeyDMSjS4y0Skqk59Ar2kuYK5gITrMQK9K0xi9WA5KO+9lf7h6xYMRhXEK+UW7ZKNfIAMj1umEit5HJ5WeT3rTdG2WdQJl95XHbSGxbDE7inIbnqAQVHieP1Tq3B2X4L1r5VkekEJKeAAAAAElFTkSuQmCC>

[image4]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEMAAAAVCAYAAAAdHVOZAAAFNklEQVR4Xq1YWcyeQxR+xt/+fmop/i7Kry2lISWkRIngwlZbFaklVElESG2NtRekiVhC7GtRDaG2xBISS10I0VgSwYVQ4QLhRrhyy/PMmfebeef95n2/70+f5Pnn/c6cOTNz5pwz0wIFuFwQMKx8EDTGBkFDvg0Qbdat26904j6LmNSCJjUoRZ+FpCjJ+6Ch2i2oYQr7d6bS9qkwdVYDJXkfDKzaoVjqzuSjFOzKdmr/9WeC7OcIBYsovZ7fi6vOaMjV9Bu2SxhYMUV5pvir0/BB5C3kUdAhDwFZ3gc2eGVznrojSig5bhBsG/0wr3WOkKeQd5OHkNtVOkWErh3JS8jHKBhL+3O0mKqjpNghT7tLqh6tnT0wTdxNbO8gx1utJ/PvS27i1xlpf9XZhUF0GpjUoBJajZ3E7ufYntziih5GyQvIT8jdsr6A0tAh0GqivMzWYa3ojZxLPk2uJXfodRewC7mRgzdm8gA3h3+OJ5eHdpzzHMv2TPKYqFehVGidithi8izyBDJNx/nkClSLLXmgLlcNWELRZfD23Ci/p4e1hfogOM2zjnwWNk8r9iC/gIpncxFyxEryWpHdr7G9i1QevgiLpuleszk2xxJyDRUfZPsxeTDiKBXu72GbScSt30dC63H4ju1H5HWwdV7pas6QKq7g3zdgN0srZpO/wgqowRakkzyXvIbcG5ZOm8lvyMPIF8jfqTozGVTCNHbLgafDTvI3WFRVi5ZTP6WObgBDqzkPpbY2fx65Gra2+2D7ySHdd6H60WF4Afv/ZLssk2vzx8E2LgtyyBbycVhtuThwStcE8FXdFzBd30+Q38KKtgYqMv8iH4jqA0HrmQq7QuUQvY/2r2nEZSnF30dzjxHO1PU4+YNcWg0OjU5NOSynCEvJH8hV5JizRUS0+0NRput7P3KLk0NcSC86ifyXXBFNpMZaDeuVqRRY7cx2Cbwl3WbqnJN35FC1VWTIe4Y4vzbhX28U3cpmK6lcrR4wqinDQGn3c2grJ99DO/84i5qIVn94gQ6K6eEuZ7tX6NA/I3o3YjJsOb8/RFtkBPWZbH7h96oo8s3ubK7m11p+L6TgJSivLa2ECVjhq6DNLYSFbwk3kD+RhyKu9XPyK8QnsyJOeS9blcNyKCKUFqpzM4JMjriUPLGnFXEh+R7sRdoKbVqb1D2cQrXiLehVClxEfgYrQoqkGdzJI7AQ164UKYfDbqWn1B/kOVQ8f4TpaozsKkUeSrTl5EfJd8jTJMjs6KeiQWvTjbaevJ3cQL4OG5/jKthtohsN6Ynn2Am2YZ18Cm1IDpID1K9TeJ58krwX/r3gqkeMzOr9v5VfOumjgzzHbCo+zPZVDnmG7dvkf0hTFNjTO9r5OpYfkKANrYOuSYcjYE6T7ibaVF/9WrVadSfsnTGvJ+3jCEEVWVfPl5ADopKMKmrmwXJyGjnHWWRMJI6ooDDV4viW4C3UnGzE6d3i/MnpJpkP7xT8DZvHw9l/I8yCpe2aPnZ0eFqnbjGtcYLfB8LeRPWiblgAi1Zdv9prH0dEgb60MIWRrsooraEhCKjJZedGisLbowalyNfk2bBaoFtMhVv/iMqN69V4KiyN2pGPrMF3aj5FRUiRHE0DY5QpOl6Ged6jqSbUpckvRYae2Sq6zaHOv1z1uNKTXDeHHkmvwMI4gR+6iA1flK5WjOvn1wWvo0LMed1t6M3TNdb3u3FnIX5zJekcl4Cqs/hHt0Uv5DMcACu6b5IfQM9nlzvCQ+kopy5zw66gDqXE+eT9iFdvEf8DeP+Ugg1iGyQAAAAASUVORK5CYII=>

[image5]: <data:image/png;base64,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>

[image6]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAE4AAAAVCAYAAADo49gpAAAFhElEQVR4Xs1YW6xeQxRe4zin1aoqSrWVnlP3W0ndqUtFUB5UIkJcKy59aiKqqh5c4pIQ4UFCQnioiKRoaTwIxYPEJUTVLR5cIiI8qHvcXnzfrJl/Zu+57P2fePAl37/3XrPW7DVrZq2Z/YuRgPg+ESSNWVEFTe3hbGNM3rKNfE8dg05hVC3RLXdUVZ0UnA8lZBzMiBLkm520eUnu60iM+5um6GfbZ8BVqO1ItYuksRmepDlBH50i4qg2uyl12nQv3JX0WxgDZznyPofd0NkBuB4JLrTPeEHGxf87OgKaiWRGZwf8zgbPAq8H14HLwTngSKS5M3g3+BJ4J/gEeAc4P9L5j5B4mUO/FZHXaUSDq2R6aOuNPUQD9gh4A/g4+Bn6fAgdjwc1uRz8ClzgfKbdJtzfj+uoV0pWX97xsk5J36OrvY9GE2YCFkvb0g5wRdHmDXCxk80AGYzfwWvAKXCFeu+BTzsbYhRyrkzKJ5xMkURvkhimi6CbmYbYobT5RHB1/WVJI4NyEa6/gPeqyOpcDX4DPgruA46DX4A3gkxthZHD8Pul6GoMyLjYG4lRSxDFYAp4LHgZeLJouiEd5EDXZpH0l+IkcE1D0m20o9iAmxdE09XjCtG03Czqx4Xg9+BVEgdO5FDwZ9E0DwiB2w+XU8AzwXkQ7OWezwGPFh0fx8t76hwP7q7WdXDZM2jPgVtFHV0NrgWX48XTegzeY4moXUA/253A/YUbhOrz91bwT9Hiz52TE/IjeLFr9zgE/AN8tiEPd8vE1kp5W3RiaH8peDO4QXSxnAteIvqOx8AV6IDlogJjCzoNOWAarzPa4e2iqy6DYjTSwFVR6sccbGzRt7XrVNEVdgv4E8i0bgfuL+GE6+7cxjzwAvBr8FXwbNGJWgB9LpR3jK5urkTuzg+Dz4MsAVVwxdFoKjraVfQYcB14UEOrCZ6bJkTPUQuNu4qmE+uUf445XZLNOxs4zvQatLwuujJ2cXKulu2ik2siW6YqA8fBJh06wd7gx+AzwgxS8D2vgZ+KlgKCsVgLo7dEJ6wXZsEATplrhWlT/wpjXWKtoW5MBo0pE2TGXrkzMhXjM5lFq/8xCM4TTRdOAifS43zwO9G+2jXuV9FNxCLxWWRP0cDxDOhrNgO3Bdwmeqzx4ObzLni6fcp0FoMOMhCkT090bGYU7Og4l/Ii6CzSqyWX/IPRs+fhonUql0oOhkHlxvSA6EGYK4Nns6NEB4aUM5/jepuEfugejzDcfVc6WQpji/1HouXHB46H6VfAD0R9s4qigWOJ0MBVQAeZmpzJOc6YjrJoLg2Bc3eFSDpojSvpJPKBADeGE3GXaIqMuZYjRIv5XNH69b7oYLniCQZhBbjVDNKt+RL3xK+SduD8iosCZ9EROO2Rs8wA0Zn1olv6PeCTojPvc78nTGFzSCI2gGthDWT9+VD0gLveqD+sQVdKqEv09VvRFUzbubi8DN4n7W/b5iup94kMUtXWIQaOm8U2E1KVVjeJnSBzhpNlwTMOHeTMniZan3jIZL04DhwN7y8PPkIhcFVMFT288ivhb9EjiOc/eC83CJ+aTC8elTZCzknmhsBVOt96F35id1l+XgR/Ez0XcrdmXeS58Qco8gz4FLhK9GuFmwV8MW+K7sbTcmOn0zyVs4WfL9yOucq4yw6+/Txiv4KggSWmHbhkHMnWyqAwVTiYHGcGVQvusvuC46ITz/qVehJA3WNEay3rJb9uWNNPgBXrI/9lWYx7jps6XsaFw9j4slBB7fUVRGasUzxnJch3nZc2kdHJiEowOjGg/eeJHHH3LFNe5nV45cxGsiqG8MShYEFneKTojVi126xDo6O5isQ2EQTkm/LSGoa3aGG46A3QrVrSSMpFVjUROcG/XJGr04VpjjQAAAAASUVORK5CYII=>

[image7]: <data:image/png;base64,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>

[image8]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAL8AAAAVCAYAAAAXbT+OAAAJGUlEQVR4XtWaV6xWRRDHZ22IWBFUVOBiFxXsFctVUbGHYEElgh1FQRF7AcWC3dijxERsKKIG7KJGH9TEEqMvxsREHzXx0QefnN+Zc+53yp5z9qsX/sn/ft+3O7s7Z3d2dmbPFRmAa3ztKTzjeooiFMoLBYOAch3Ka9ZWDJ7G6ZEb3wv69CmnK6coN8jUFETXJqyVyoUpFSbVQJl8WfkgYb2YbaP156psmddvqPJm5fbK15TTUnXh8A3p320+yd7Dr4W/tBaeZp6iNlHTY011GVps5gNdTVCOyBZF2Ei/b6efw6VDm6OI8ieJa9ZX7hQz0WFj5enKLZV3KK+Ly2tQPlYGlWKFykLBIKBch/KaTsDTe1zkqekJmhvXYVQPSRQ6FFruq/xU+axys1xdIAp9toIDlTO0p7G58pHKJyRVXj9avUQBlU0qK9cOrAMqdh71D02s/JZydL4ixtbKO5X3iHngFuFRxFNUAaRnKc8TC3nAKOUc5UHKXeKyDiGtnJMNxXYXA+0tgV6guefrBrqqAcbQpEF0VZ96FIZ3E8W8OmFEGhruRMbVr3xOeVa2OgN6JTQaI/nEs7OYJBbe7CGM4+Rq/bxcOVO/nzIgVXjG9kCcNUE7vU8/v1R+IaZIZ1GpdHYnto3Wu6DlJmKO4ETlntLWgjehSBOiTeBR5RnS2MSMMlL/Hq+fZ4p5/GXKXeP6PNgkB4vF35cpj5MQTWOJ6KNeOgEhzmKVZ95Zg5PEbnvgjmnBToKk4jblK8onxYz/6LTAOoPgifYK4gQ4+VhkjOI35TViC1ENb3e9Q8XwHyj3l4YIJ8B8Z+u9s/Ju5ctiJz12sHv8mYBrxsXKPuUByu+kEZZUjRvDpWXYSH1iNzhlyfWDyvOl6RO3dXATsEoVJSlilx8l2QloC/4J8peGofm2lS0alXh4jn9OwCXKP5XzJMT4Q1GmSFm5H4SohAYkiR466hKdSWZJapMRdlP+IhbCcMNzg/IBMWM7LP5+uMm7Ifr5oZhDwFjp929p3TY4gXCqFyv3ydUluF8509lG6QlOUP4ottBFxNPW3Po0J+1FS12ENQqQwpB+Ul4riSEVGhUKahAm75fKLAJGiZPSdXOs3QCdfWKsSc72iXI/sZYYNF71e7ENtJdYvH+JWFjB74vEQj3kmYOPxTw1WKT8SMzzj3V2cmwhdptEnsipwelAObkGvyknnKG/xyVKsB12xskTF2fA5rtQumz87HR28i3K15V/qRrviCUcPHzLKDyOB5FMiGAHkB6m7LsHRePvPbjhOEfMU2oo5iZjvTmZOrwp5tHx3LTF+65Rbqq8QLlCea5YfpPv+1blarFkl+hgpXKymEHTT79yqthcoeM87YHbGjYRdnW28hDlArFThhNlczEbY5PlwaZ+RKxdWViUQ17lMNC5Tq5Dyc/E4lsGJrvmaAxAyMBZmZAWgUB/jl+8TijH5DWo0Ccxfgt7PIKeohw8EuG7j2QPr0xYgpHOELuMCN+I1j/6zxLz9AAvjDFixBgu/U9Tjo/rDdaWN6sPiyW7bJBTxYwXr413JjxGN/X+kdGTG3DK4FgJX04TyzG4amU+tVd3pNhJw3rk0Sd2uhxVmJpCQWcwWnt+Xszrj8tXdhTxA3ToOTgWmWiS02q6yGvyfXoTg2eNPxTh/VeJHqv8XMzw+sQ2OjoQb4frYujTkZZLIwxi2G3EvDPemHAHQ8zfaA0TOyHQhZyBUIa2GPNc5WyxPpL8kFsg3hcQdrE2bAQ2DfpyuiB7jPJSsU3BbVMeXGfSb+5mp2ymsuXRrzLRBLl6lCKO4y44yeI5bvm/ihuVVyifETsV+M6D88YND3KT2E5tbdPUKVoNvAuLyHHspyuUEeaFIjF+juhhNcpinCPEwsU6ooN3vlIjYPT/Ku8VCwEwCIyJjchYDRTUKhgEBfRD6FOLRmt3hP55Q4ovlxi/T+yalOSVeeJzitiVJJED16ZLJNLbsSmmacdsAkJITpqrtDxv/GxO2lOenFLdhmNSSIBuTxX2K68X28Vck3G99a5EiVQk/5JyB7Gj7j2xJKd7KCxwDULka2Qci+oi458vGH+1PLEq88LbyBCyyGUguWSumfM5Oi4hCSEQHpaQo1qVQmVUwM0OhrdVrrwKxOoni/9lZ7LZ0RWd+Bwl5hDHiZ0kLygXioVTyWlFmM3mZ3Okb4xwZMl4KR1BrGda3VrVw8BDEMf96rIJCGUsJscX4Ahe6uxoRFFuDPBiZPQkVOz+FlD2FJm74TKgO5ONDkZX8r1Br+cvGSvx/DgBQoAqoAshBAvfoMv9brDqhQ16Mt93id2oYCSEGgEoeRIDBhmtZ6VUAzwzRhsonsEQbUVEQagU4sUZg/kb3spgrYIHvFL5g1jMloBdTBKTYI2qt1TM+NFvW/1gUVioVcrZLjrKSIQcV3B4Ao63F8VOFI5PJoJX1ng+XlvjUdlkAIMgFuRYp5x+U/BOCd72ULGwROniz0qSaIUiMX6eo2H8XlU6Cjb0SrF1ycf3/WK3NBGaU6U56ebl1z0w0cSXvAjBOBPgydJPT31i/IA6SBzNTRELxdFKhp94SjbTV2JJD4kQ3m6m8imxqzOy/rfFXnawIWhHOcZPLsF3g38dKGUcniFLV/zu7Df/xBUKNtbPYjcbAwZXCb+etcg1Y+6fFjtRk3ibTUDcT+7FpvegxcEjtNN28NCu1uPEbnmWSfVLhZzxDwyL8WPAGDrtF4klZhglNzErxIybuJFwiRNmtTQSHxLqqcr3lcvjcv53mxAsNv6wRwyTkjpBdJwrtml/V/6n/EcbfSP2prO6dQqRYI10ujonSj7FW2Y2ANedj4klmGzenGgTg3QNPRmkZZRph2F+LXazU4W850+A8XOHO0kstsPDc7OAp+R6jP8VGp+yhD/ENsfQmMSy5BbcNmF0STneLXur0XGUTUk0PiEdiVcUh8a/02FgNUIsvwzWjL/ogdNgLnEmIbFzJQoaFQq6gx4NEwS8Gx6WOJybBG4VstdgRW3LjH+is5ODEIbFWahtE+PH878q2ZcnC5TfxrLI9Ks8V2q0Ifxiwbm+5NqM/6o0FPVpDZX9VFZ2GL0cq0do+5HKOigrr4Gn2f/AbwXOV64dzQAAAABJRU5ErkJggg==>

[image9]: <data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACMAAAAVCAYAAADM+lfpAAADIUlEQVR4Xp2VW4iNURTH13ZmMBoMCSNiZDBOrk9CDYlGicklyiSekFIKZVKaRIkHLx5cGh69iOLBrRE1ZWqUBzXkUiQPyJOSB+W39t7nnP193/7OmbHqv9faa6299tpr30QCMmGnTF5rmanuMwJVnhxQOPEIKDOsRoDq5og1TxVZUqivyHlVHCYxeBysDRSRiyiKaIva91gApoP6SDn+m4IQZXEUWAr6UX2F/wbvkV/AFYNgANxkxHr42NLAWgllKlqdEp4zwGXwGn1noJ+A10b4fTCAvApeqFahiircsoijpZI+mbpuUx+9R+K2JU3t4C3+V+AT08b8yUKq5ePsBrYG/hn0IjckzZYajdu2T6A5s+Ikq1BthaQHjwFdyN/gJ0sujsqDObzST+8PfFY8qFJkazKJpnxSoaaAC2AIbHWqMIIdPJPmJZ1fRpPJy8XS8K53nk8LeAKe4xI7L0obwDtxt2uq1WRWnE/xqqTIF2k5+AJuSXBeEqOM3b7v4CxoTJoT4XXLV4Md4m5imawcW0DQGQ12gh+gp6L2K3DNZJo7yCRs9KAX8pdnF7MNnBB/6zJJxBLymiba8xg+wLenzeLGdIE3xlVlUirRlKt9RKcht4h9j9LmXLJBmxH6kAeNvi/JARp4LXgMboh7f/xk0o3rXfgu0IR8CX7a+3eDw+LOln4n+4i/V1y1FvkYFfKLUrZE9EobuSduv1VfRzNXXMCH4l5mPVelv0m3YgX4CbYArW4PWIeZP8wcQO5Fngc/BI6C+ehV1q/HvuDhuhfT0QReYfhr3OHUCuiz/0xsteQq2ANmg7rySEca6zrsnLizwYSm3i9yE+015Fb4QRRPjfVV2e5E5krpT022tmxaSuULxW1Fm3Fc/6sG48sRoZXgI+Z2HDoDrw6g30Yrqjni3q7jyA/w2S3hjU2H9quxTXxWrw2Nzl9fZf3Rb4PxgbnDuKrqf6eHfzP+PAfmCPJ+sduamquSRCa/iCKkhFHP1ZmS3ujWGH2vzBDyMXGHWRM7BS6CZVK+ZalJMnOOPEO9GYVgmLZ1tFo1nVShF6IkZ4L8AzoBW1Ayg8MfAAAAAElFTkSuQmCC>

[image10]: <data:image/png;base64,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>