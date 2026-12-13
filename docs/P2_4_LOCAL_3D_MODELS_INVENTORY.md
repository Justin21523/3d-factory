# P2-4 本機 3D 生成權重與引擎盤點報告

- **盤點日期**：2026-12-13  
- **盤點模式**：嚴格唯讀（未修改 `/mnt/c/ai_models/` 或 `/mnt/c/ai_tools/3dgen/`）  
- **硬體與服務狀態**：  
  - RTX 5080 16 GB：`gpu-lease` 運作正常、閒置（VRAM `744 / 16303 MiB`，可用 `15.2 GiB`）  
  - ComfyUI `0.47.1`：運行中（`http://127.0.0.1:8188`，queue idle，RAM 可用 `41.8 GB`）  
  - 離線政策：所有獨立 runner 均強制 `HF_HUB_OFFLINE=1`

## 一、商用安全引擎與權重（`commercial_clean` 預設可用）

| 元件／引擎 | 實際路徑 | 磁碟大小 | 授權 | 離線可用性 | 呼叫方式 |
| :---- | :---- | ----: | :---- | :---- | :---- |
| **`trellis32`（TRELLIS.2 32³）** | `/mnt/c/ai_models/3d/trellis2/diffusion_models/trellis_2_int8_convrot.safetensors` | 4.9 GB | **MIT** | 可用 | ComfyUI API（`asset3d.wf_trellis`） |
| **`pixal3d`** | `/mnt/c/ai_models/3d/trellis2/diffusion_models/pixal3d_int8_convrot.safetensors` | 5.3 GB | **MIT** | 可用 | ComfyUI API（`mesh_engines.comfy_graph`） |
| **`pixal3d_mv`（多視角）** | `/mnt/c/ai_models/3d/trellis2/diffusion_models/pixal3d_multiview_int8_convrot.safetensors` | 5.3 GB | **MIT** | 可用 | ComfyUI API（需 front/left/back） |
| **TRELLIS.2 VAEs \+ DINOv3** | `/mnt/c/ai_models/3d/trellis2/{vae,clip_vision}/` | 3.2 GB | **MIT** | 可用 | ComfyUI 內部載入 |
| **MoGe 2（FOV 推估）** | `/mnt/c/ai_models/3d/moge/geometry_estimation/moge_2_vitl_normal_fp16.safetensors` | 632 MB | **MIT** | 可用 | ComfyUI `pixal3d` 節點 |
| **BiRefNet（去背）** | `/mnt/c/ai_models/vision/background_removal_root/background_removal/birefnet.safetensors` | — | **MIT** | 可用 | ComfyUI `RemoveBackground` |
| **FLUX.3 \[image\] klein** *(註 1\)* | `/mnt/c/ai_models/image/flux/flux3-image-klein/` | — | **FLUX Kommunity v1.0** | 可用 | ComfyUI `wf_concept("flux", ...)` |
| **`partcrafter`（分件）** | `/mnt/c/ai_models/3d/partcrafter/` \+ `/mnt/c/ai_tools/3dgen/partcrafter/run.py` | 3.3 GB | **MIT**（形狀） | 可用 | 獨立 Python 3.12 venv（`HF_HUB_OFFLINE=1`） |
| **`holopart`（分件補全）** | `/mnt/c/ai_models/3d/holopart/` \+ `/mnt/c/ai_tools/3dgen/holopart/run.py` | 3.6 GB | **MIT**（模型） | 需避開 Sonata | 獨立 Python 3.12 venv（`HF_HUB_OFFLINE=1`） |
| **SkinTokens（自動綁骨）** | `/mnt/c/ai_models/3d/skintokens/` | 1.6 GB | 依節點條款 | 可用 | ComfyUI `wf_rig` |
| **UniRig** | `/mnt/c/ai_models/3d/unirig/` | 5.5 GB | 需逐檔確認 | 部分就位 | 既有 venv 未就位時會拒跑 |

> *註 1*：本機磁碟目錄為 `flux3-image-klein`（含 `qwen3vl_4b_int8_convrot.safetensors`、`flux2-vae.safetensors` 與 `LICENSE.md`），其 `FLUX Kommunity License v1.0` 允許年營收低於 US\$5M 的 Qualifying User 商用其 **Outputs**。

## 二、僅限研究模式（`profile="research"`，於 `commercial_clean` 嚴格阻擋）

| 元件／引擎 | 實際路徑 | 磁碟大小 | 阻擋原因 |
| :---- | :---- | ----: | :---- |
| **`hunyuan21` / `hunyuan2mv` / `xpart`** | `/mnt/c/ai_models/3d/hunyuan3d/` | 32 GB | Tencent Community License（地域限制 EU/UK/KR） |
| **`sonata` / `p3sam`** | `/mnt/c/ai_models/3d/sonata/` | 414 MB | **CC-BY-NC 4.0（嚴格非商用）** |
| **`partpacker`** | `/mnt/c/ai_models/3d/partpacker/` | 3.0 GB | NVIDIA 非商用授權 |
| **`trellis64`** | `/mnt/c/ai_models/3d/trellis2/` | 共用 | 16 GB VRAM 高機率 OOM（5/8 爆顯存） |
| **`direct3d_s2`** | `/mnt/c/ai_models/3d/direct3d/` \+ `dinov2_vitl14_reg/` | 5.2 GB | 16 GB VRAM 僅能跑 512 中間解析度（3/8 OOM） |
| **`hymotion` / `kimodo` / `gvhmr`** | `/mnt/c/ai_models/motion/` | — | Tencent 地域條款 / NVIDIA / 非商用研究授權 |

## 三、缺口與建議

1. **獨立 `RMBG-2.0`**：本機未見且授權為 CC-BY-NC，已改採 **BiRefNet（MIT）** 作為唯一商用安全去背方案。  
2. **24 GB VRAM 層**：`trellis64`、`direct3d_s2 (1024)`、`xpart` 受限於 RTX 5080 16 GB，留待未來 24 GB+ GPU 啟用。  
3. **排程統一化**：既有 `3dgen/` 與 `asset3d.py` 本身未呼叫 `gpu-lease`，因此 Spoke B 一律透過 `src/asset_factory/generators/dispatcher.py` 以短生命週期子行程 `gpu-lease run --class BATCH --tag 3d-factory:<asset_id>:gen -- ...` 包裝執行。