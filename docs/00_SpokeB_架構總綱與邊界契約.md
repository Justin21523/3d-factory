# Spoke B｜3D Factory：全棧跨引擎 3D 資產與 AI 遊戲系統總綱

## 一、專案定位與四大核心支柱

1. **3D 資產自動化產線（Asset Factory）**：承接主專案 M11–M12d（`asset3d` / `motion3d`），升級為涵蓋角色、模組化場景、硬表面道具、自動重拓樸、UV/PBR 貼圖、自動綁骨與動作重定向的標準化資產工廠（RTX 5080 16GB 為主力，預留未來 RTX 3090 24GB 擴充）。  
2. **跨引擎整合與空間幾何管線（Cross-Engine & Spatial）**：統一對接 **Blender 4.5.17 LTS**、**Godot 4.7.2**、**Unity 6000.4.9f1** 與 **Three.js 0.187.0**，解決本地 LLM 在 3D 空間佈局、碰撞淨空、材質與物理數學的短板，建立零模型成本的確定性檢核（`bmesh`、`.uid`/GdUnit4、Unity batchmode、Playwright WebGL）。  
3. **複雜 3D 遊戲實戰（承接 M17 P2-4）**：將真實 3D 資產匯入引擎，由本地 Coding Agent 開發具完整關卡、物理與互動機制的 3D 遊戲並通過自動化驗收。  
4. **RL-0～RL-2 遊戲自動試玩與自我進化（直接承接 Hub DR-3）**：落地 `AgentBridge v1`（Mode A/B/C）、`agent-gate` 四道上架閘門與凍結錨點集、RL-1 整批蒸餾技能庫（LanceDB \+ `agentskills.io`）與 RL-2（RTX 5080 PPO+RND / JoyTwin 雙速控制）。

## 二、與主專案（Hub）之介面契約

- **只呼叫、不破壞**：所有 RTX 5080 算力走 `gpu-lease`；LLM 走 `127.0.0.1:8080` / `:8082`；MCP 走 `:8770`；共用 M17 底座 `/mnt/c/ai_tools/{app-adapters,long-task,security-layers,remote-agent,gui-grounder}`。  
- **資產與證據儲存**：原始碼與文件存本 Repo（自動同步 GitHub 與 Google Drive `3d-factory`）；大型 3D 資產與見證影片存本機並鏡像至 `/mnt/backup6tb/3d_factory_archive/`。