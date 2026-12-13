# Spoke B（`3d-factory`）v1.0 總結案報告

- **結案日期**：2026-12-13  
- **涵蓋階段**：Phase 0（任務 A–C）→ Wave 1/2（P1-1 ～ P1-3）→ P2-1 ～ P2-6B  
- **總測試結果**：**97 項單元／整合測試（96 ok / 1 skipped `VLM_QC_LIVE=1` / 0 failures）**  
- **策略依據**：ADR-001（暫停本地 Coding Agent 優先，由 Antigravity／Claude Code 擔任主力，待 `M18｜agent-autonomy-lab` 結案後重評）

---

## 一、核心交付與架構總覽

1. **自動化 3D 資產工廠（`src/asset_factory/`）**  
     
   - `generators/dispatcher.py`：`text_to_3d` / `image_to_3d` / `multiview_to_3d` 統一調度、`personal_unrestricted` / `commercial_clean` 雙軌授權攔截、`hero` 完整繼承 M12d `asset3d.py`。  
   - `generators/motion_adapter.py` \+ `motion_retarget.py`：`motion3d` 動作接線、多動作 **NLA Tracks 合併打包**、Godot 4.7 `SkeletonProfileHumanoid` 骨名對齊、Root Motion 分離、`-loop` SLERP 混合、**2-Bone IK 除滑步與防穿地清理**、glTF 微縫焊接。  
   - `retopo_bake.py` / `skinning_harden.py` / `blender_exporter.py` / `preview_video.py`：無頭重拓撲烘焙、LBS 4 骨硬化、雙軌 `.glb` 匯出、AMD iGPU `preview.mp4` 錄影（0 RTX 5080 佔用）。  
   - **雙層品管閘門**：Tier-1 **9 道硬門禁**（含 Khronos validator 與 `G7` 權重檢查）＋ Tier-2 **AMD iGPU 6 視角拼圖＋R9700 VLM 合取式審查**。  
   - `dag_orchestrator.py` \+ `manifest.py`：`QUEUED → RUNNING → PUBLISHED / QUARANTINE / FAILED` 狀態機、`MAX_CONCURRENT_HEAVY_STAGES = 2` 記憶體硬護欄、Schema v2.0.0。

   

2. **確定性空間求解器（`src/spatial_solver/`）**  
     
   - `schema.py` / `solver.py` / `preflight.py` \+ `navmesh_worker/`：宣告式 DSL（強制 `yaw_only`）、SLSQP 零碰撞求解、跳躍拋物線／門廊淨空／相機遮擋檢查與 **`recast-navigation` WASM NavMesh 連通性**。

   

3. **多入口與外部協作層**  
     
   - **Web App（`127.0.0.1:8790`）**：離線 Three.js `0.187.0` 視口（置頂 `TransformControls`、XYZ 方向球、Fly Mode、按需渲染、`AnimationMixer` 速度／Loop／`Add Motion`）、全參數手動控制、`Spellcast3D` 一鍵匯入。  
   - **Discord Bot（`src/discord_bot/`）**：嚴格 User ID 白名單、`/gen3d`（含 `mesh_engine`/`target_tris`/`tex_size`/`seed`）、`/status`、`/qc`、`/export`、`/animate`、`/spellcast`；`.venv-bot` `BOT_BUILD_OK Client`。  
   - **FastMCP & Hermes**：`src/mcp_servers/{create,game}_server.py`（11 工具實通 `all_ok: true`）；`hermes_bridge.py` \+ 受信任技能 symlink `/mnt/c/ai_projects/agent_skills/trusted/3d-factory-hermes-delegate`。  
   - **Spellcast3D 隔離側車（`127.0.0.1:8795`）**：AGPL-3.0 獨立於 `/mnt/c/ai_tools/spellcast3d/`，5 組 `/mnt/c/ai_models/` 唯讀 symlink 共模，實測 `HTTP 200` 與 `POST /api/spellcast/import` 接力發佈。

---

## 二、真機實產 3D 資產清單（已歸檔 `/mnt/backup6tb/3d_factory_archive/`）

| 資產 ID | 品類 | 規格／實測結果 |
| :---- | :---- | :---- |
| `iron_chest_smoke` | `prop` | 4,000 面、Tier-1 PASS、Tier-2 Live VLM PASS（`confidence: 0.9`）、`preview.mp4` |
| `iron_chest_partcrafter` | `prop` | PartCrafter 8/8 獨立子網格、1,089,678 面（純 MIT `--no-paint`、`preview_lod.glb` 保護） |
| `stone_wall_arch` | `modular` | 3,400 面、Tier-1 九道全 PASS；Live VLM 誠實退件（`0.78`, `REGENERATE_3D`） |
| `knight_npc_smoke` | `hero` | 9,460 面、`G7: PASS`、`IdleBreathing-loop` |
| `hero_m12d_upgraded` | `hero` | M12d 滿血產線＋52 骨 LBS ≤ 4＋**5 軌 NLA 動畫**＋微縫修復 → **Tier-1 九道全 PASS**＋`preview.mp4` |
| `spellcast_relay_smoke` | `prop` | Spellcast3D `exports/` → `POST /api/spellcast/import` 接力發佈實證 |

---

## 三、P2-6A 跨引擎 3D 遊戲實戰（`games/treasure_ruins_3d/`）

- **關卡藍圖（`level_builder.py`）**：`solver_final_loss = 1.69e-11`、`grounding_min_y = 0.0`、`corridor_min_width_m = 3.78m`、`recast_navigation_wasm` 全連通。  
- **Godot `4.7.2`**：動態載入 4 座真實拱門、3 個寶箱與 5 軌動畫角色，無頭 **81 chunk steps 完整通關**（`won: True`, `errors: 0`, `warnings: []`）。  
- **Three.js `0.187.0` 離線版**：Node.js 120 步同種子 SHA-256 雜湊 100% 一致；Playwright 零外部請求／零錯誤／零 `webglcontextlost`、截圖像素變異數 \> 1.0 且位移驗證通過。  
- **Unity `6000.4.9f1`**：無頭匯入 3 份真實 `.glb`＋`level_layout.json`＋雙橋接腳本，`ok: true`, `cs_errors: []`, `meta_missing: []`, `guid_count: 6`, `unique_guids: true`。

---

## 四、P2-6B 反作弊閘門與 RL-2 自動試玩進化

- **四道確定性反作弊閘門**（憑證：`artifacts/reports/p26b_gate_certificate.json`，SHA-256：`c89f4b0399dc2ec1752134c6d28bf5f7d970e434287a25ddb5db160f17b3378d`）：  
  - **Gate 1（NOOP / Random 上限）**：PASS（10 NOOP \+ 10 Random）  
  - **Gate 2（Oracle 參考路徑下限）**：PASS（Godot 4.7.2 \+ Three.js `TreasureSim` 雙端 100% 通關）  
  - **Gate 3（AST 難度常數契約 Diff）**：PASS（10 項常數三端一致，負向偷降難度攔截實測通過）  
  - **Gate 4（5 組同構擾動 ±0.4m）**：PASS（5/5 全通關）  
- **RL-2（RTX 5080 PyTorch PPO，`gpu-lease` lease `#20` `BATCH`）**：  
  - 4,480 env steps、耗時 **`3.02 s`**、峰值 VRAM **`17.75 MiB`**。  
  - **Random 基線（10 局）**：`mean_return = 0.6223`、`mean_chests_collected = 0.1`  
  - **PPO 訓練後（10 局）**：`mean_return = 1.6559`（**\+166%**）、`mean_chests_collected = 1.0`（**10× 提升**）、`improved_return: true`  
- **RL-1 技能蒸餾**：[skills/treasure-ruins-playtest/SKILL.md](file:///mnt/c/ai_projects/3d-factory/skills/treasure-ruins-playtest/SKILL.md)

---

## 五、6TB 歸檔與 v2.0 銜接入口

- **歸檔位置**：`/mnt/backup6tb/3d_factory_archive/{published,reports}/`（含 `SHA256SUMS.txt` 全數校驗通過）。  
- **v2.0 後續方向**：  
  1. 啟動 **`M18｜agent-autonomy-lab`**（依 ADR-001 調校本地 Coding Agent／Sidecar／Hermes／OpenClaw／Discord Bot）。  
  2. RL-2 課程式多階段目標切換（自動完成 3/3 寶箱＋傳送門通關）。  
  3. 視需要執行 Spellcast3D 首次背景重型子工具安裝，並手動重載 Hub `:8770` `mcp-gateway`。