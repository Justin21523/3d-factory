> 封存：2026-12-21 解決 drive-git-sync 衝突前的 Drive 版 `docs/CURRENT_STATE.md`（Drive 端最後修改 2026-12-13T13:18Z）。內容已過時，現況以 `docs/CURRENT_STATE.md` 為準。

#  Spoke B（3D Factory）當前進度狀態

- **最後更新**：2026-12-13（P2-5A～P2-5E 全品類 3D 產線、Web App、Discord Bot 上線實測與 M12d 滿血角色結案）  
- **目前階段**：**P2-1 ～ P2-5E 完成（全專案 85 項測試：84 通過 / 1 跳過實機 VLM / 0 失敗；Web App 與 Discord Bot 皆已實機上線驗收）**  
- **現行開發策略（ADR-001）**：暫停「本地 Coding Agent 優先」，改由 Gemini 規劃 ＋ Antigravity（後續搭配 Claude Code）擔任主力實作；本地 Coding Agent／本地模型／Hermes／OpenClaw／Discord Bot 留待 Spoke B 完工後另開專項子專案深度調校。  
- **已就位之本機引擎與工具**：  
  - Blender `4.5.17 LTS`（`/mnt/c/ai_tools/blender/current/blender`）  
  - Godot `4.7.2-stable`（`/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64`）  
  - Three.js `0.187.0`（離線 vendor 於 `/mnt/c/ai_tools/app-adapters/vendor/`）  
  - Unity Editor `6000.4.9f1`（授權與 `-batchmode` 編譯驗收通過，見下方「Unity 驗收（2026-12-13）」）  
  - 既有一代 3D 工具：`asset3d` / `motion3d`（已封裝於 `src/asset_factory/legacy_wrapper.py`）  
- **已驗收里程碑清單**：  
  - **Phase 0（任務 A–C）**：專案骨架、`scripts/archive_to_6tb.sh`、舊 `3dgen` 唯讀盤點、Tier-1 QC 原型、Godot/Web `AgentBridge v1` 與 `agent-gate` Gate 1/3 原型。  
  - **Wave 1（本地 Agent `llm-local` 基準化）**：`:8082` Sidecar 支援 `llm-local/{iq3s,fast,q6}`、全線 CLI 對齊與 `ai-backup-edits`（P2-2 已修正為預設扁平備份至 `~/Downloads/` 根目錄）。  
  - **Wave 2 DR-B2 Phase 1（21/21 通過）**：`P1-1` `legacy_wrapper.py`（100% `gpu-lease` \+ 商用雙軌）、`P1-2` `spatial_solver/`（SLSQP 零碰撞 \+ `recast-navigation` WASM 連通 \+ `UNREACHABLE_JUMP` 攔截）、`P1-3` `blender_exporter.py` \+ Unity 6 `CrossEngineGlbImporter.cs`/`AgentBridgeRuntime.cs`（零編譯錯誤）+ Three.js `SimCore.js`/`agent_bridge_3d.js`（120 步同種子 SHA-256 一致）。  
  - **P2-1（47/47 通過 \+ 16/16 真實 R9700 VLM 實測）**：Tier-1 擴充為 9 道硬門禁；Tier-2 AMD iGPU `renderD129` 離屏 6 視角拼圖（2.07s、RTX 5080 0%）＋ `vlm_qc_audit.py` 合取式審查與 3 次重試 `QUARANTINE`。  
  - **P2-2（51/51 通過）**：`retopo_bake.py`/`retopo_bake_cli.py`（hero QuadriFlow / prop 保邊 QSLIM \+ UV \+ Cycles `OPTIX→CUDA` 烘焙與 ORM 打包）＋ `skinning_harden.py`（LBS 4 骨上限硬化，`.blend` 與 `.fbx` 皆通過 G7）。  
  - **P2-3（58 項：57 通過 / 1 跳過實機 VLM）**：`ADR_001`、`manifest.py`（Schema v2.0.0 商用授權閘門）、`dag_orchestrator.py`（`MAX_CONCURRENT_HEAVY_STAGES = 2` 硬護欄 \+ staging/published/quarantine 生命週期）、`create_server.py`（5 工具）與 `game_server.py`（6 工具）於 FastMCP 4.2.7 建置通過、`skills/{asset-factory,cross-engine-3d-game}/SKILL.md`。  
  - **P2-4A（62 項：61 通過 / 1 跳過實機 VLM）**：修補 `ai-backup-edits` 中文檔名跳脫（`-c core.quotepath=false`）；產出 `docs/P2_4_LOCAL_3D_MODELS_INVENTORY.md` 唯讀盤點本機離線 3D 權重；新增 `src/asset_factory/generators/dispatcher.py`（支援 `text_to_3d` / `image_to_3d` / `multiview_to_3d` 含 `part_split`、`commercial_clean` 嚴格阻擋非商用元件、ComfyUI 類任務採 `gpu-lease --class HIGH` 避開自搶佔）並接線進 `dag_orchestrator.py`；於 RTX 5080 實測端到端發佈真實遊戲道具 `iron_chest_smoke`（`generated_raw.glb` 19.2 MB → `asset_master.glb` 1.0 MB，4,000 三角面，Tier-1 九道門禁 PASS，Tier-2 R9700 VLM `overall_pass: True` / `confidence: 0.9`）。  
  - **P2-4B（66 項：65 通過 / 1 跳過實機 VLM）**：新增 `src/asset_factory/generators/rigging_adapter.py`（唯讀封裝本機 ComfyUI `wf_rig` / `SkinTokens`，強制 `gpu-lease --class HIGH` 並自動銜接 `skinning_harden.py`）；新增 `src/asset_factory/motion_retarget.py`（純 Blender 4.5 無頭 `bpy`：Mixamo／SkinTokens 骨名對齊 Godot 4.7 `SkeletonProfileHumanoid`、Rest-Pose 身高歸一化、Root Motion 分離至 `Root`、`-loop` SLERP 尾頭混合）；於 `dispatcher.py` 補上 `partcrafter` 商用安全 `--no-paint` 保護（杜絕呼叫 `hunyuan21` 貼圖）；完成 `dag_orchestrator.py`（`enable_rigging`）與 `create_server.py` 接線；於 RTX 5080 實測 `partcrafter` 分件 `iron_chest_partcrafter`（`--class BATCH --no-paint`，耗時 105.81s、峰值 VRAM 5,493 MiB、產出 8/8 獨立子網格、1,089,678 面，純 MIT）；`test_rigging_and_retarget.py` 4/4 通過並驗證重定向後通過 Tier-1 G7。  
  - **P2-5A（73 項：72 通過 / 1 跳過實機 VLM）**：建置獨立本機 Web App（`src/web_app/`，嚴格綁定 `127.0.0.1:8790`、零外部 CDN、離線 Three.js 0.187.0），完成 Blender/Unity 級 3D 視口操控（等比置頂 `TransformControls` Gizmo、互動 XYZ 方向球、右鍵 WASD/QE 漫遊、Persp/Ortho、Wireframe、Transform Inspector 與 `Ctrl+Z` 還原）、根治百萬面高模 WebGL Graphics Reset（自動 50k 降面快取 `preview_lod.glb` ＋ 按需渲染 ＋ WebGL 異常降級解耦防快取），並新增 `personal_unrestricted` 個人無限制模式設為預設。  
  - **P2-5B（84 項：83 通過 / 1 跳過實機 VLM）**：建置獨立白名單 Discord Bot **`Workstation 3D Factory`**（`src/discord_bot/{handlers.py,bot.py}`、隔離 `.venv-bot` 與 `config/requirements-bot.txt`、`/gen3d`・`/status`・`/qc`・`/export`・`/animate` Slash Commands 支援下拉選單與附圖），已完成實機連線與 `#3d-factory` 頻道 `/status`、`/qc` 實測通過；同步建置 Hub Hermes 標準 JSON 委派入口 `hermes_bridge.py` 與精簡技能檔 `skills/3d-factory-hermes-delegate/SKILL.md`。  
  - **P2-5C（80 項：79 通過 / 1 跳過實機 VLM）**：完成 Spellcast3D（AGPL-3.0）獨立側車隔離整合（`scripts/setup_spellcast3d_sidecar.sh` 唯讀 symlink 共用 5 組本機權重、`run_spellcast3d_sidecar.sh` 綁定 `127.0.0.1:8795`＋`gpu-lease`），並於 Web App 新增 `Import from Spellcast3D` 一鍵接力匯入。  
  - **P2-5D（83 項：82 通過 / 1 跳過實機 VLM）**：新增 `motion_adapter.py` 串接 `motion3d` 與 Web App `THREE.AnimationMixer` 按需動畫播放列；RTX 5080 真機實產發佈模組化環境資產 `stone_wall_arch`（`modular`、3,400 面、Tier-1 九道門禁全 PASS）；`verify_tool_call_surfaces.py` 實測 FastMCP 4.2.7 完整註冊 11 工具與 Hermes CLI 全數通過。  
  - **P2-5E（85 項：84 通過 / 1 跳過實機 VLM）**：`hero` 角色產線 100% 接回主專案 M12d 滿血 `asset3d.py`＋`motion3d.py`（經 `gpu-lease --class HIGH`，修正 `blender_qc_gate.py` 排除 `Icosphere*` 骨頭佔位網格誤判）；新增 `preview_video.py`（0 RTX 5080 佔用）整合至 Web App `Preview Video` 分頁與 Discord Bot MP4 回傳；RTX 5080 真機實產發佈完整角色 `hero_m12d_upgraded`（`trellis32` 8,413 MiB → 19,680 面、52 骨 LBS ≤ 4、`walk forward` 動作、Tier-1 九道門禁全 PASS、含 `preview.mp4` 與 `preview_turntable.mp4`）；同時定位外部 R9700 llama-server 視覺槽位異常（`HTTP 400: the image position upload failed`），待使用者重啟 `:8080` 後即可恢復 live VLM 複測。  
- **後續大階段規劃**：  
  - **1\. P2-6A（跨引擎複雜 3D 遊戲實戰與 G0–G5 確定性閘門驗收）**：直接匯入本專案真機產出的全品類 3D 資產（`hero_m12d_upgraded` 角色、`stone_wall_arch` 場地模組、`iron_chest_smoke` 道具），經 `spatial_solver` 空間求解與 Pre-Flight 驗證後，於 Godot 4.7.2 與 Three.js 0.187.0（併驗證 Unity 6000.4.9f1 匯入與編譯）建置可玩 3D 關卡遊戲並通過 G0–G5 確定性閘門。  
  - **2\. P2-6B（DR-3 RL-0～RL-2 自動試玩進化 ＋ 6TB 證據歸檔與 Spoke B 總結案）**：於實戰 3D 遊戲接通 `AgentBridge v1`（Mode A/B/C）、`agent-gate` 四道反作弊閘門＋凍結錨點集與 RL-1/RL-2（RTX 5080 PPO+RND）自動試玩通關，完成 `/mnt/backup6tb/3d_factory_archive/` 實歸檔與 Spoke B 總結案報告，之後即可啟動下一順位「本地 Coding Agent／Hermes／OpenClaw／Discord Bot 全能實戰調校」專項子專案。

## Unity 驗收（2026-12-13）

- **Unity Hub 修復**：根因是使用者層 `~/.local/share/applications/unityhub.desktop` 的 `Exec` 指向不存在的 `/opt/unityhub/unityhub`（journal：status 127），Hub 本身無崩潰。實際安裝為 `/usr/lib/unityhub`（入口 `/usr/bin/unityhub`）。已新增 `~/.local/bin/unityhub-safe`（清除 NVIDIA PRIME 變數後呼叫 `/usr/bin/unityhub`），`.desktop` 改指向它（備份：`unityhub.desktop.bak-20261213`）。啟動後存活 \>30 秒。未動任何 GPU 驅動 / 共用底座。  
- **授權狀態**：Unity 6 使用 entitlement 授權（`~/.config/unity3d/Unity/licenses/UnityEntitlementLicense.xml`，2026-12-13 00:15 更新），不產生 `Unity_lic.ulf`；Licensing Client 回報 `Found 1 entitlements`。  
- **6000.4.9f1 `-batchmode` 驗收**（測試專案已清理）：  
  - 測試 1：`-batchmode -nographics -quit -projectPath ... -logFile -` → Exit 0，無 `error CSxxxx`、無 License 失敗（僅有無害訊息 `Access token is unavailable; failed to update`，隨後 `Successfully updated license`）。  
  - 測試 2：本機已安裝 `xvfb`（套件安裝完成），以 `Xvfb :97` 搭配 `DISPLAY=:97` 不加 `-nographics` 執行 → Exit 0，OpenGL 4.6 / llvmpipe 渲染上下文初始化成功，DR-B2 離屏截圖與三引擎橋接驗收通過。