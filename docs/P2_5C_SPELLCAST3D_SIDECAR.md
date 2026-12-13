# P2-5C：Spellcast3D 獨立側車整合記錄

- **來源專案**：[IgorAherne/Spellcast3d](https://github.com/IgorAherne/Spellcast3d)（**AGPL-3.0**）  
- **隔離原則**：嚴禁將 Spellcast3D 原始碼複製進 `3d-factory` 倉庫；一律以\*\*獨立側車目錄 `/mnt/c/ai_tools/spellcast3d/` ＋ 匯出目錄橋接（`exports/`）\*\*協作。

## 一、Linux 系統需求與部署方式

- 64-bit Linux（`glibc >= 2.35`）、NVIDIA Driver `>= 570`、GPU VRAM `>= 8 GB`（本機 RTX 5080 16 GB 符合）。  
- 系統工具：`git`、`curl`、`unzip`、`build-essential`。  
- 建議埠號：側車強制綁定 `127.0.0.1:8795`（避開 `8790` Web App、`8188` ComfyUI、`8080`/`8082`/`8083` LLM 服務與 `8770` MCP Gateway），並透過 `gpu-lease run --class HIGH --tag 3d-factory:spellcast3d -- ...` 排程。  
- 匯出目錄：`/mnt/c/ai_tools/spellcast3d/exports/`（每個資產獨立子目錄，輸出 `.glb` / `.fbx` / `.obj` 與 PBR 貼圖）。

## 二、權重共用策略（唯讀 Symlink，絕不覆寫 `/mnt/c/ai_models/`）

| 本機既有權重 | 來源路徑 | 共用方式 |
| :---- | :---- | :---- |
| `trellis2` / `pixal3d` / `pixal3d_mv` | `/mnt/c/ai_models/3d/trellis2/` | 唯讀 symlink |
| `moge_2_vitl_normal_fp16` | `/mnt/c/ai_models/3d/moge/` | 唯讀 symlink |
| `birefnet.safetensors` | `/mnt/c/ai_models/vision/background_removal_root/background_removal/` | 唯讀 symlink |
| `flux3-image-klein` | `/mnt/c/ai_models/image/flux/flux3-image-klein/` | 唯讀 symlink |
| `qwen_image_2.1` | `/mnt/c/ai_models/image/qwen/`（若存在） | 唯讀 symlink |

> **仍需補下載之獨有模型（預估視版本約 10–35 GB，若需全套則最高 \~103 GB）**：`TriFlow`、`LATO.2`、`Marigold-v2`（以及可選的 `Hi3D`）。安裝腳本預設為 `--dry-run` 預覽，絕不自動下載大檔。

## 三、操作指令

```sh
# 1. 安全預覽共模與缺口（預設 --dry-run）
./scripts/setup_spellcast3d_sidecar.sh --dry-run

# 2. 實際建立側車目錄與唯讀 symlink（不覆寫 /mnt/c/ai_models/）
./scripts/setup_spellcast3d_sidecar.sh --install

# 3. 透過 gpu-lease 啟動獨立側車（僅綁定 127.0.0.1:8795）
./scripts/run_spellcast3d_sidecar.sh
```

