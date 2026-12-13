---

## name: 3d-factory-hermes-delegate description: 透過標準 JSON CLI 將 3D 資產生成、查詢、品管與引擎匯出任務委派給 Spoke B (3d-factory) metadata: version: "1.0" source: /mnt/c/ai\_projects/3d-factory/src/discord\_bot/hermes\_bridge.py

# 3d-factory-hermes-delegate

> Hub Hermes 主腦無須經過 Discord，可直接透過標準 JSON CLI 委派 Spoke B（`/mnt/c/ai_projects/3d-factory`）產出與查核 3D 資產。所有 RTX 5080 任務均自動走 `gpu-lease` 與 `MAX_CONCURRENT_HEAVY_STAGES = 2`。

## 指令清單（一律回傳 JSON）

### 1\. 列出最近任務與已發佈資產

```sh
cd /mnt/c/ai_projects/3d-factory && python3 -m src.discord_bot.hermes_bridge list
```

### 2\. 查詢任務狀態與 `gpu-lease` 摘要

```sh
cd /mnt/c/ai_projects/3d-factory && python3 -m src.discord_bot.hermes_bridge status --job-id <job_id_or_asset_id>
```

### 3\. 送出 3D 生成任務（文字或參考圖）

```sh
cd /mnt/c/ai_projects/3d-factory && python3 -m src.discord_bot.hermes_bridge submit \
  --json '{"asset_id":"wooden_crate","prompt":"stylized wooden crate","category":"prop","profile":"personal_unrestricted"}'
```

- 測試規格時可加 `--dry-run`（不消耗 GPU）。  
- 商用專案請改用 `"profile": "commercial_clean"`（強制 MIT/Apache-2.0 授權鏈）。  
- 分件生成可加 `"part_split": true`；角色綁骨可加 `"category": "hero", "enable_rigging": true`。

### 4\. 取得 Tier-1 / Tier-2 品管結果、6 視角拼圖與 `asset_manifest.json` 路徑

```sh
cd /mnt/c/ai_projects/3d-factory && python3 -m src.discord_bot.hermes_bridge qc --asset-id <asset_id>
```

### 5\. 匯出至遊戲引擎（`godot` / `unity` / `threejs`）

```sh
cd /mnt/c/ai_projects/3d-factory && python3 -m src.discord_bot.hermes_bridge export --asset-id <asset_id> --engine godot
```

## 安全與邊界

- 本技能不讀取或輸出任何 Discord Token，也不直接操作 `/mnt/c/ai_models/`。  
- 互動預覽請提醒使用者開啟本機 Web App：`http://127.0.0.1:8790`。