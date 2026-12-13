# ADR-001：本地 Agent 實戰診斷與開發策略調整

- **狀態**：已拍板生效（Accepted）  
- **決議日期**：2026-12-13  
- **適用範圍**：Spoke B（`3d-factory`）及後續所有日常軟體／3D 遊戲工程開發工作流

---

## 一、背景與決議

在 Spoke B **P2-1** 實戰驗證過程中，本地 Coding Agent（`pi-local` / `llm-local/iq3s`）共消耗約 **101 輪** 才收斂完成任務，暴露出數項與模型推論設定、工具層介面及 Sidecar 防護相關之系統性瓶頸。

**正式決議（2026-12-13）**：

> 在 Spoke B（`3d-factory`）與後續獨立開立之「**本地 Coding Agent／本地模型／Hermes／OpenClaw／Discord Bot 實戰調校與極大化**」專項子專案結案之前，**全面暫停「優先交由本地 Coding Agent 執行日常開發」之原則**；期間日常主力實作一律改由 **Antigravity ／ Claude Code** 擔任。

---

## 二、P2-1 實戰 101 輪四大病灶歸檔（未來專項調校靶心）

1. **影像輸入能力宣告缺失（約浪費 25 輪）**  
   - `~/.pi/agent/models.json` 漏宣告 `input: ["text", "image"]`，導致 VLM 無法讀取截圖／Contact Sheet，只能進行盲眼除錯與反覆猜測。  
2. **單輪 `write` 輸出撞破 `maxTokens` 上限截斷（Turn 23）**  
   - 大檔寫入未拆段或 `maxTokens` 預算不足，造成檔案寫到一半截斷，引發後續重複修復成本。  
3. **推理預算耗盡導致 `content` 空白**  
   - 推理模型將輸出 token 全部耗盡在 `reasoning_content`，導致最終 `content` 為空字串；需將自動偵測、重試與退路防護下沉至 `:8082` Sidecar 層統一攔截。  
4. **單輪思考過度膨脹與收尾重複測試拖尾**  
   - 單輪 `reasoning_content` 膨脹高達 **25K chars**，且於驗證通過後仍反覆重跑相同測試指令，拉長整體牆上時間並稀釋上下文品質。

---

## 三、影響與未來專項子專案驗收原則

- **短期開發影響**：  
  - Spoke B 核心資產產線、空間求解器、跨引擎 Bridge 與 MCP 模組統一由 Antigravity／Claude Code 加速交付。  
  - 本地模型端點（`:8082` `llm-local/iq3s`）保留用於結構化離線任務（如 Tier-2 VLM 合取式審查）及未來專項壓測基準，不再阻礙主線開發進度。  
- **未來專項子專案驗收原則**：  
  - 以 Spoke B **真實 3D 資產管線與跨引擎遊戲開發任務**作為實戰壓測基準（衡量成功率、總輪數、截斷次數、零盲眼 VLM 讀圖與牆上時間）。  
  - 調校範圍除本地 Coding Agent（`pi-local` / `opencode` / `:8082` Sidecar）外，並同步涵蓋 **Hermes／OpenClaw／Discord Bot** 之功能擴展與穩定性驗收。