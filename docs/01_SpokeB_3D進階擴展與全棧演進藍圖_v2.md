# **01｜Spoke B：3D Factory 進階擴展與全棧演進藍圖（v2.0）**

* **建立日期**：2026-12-13  
* **文件定位**：承接 Spoke B v1.0（Phase 0 ～ P2-6 基礎閉環完成後）的中長期全棧擴展規劃，將 3D Factory 從「單件資產與單關卡自動化工廠」升級為「**全品類互動 3D 世界、角色表演、局部編輯、資產語意檢索與跨 Spoke 3D 中樞**」。  
* **硬體與架構對齊**：Ryzen 9 9950X / 64GB DDR5 RAM、AMD R9700 32GB（常駐 `:8080`/`:8082` LLM/VLM）、NVIDIA RTX 5080 16GB（中央 `gpu-lease`）、AMD iGPU `renderD129`（離屏視覺 QA 與錄影），以及未來擴充之 **RTX 3090 24GB**；全面遵守 `personal_unrestricted`（個人研究自用最大化）與 `commercial_clean` 雙軌紀錄原則。

# **一、從 v1.0 到 v2.0：八大橫向擴展能力總覽**

Spoke B v1.0（P2-1 ～ P2-6）已鎖定單件道具、分件、模組建築、M12d 綁骨多動作人形角色、9 道 Tier-1／Tier-2 VLM QC、Web App (`:8790`)、Discord Bot、Spellcast3D 側車 (:8795)、空間求解器與三引擎遊戲實戰。v2.0 瞄準八大高價值進階能力，並直接打通對 **Spoke A（H3 動畫）、Spoke C（Elio 3D 視訊夥伴）與 Spoke F（多模態 RPG）** 的 3D 供給鏈：

| 擴展模組 | 核心解決缺口 | 代表開源技術與工具（2025–2026 基準） | 硬體可行性標註 | 跨 Spoke 協作價值 |
| :---- | :---- | :---- | :---- | :---- |
| **M-A：臉部表情 ARKit 52 ＋ VRM 1.0 三渲二** | 角色目前僅有身體骨架，缺乏眨眼、情緒表情與語音對嘴能力 | [CaptureForge / FaceForge](https://github.com/H0wZy/captureforge)、[MediaPipe ARKit AutoMesh](https://github.com/arturwyroslak/mediapipe-arkit-automesh)、[VRM Add-on for Blender](https://vrm-addon-for-blender.info/)（`bpy-vrm-format`） | **RTX 5080 16GB 現在可做**（純 CPU/輕量 GPU） | 直供 **Spoke C（Elio 3D 視訊夥伴）** 與 **Spoke F（RPG NPC）** |
| **M-B：影片反推 3D 動捕與運鏡提取** | 動作僅靠文字生成，無法精準復刻動畫名場面或真人表演 | [GVHMR](https://github.com/zju3dv/GVHMR)（TPAMI 2026, SimpleVO）、[RGBMocap](https://github.com/toyxyz/toyxyz_RGBMocap)（HandFlow 手指＋FootMR 腳部接觸＋多人相機） | **RTX 5080 16GB 現在可做**（\~3–5 GB VRAM） | 直供 **Spoke A（3D 動畫零閃爍重繪）** 與角色動作庫擴充 |
| **M-C：非人形生物、可動機關與可破壞物理** | 目前僅支援人形骨架與靜態剛體，缺四足怪獸、開闔寶箱、車輛與破壞特效 | RigAnything／UniRig（任意拓撲綁骨）、Articraft（可動關節 URDF/USDZ）、Blender 4.5 無頭 `Cell Fracture` 預破碎 | 生物綁骨／破碎 **RTX 5080 現在可做**；高顯存重型綁骨 **需 RTX 3090 24GB** | 大幅豐富 3D 遊戲與 RPG 互動機制 |
| **M-D：大尺度 3D 世界、地形與程序化環境** | 目前僅能生成單顆建築模組並排小房間，缺乏大世界地形、森林與城鎮 | [Infinigen / Infinigen Indoors](https://github.com/hzxie/Awesome-3D-Scene-Generation)（Blender 程序化世界）、[HunyuanWorld-1.0](https://github.com/Tencent-Hunyuan/HunyuanWorld-1.0)（360° 世界模型）、LLM 程序化語法（SceneOrchestra / WorldClaw） | Infinigen／量化世界模型 **RTX 5080 現在可做**；高解析全景重建 **需 RTX 3090 24GB** | 一鍵產出完整可探索關卡與 RPG 場景背景 |
| **M-E：語意化 3D 局部編輯、換裝與材質變體** | 模型 90% 滿意卻需整顆重抽，缺乏「只換武器／換材質／戰損版」能力 | [MaterialAnything](https://github.com/3DTopia/MaterialAnything)（CVPR 2025, MIT）、[MVPaint](https://github.com/orgs/3DTopia/repositories)、[VoxHammer](https://github.com/Nelipot-Lee/VoxHammer)（3DV 2026, 原生 3D 遮罩編輯）、HoloPart ＋ Blender 材質節點變體 | MaterialAnything／HoloPart／節點變體 **RTX 5080 現在可做**；VoxHammer 全精 **需 RTX 3090 24GB** | 單一主檔衍生四季／戰損／陣營多套變體 |
| **M-F：3D 資產多模態 RAG 語意檢索庫** | 資產累積上百件後無法按形狀或語意搜尋，導致 Agent 重複生模型 | [OpenShape](https://github.com/Colin97/OpenShape_code)（CLIP 對齊 3D 點雲向量）＋ 多視角縮圖向量 ＋ Hub 既有 **LanceDB（`rag-mcp`）** | **RTX 5080 16GB 現在可做**（CPU/輕量索引） | 實現「先檢索、缺件才生成（Retrieve-Before-Generate）」 |
| **M-G：跨引擎風格化著色、LOD 遠景代理與 3D 列印** | 缺少動漫三渲二跨引擎材質契約、大場景優化 Impostor 與實體列印輸出 | MToon／URP Toon／Godot Toon 預設、Blender 無頭 LOD0–LOD2＋Octahedral Impostor 烘焙、水密 `.stl`/`.3mf` 壁厚檢查 | **RTX 5080 16GB 現在可做**（純 CPU/Blender） | 打通二次元風格遊戲與實體公仔列印 |
| **M-H：階段式批次工廠調度（Stage-wise Batching）** | 連續生 10 顆資產反覆載卸模型權重浪費大量冷啟動時間 | 吸收 Spellcast3D 階段式批次架構改造 `dag_orchestrator.py`（`All 2D → All 3D → All Retopo → All Bake → All QC`） | **RTX 5080 16GB 現在可做**（受 64GB RAM `<= 2` 護欄保護） | 整組主題資產包（Dungeon Kit / Town Pack）一鍵夜間批次產出 |

# **二、八大進階模組技術設計與落地細節**

## **模組 A：3D 臉部表情自動化（ARKit 52）＋ VRM 1.0 管線**

* **痛點突破**：讓 AI 生成的 3D 角色不再面癱，直接具備眨眼、皺眉、微笑、驚訝與 15 組母音對嘴（Visemes），並一鍵產出業界標準 `.vrm`（VRM 1.0）。  
* **技術管線（全無頭 Blender 4.5）**：  
  1. 匯入 `hero` 綁骨角色後，透過 **CaptureForge / FaceForge**（原生無頭 Python API，支援渲染頭部並以 MediaPipe 定位五官自動配置臉部骨架與 52 組 ARKit Shape Keys）或 **MediaPipe ARKit AutoMesh** 自動注入標準 52 組 Blendshapes 與品質檢查表（檢查空鍵、左右對稱誤差與破面）。  
  2. 透過 **VRM Add-on for Blender（v4.10.5+ / `bpy-vrm-format`）** 自動綁定 VRM Humanoid、掛載頭髮／裙擺／披風的 **SpringBone** 物理鏈，並設定 MToon 三渲二材質後匯出 `.vrm`。  
  3. 同步輸出「表情審查拼圖（Neutral ＋ 8 組代表表情）」納入 Tier-2 VLM 驗收。

## **模組 B：影片反推 3D 動作捕捉與運鏡導演（Video-to-3D MoCap）**

* **痛點突破**：文字生動作難以精準描述複雜武打、特技翻滾或特定動畫橋段；直接從任意 2D/3D 動畫片段或手機實拍影片提取真實 3D 動作與運鏡。  
* **技術管線**：  
  1. 使用 **GVHMR**（SIGGRAPH Asia 2024 / TPAMI 2026，內建 SimpleVO 重力視角座標恢復，實測僅佔約 **2.8–4.2 GB VRAM**，遠低於 RTX 5080 上限）從單目影片反推世界座標 SMPL-X 動作軌跡。  
  2. 視需求串接 **RGBMocap** 之 `HandFlow`（補齊手指細部動作）與 `FootMR`（腳部著地與手掌支撐時間軸修正），並提取攝影機運鏡曲線。  
  3. 透過我們既有的 `motion_retarget.py` 無縫重定向至 `SkeletonProfileHumanoid` 56 骨角色並打包進多軌 NLA，同時可供 **Spoke A（H3 Studio）** 在 Blender 直接算繪零閃爍 3D 動作替換片段。

## **模組 C：非人形生物、可動機關與可破壞物理資產**

* **任意拓撲生物綁骨**：針對四足坐騎、龍、史萊姆、飛行魔物與機械臂，突破人形骨架限制，引入 **RigAnything / UniRig** 自動生成非人形骨骼與蒙皮權重，並於 Tier-1 G7 新增 `--rig-type generic` 支援任意骨數但仍嚴守 GPU 4 骨影響上限。  
* **可動關節道具（Articulated Props）**：以 **PartCrafter** 分件結果或 **Articraft**（本地開源相片轉可動 3D 資產，支援 URDF/USDZ）為基礎，對寶箱蓋、木門、抽屜、槓桿、砲台自動標記樞軸點（Pivot）與旋轉／滑動上下限（寫入 glTF `node.extras` 的 `joint_type`、`axis`、`limits`），匯入 Godot／Unity／Three.js 自動生成可開關互動機關。  
* **可破壞物理資產（Destructible Props）**：於 Blender 4.5 無頭腳本整合 `Cell Fracture` 預先將木箱、陶罐、石柱切成 8–16 塊凸包碎片（各自標記 `-convcol` 與 `-rigid`），匯出「完整版 ＋ 破碎版」成對資產供遊戲戰鬥直接切換觸發爆裂物理。

## **模組 D：大尺度 3D 世界、地形與程序化場景工廠**

* **雙軌大場景架構**：  
  1. **高互動程序化世界（Infinigen ＋ Blender Geometry Nodes）**：將森林地形、山岩、樹木植被、室內房間與中世紀城鎮封裝為參數化 Blender Geometry Nodes／Infinigen 模組；由本地 LLM 輸出高階世界藍圖（生物群落、道路拓撲、建築密度、高度圖參數），再由純 CPU 確定性生成完整地形 Mesh、自動切分區塊（Chunks）與生成碰撞體／NavMesh，徹底突破單一小房間限制。  
  2. **360° 沉浸式世界與天空盒（HunyuanWorld-1.0）**：在 `personal_unrestricted` 模式下，以量化版 **HunyuanWorld-1.0**（支援 Flux 底座）從單張概念圖或文字生成分層 360° 全景世界與天空盒（Sky Dome ＋ 遠景幾何代理），搭配近景高精互動 Mesh，兼具開放世界視野與 60fps 效能。  
* **環境光影自動化**：同步生成與場景氛圍一致的等距柱狀 HDRI 光照貼圖與跨引擎霧效／太陽光參數檔（`lighting_preset.json`）。

## **模組 E：語意化 3D 局部編輯、材質換裝與變體工廠**

* **不必重抽整顆模型的三大編輯武器**：  
  1. **重繪與換材質（MaterialAnything / MVPaint / Spellcast3D Marigold-v2）**：保留既有的完美拓撲與綁骨，僅輸入新文字提示（如「生鏽青銅」→「冰霜水晶」）即可重新生成整套去光 PBR（Albedo / Roughness / Metallic / Normal）貼圖並自動重新烘焙。  
  2. **零件級換裝與拼裝（PartCrafter ＋ HoloPart Kitbashing）**：將角色頭盔、武器、盾牌、護甲拆成標準掛點槽位（Socket：`hand_r_socket`、`head_socket`、`back_socket`），在 Web App 與 Discord Bot 支援「把 A 角色的武器換成 B 道具」或「為既有零件補全遮擋面」。  
  3. **原生 3D 遮罩局部編輯（VoxHammer 觀察與 3090 路線）**：[VoxHammer](https://github.com/Nelipot-Lee/VoxHammer)（3DV 2026 Oral, MIT）支援在 Web App 用 3D 遮罩框出局部區域、輸入文字或圖片直接在原生 3D 潛空間局部修改網格且 100% 保留未選區域；因原生精度 VRAM 需求高，列為 **RTX 3090 24GB 擴充後重點解鎖項**（現階段以 Blender 局部裁切＋HoloPart 補全先行）。  
  4. **一鍵環境變體（Variant Forge）**：在 Blender 無頭腳本對任一已發佈 `.glb` 一鍵生成 4 種遊戲常用變體（原版、積雪版、青苔遺跡版、焦黑戰損版）。

## **模組 F：3D 資產多模態 RAG 語意檢索庫（Retrieve-Before-Generate）**

* **架構設計**：直接復用主專案 Hub 的嵌入式 **LanceDB（`rag-mcp`）**，建立專屬 `assets_3d` 資料表：  
  * **三軌索引**：每件發佈至 `published/`（及 6TB 歸檔）的資產自動寫入 (1) **OpenShape** 3D 點雲語意向量、(2) 6 視角縮圖之視覺向量、(3) `asset_manifest.json` 結構化欄位（類別、三角面數、尺寸公尺、是否有綁骨／動畫／ARKit、授權模式、QC 分數）。  
* **核心工作流變革**：無論是遊戲開發 Agent、Discord Bot 或未來 Spoke F RPG 引擎，需要資產時先呼叫 `search_3d_assets(query="wooden crate", max_tris=5000, min_height=0.5)`——**命中現有高品質資產（相似度 ≥ 0.82）即 0 秒復用**，找不到或風格不符才自動排程 RTX 5080 生成新資產並自動入庫，讓 3D 工廠越用越快、越積越強。

## **模組 G：跨引擎風格化著色（NPR）、遠景優化與實體 3D 列印**

* **雙風格材質契約**：在既有 PBR Realistic 之外，新增 `style_profile="anime_npr"` 分支，自動產出邊緣線（Inverted Hull / Freestyle）與色階陰影設定，對齊 Godot Toon、Unity URP Toon（LilToon/MToon）與 Three.js `MeshToonMaterial`。  
* **大場景效能優化**：Blender 無頭自動產出單檔 `LOD0 / LOD1 / LOD2` 群組，並對遠景樹林與建築烘焙 **Octahedral Impostor（八面體公告板貼圖）**，確保數百個物件同屏仍穩定 60fps。  
* **實體 3D 列印直出（`--export-3dprint`）**：直接沿用 Tier-1 G1 水密流形檢核，補上自動公制毫米縮放（如公仔高 120mm）、底部切平加底座與薄壁厚度檢查，一鍵匯出可直接進切片軟體（OrcaSlicer / PrusaSlicer）的 `.stl` / `.3mf`。

## **模組 H：階段式批次工廠與全自動主題包產線（Kit Generator）**

* **批次主題包指令**：在 Web App、Discord Bot（`/gen_kit`）與 MCP 新增「主題資產包模式」——例如輸入 `"中世紀地牢主題包：1 隻骷髏戰士（帶 idle/walk/attack 動作）、3 種石牆與拱門、4 種寶箱/火把/木桶道具"`：  
  1. R9700 LLM 先展開成標準化 `kit_manifest.json`（含統一風格詞、統一 Texel Density 與公制尺度基準）。  
  2. `dag_orchestrator.py` 採 **Stage-wise Batching（階段式批次調度）**：`Batch 2D 概念圖 → Batch 3D 生成 → Batch CPU 重拓撲與 UV → Batch OptiX 烘焙 → Batch 綁骨與動作 → Batch Tier-1/2 QC`，每個神經網路只載入 VRAM 一次即處理完整包資產，大幅降低冷啟動耗時，並嚴守 64GB DDR5 RAM `MAX_CONCURRENT_HEAVY_STAGES <= 2`。

# **三、分階段演進路線圖（銜接 P2-6 結案後展開）**

本藍圖不打斷目前 Spoke B v1.0（P2-5G → P2-6A → P2-6B）收尾，也不干擾緊接啟動的 M18（Local Agent 與桌面自主實戰調校）；於 Spoke B v1.0 結案後，可依實際創作需求以模組化方式隨選啟動（v2.1 ～ v2.4）：

* **v2.1｜視覺語意檢索與批次產線（最高投資報酬率，全在 RTX 5080 現在可做）**  
  * 落地 **M-F（LanceDB 3D 資產 RAG：Retrieve-Before-Generate）** 與 **M-H（Stage-wise Batching 主題資產包 `/gen_kit`）**。  
* **v2.2｜角色表演完全體（直接反哺 Spoke A 動畫與 Spoke C Elio 虛擬夥伴）**  
  * 落地 **M-A（ARKit 52 表情自動綁定 ＋ VRM 1.0 三渲二直出）** 與 **M-B（GVHMR 影片反推 3D 動捕與運鏡）**。  
* **v2.3｜互動世界、生物與局部編輯（擴展遊戲深度）**  
  * 落地 **M-C（非人形生物綁骨、可動關節機關與 Cell Fracture 可破壞道具）**、**M-E（MaterialAnything 換材質、Socket 換裝與環境變體工廠）** 與 **M-G（NPR 著色、LOD/Impostor、3D 列印 `.stl`/`.3mf`）**。  
* **v2.4｜大世界生成與 RTX 3090 24GB 滿血解鎖**  
  * 落地 **M-D（Infinigen 程序化大世界 ＋ HunyuanWorld-1.0 360° 全景世界）**，並隨第三張卡 **RTX 3090 24GB** 到位，解鎖 **VoxHammer 原生 3D 局部遮罩編輯**、高精 1024 BF16 3D 生成、全 GPU 動作合成與重型物理布料。

