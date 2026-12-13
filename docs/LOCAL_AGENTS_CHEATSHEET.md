# 本地 Coding Agent 2 分鐘速查手冊（`llm-local` 基準）

- **更新日期**：2026-12-13  
- **統一模型識別**：`llm-local`（預設 **`llm-local/iq3s`**，262K 長上下文），向下相容別名 `qwen-local`  
- **統一接入端點**：`http://127.0.0.1:8082/v1`（Sidecar 正規化代理 → `:8080` 本機 LLM 引擎）  
- **即時追蹤／紅綠 Diff 面板**：瀏覽器開啟 `http://127.0.0.1:8083`（或在 `ai` 啟動時右側 `ai-trace-pane` 即時觀看）

---

## 一、三個 Profile 即時切換對照

| Profile ID | 用途定位 | 預設思考強度 (`reasoning_effort`) | Context 上限 | 何時選用 |
| :---- | :---- | :---- | :---- | :---- |
| **`llm-local/iq3s`** *(全域預設)* | 長上下文主力 | `medium` | `262,144` | 跨多檔大型專案、全倉盤點與預設日常開發 |
| **`llm-local/fast`** | 高速回應模式 | `low` | `200,000` | 快速修補、簡單腳本、低延遲互動問答 |
| **`llm-local/q6`** | 高精度模式 | `xhigh`（`temp=0.2`） | `131,072` | 複雜除錯、3D 空間數學與嚴謹架構審查 |

> **註**：`:8082` Sidecar 會即時將三個 Profile 路由至 `:8080` 並保留 Profile 標籤於 `:8083` 追蹤面板；若需連帶切換底層 R9700 權重引擎，請使用 `ai --engine <iq3s|fast|q6>` 或 `/engine <iq3s|fast|q6>`（由 `engine-switch` 自動檢查 `H3` 與 `gpu-lease` 安全鎖）。

---

## 二、Konsole 啟動關鍵詞與操作對照表

| Konsole 關鍵詞 | 實際啟動程式 | 預設模型 / 設定檔 | 介面內切換 Profile | Plan / Sub-agent / MCP / Diff 操作 |
| :---- | :---- | :---- | :---- | :---- |
| **`ai`** / `ai pi` / `ai opencode` | `/mnt/c/ai_tools/ai-launcher/ai`（tmux \+ 右側 `:8083` Trace \+ asciinema 錄影） | 依 `ranking.json` 首選 `pi-local`（`llm-local/iq3s`） | 啟動前加 `--engine iq3s|fast|q6`；進入後依內層 CLI 切換 | 右側即為 `ai-trace-pane`（思考過程、工具呼叫、Sub-agent 標籤）；上方/右下狀態列顯示 `llm-local [iq3s]` |
| **`pi-local`** *(主力)* | `/mnt/c/ai_tools/ai-llm/pi-local`（Pi 1.5.2） | `llm-local/iq3s`（`~/.pi/agent/models.json` \+ `settings.json`） | TUI 內輸入 **`/model`** 選 `llm-local/fast` / `q6` / `iq3s`；或 CLI 加 `--model llm-local/fast` | 思考切換：`--thinking low|medium|high` 或 `/thinking`；斜線指令 `/plan`、`/test`、`/witness`、`/backup-edits`；MCP Profile：`MCP_PROFILE=game pi-local` |
| **`pi`** | `~/.local/bin/pi`（已修復 Node v24 路徑） | `llm-local/iq3s`（`~/.pi/agent/`） | TUI 內 **`/model`** 或 `--model` | 同 `pi-local`，預設載入 `~/.pi/agent/AGENTS.md` |
| **`pi-next`** | `/mnt/c/ai_tools/pi-next/pi-next` | `llm-local/iq3s` | TUI 內 **`/model`** | 隔離狀態於 `/mnt/c/ai_tools/agent-state/pi-next/` |
| **`opencode`** *(主力)* | `~/.local/bin/opencode`（`~/.bashrc` alias 已修正為走 wrapper） | `llm-local/iq3s`（`~/.config/opencode/opencode.json`） | TUI 內 **`Ctrl+X M`**（或 `/models`）切換 `llm-local/iq3s`、`fast`、`q6`；CLI 加 `-m llm-local/fast` | 切換 Agent / Plan：`Tab` 或 `--agent <coding|interactive|create|game|desktop|real|full>`；內建逐行紅綠 Git Diff 檢視 |
| **`opencode2`** | `/mnt/c/ai_tools/opencode2/opencode2` | `llm-local/iq3s`（`opencode2/config/opencode.json`） | 同 `opencode` | 獨立 2.x 隔離設定，與 `~/.config/opencode` 互不干擾 |
| **`omp-local`** | `/mnt/c/ai_tools/ai-llm/omp-local` | `llm-local/llm-local/iq3s`（`omp/agent/models.yml`） | `--model llm-local/llm-local/fast` | 依 `MCP_PROFILE` 自動對應 `--only-mcp` |
| **`claude-local`** | `/mnt/c/ai_tools/ai-llm/claude-local` | `ANTHROPIC_MODEL=llm-local/iq3s`（`:8082/v1/messages`） | `/model` 或 `LLM_LOCAL_MODEL=llm-local/fast claude-local` | 隔離設定於 `agent-state/claude-local/`；`Shift+Tab` 進 Plan Mode |
| **`hermes-local`** | `/mnt/c/ai_tools/ai-llm/hermes-local` | `llm-local/iq3s`（`~/.hermes/profiles/ailocal/config.yaml`） | `-m llm-local/fast` / `q6` | `MCP_PROFILE=game hermes-local` |
| **`ai-orchestrate`** | `~/.local/bin/ai-orchestrate`（已補齊 symlink） | `llm-local/iq3s`（雙路鎖併發 `<=2`） | `--escalate-q6`（失敗自動升級 `q6`） | 多 Agent 派發編排，搭配 `:8083` Lanes 視圖檢視父子任務 |
| **`ai-backup-edits`** | `~/.local/bin/ai-backup-edits`（`ai-launcher/ai-backup-edits`） | — | — | 一鍵將當次 Git 異動備份至 `~/Downloads/agent_edits/<ts>/`（排除 \>20MB 與密鑰） |

---

## 三、2 分鐘回來實測清單（照著貼上即可）

1. **檢查模型列表與健康度**：

```sh
curl -s http://127.0.0.1:8082/v1/models | grep -E '"id"|"default"'
```

2. **啟動主力互動 Agent（任選一個）**：

```sh
pi-local              # 進入 TUI 後應顯示 llm-local/iq3s；輸入 /model 可切換 fast/q6
opencode              # 進入 TUI 後按 Ctrl+X M 切換模型；Tab 切換 Agent/Plan
ai pi-local           # 啟動 tmux + 右側即時思考/工具/Diff 監控窗
```

3. **驗證 MCP（`:8770`）與 Diff 視覺化**：  
   - 在專案目錄執行 `MCP_PROFILE=game pi-local` 或 `opencode --agent game`，要求它查詢可用工具並修改一個小檔案。  
   - 瀏覽器開啟 `http://127.0.0.1:8083` 可即時展開 **Thinking 區塊**、**Tool Call** 與 **紅綠逐行 Git Diff（`.diff-box`）**。  
4. **收尾自動備份異動至 `~/Downloads/`**：  
   - 在對話內輸入 `/backup-edits`，或在 Konsole 執行：

```sh
ai-backup-edits --repo /mnt/c/ai_projects/3d-factory
```

---

## 四、Wave 1 本次真實 Konsole / PTY 實測證據摘錄

- **啟動關鍵詞實測（10/10 PASS）**：`opencode (1.18.34)`、`opencode2`、`pi (1.5.2)`、`pi-local`、`pi-next`、`omp-local`、`claude-local (2.1.346)`、`ai`、`ai-orchestrate`、`ai-backup-edits` 全數 Exit 0。  
- **PTY TUI 實測（`TERM=xterm-256color`, `COLORTERM=truecolor`）**：`pi-local` 與 `opencode` 均乾淨進入 TUI 且無亂碼，畫面正確顯示 `llm-local` / `iq3s`。  
- **Profile 即時切換實推論（4/4 PASS）**：  
  - `llm-local/iq3s` → `OK_0`（`9.39s`）  
  - `llm-local/fast` → `OK_1`（`9.06s`）  
  - `llm-local/q6` → `OK_2`（`9.06s`）  
  - `llm-local/iq3s` → `OK_3`（`9.04s`）  
- **端到端任務實測（PASS）**：  
  - `pi-local -p` 與 `opencode run --agent interactive` 分別於 `/tmp/local_agent_e2e_test/` 成功修正 `demo.py`（`return a - b` → `return a + b`），`git diff --color=always` 產出 ANSI 彩色逐行 Diff。  
  - `:8770` FastMCP（`knowledge`, `web-read`, `create`, `game`）皆回應 **HTTP 200**。  
  - `:8083` Trace UI 共記錄 19 筆會話與 `llm-local [iq3s]` / `llm-local [fast->iq3s]` / `llm-local [q6->iq3s]` 標籤。  
  - `ai-backup-edits` 成功備份並產出 `SHA256SUMS.txt` 至 `~/Downloads/agent_edits/20261213_033441_w1_e2e_verify/`。