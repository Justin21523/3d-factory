# 一代 3D 工具唯讀盤點報告（`/mnt/c/ai_tools/3dgen/` 與 `asset3d` / `motion3d`）

- **盤點日期**：2026-12-13  
- **盤點模式**：嚴格唯讀（未修改 `/mnt/c/ai_tools/` 與 `/mnt/c/ai_models/` 任何檔案）  
- **硬體基準**：RTX 5080 16 GB（主力推理卡）

---

## 一、目錄結構與入口對照

既有一代 3D 產線由兩組目錄協同組成：

1. **多引擎 Mesh 生成與拆件實驗區（`/mnt/c/ai_tools/3dgen/`）**  
   - `common/`：共用調度與評測模組（核心為 `mesh_engines.py`，由 `asset3d --mesh-engine` 直接 `sys.path.insert` 匯入；另含 `run_gen.py`、`score_mesh.py`、`turntable.py`、`engines_status.md`、`downloads_m11.md` 等 M11–M12 評測腳本）。  
   - 獨立引擎子目錄（各自擁有 `run.py` 與獨立 `venv/`）：  
     - `hunyuan21/`（單圖形狀 \+ PBR 貼圖）  
     - `hunyuan2mv/`（多視角形狀 \+ HY Paint 2.1）  
     - `direct3d_s2/`（512 解析度；含自編譯 `torchsparse` 與 `flash_attn_shim.py`）  
     - `direct3d_v3/`（僅 clone 原始碼，因 `dinov3-vith16plus` gated 權重未啟用）  
     - `partpacker/`、`partcrafter/`、`holopart/`、`hunyuan3d_part/`（X-Part）、`p3sam/`（面級語意分割）  
     - `comfy_rocm/`（R9700 ROCm ComfyUI 實驗環境，因硬體異常 `HSA_STATUS_ERROR_EXCEPTION` 已停止測試）  
2. **CLI 主入口（`/home/justin/.local/bin/` 符號連結）**  
   - `asset3d` → `/mnt/c/ai_tools/media/asset3d/asset3d.py`  
   - `motion3d` → `/mnt/c/ai_tools/media/motion3d/motion3d.py`  
   - `gpu-lease` → `/mnt/c/ai_tools/rag/gpu-lease/gpu_lease.py`

---

## 二、Python 虛擬環境（venv）盤點

| 區域 | 虛擬環境路徑 | Python 版本 | 用途 |
| :---- | :---- | :---- | :---- |
| `3dgen` | `common/venv`, `comfy_rocm/venv`, `direct3d_s2/venv`, `holopart/venv`, `hunyuan21/venv`, `hunyuan2mv/venv`, `partcrafter/venv`, `partpacker/venv` | `3.12.13` | 8 個獨立引擎／共用環境 |
| `3dgen` | `hunyuan3d_part/venv`, `p3sam/venv` | `3.11.15` | X-Part 與 P3-SAM（因依賴鎖定 3.11） |
| `motion3d` | `/mnt/c/ai_tools/media/motion3d/venvs/{hymotion,kimodo,gvhmr}` | 獨立 venv | 動作生成（HY-Motion / Kimodo）與影片動作擷取（GVHMR） |
| `asset3d` | 系統 `python3` \+ Blender `4.5.17 LTS` 內建 Python | 系統 / Blender | 流程調度、ComfyUI HTTP API 與 Blender 幾何／綁骨腳本 |

---

## 三、現有 CLI 參數摘要

### 1\. `asset3d`（文／圖 → 綁骨與動畫 3D 角色 GLB \+ FBX \+ 預覽 mp4 \+ QA report）

- **核心輸入**：`--prompt`, `--image`, `--engine {qwen|flux|both}`（預設 `qwen`）, `--views {front|multi}`  
- **幾何與貼圖**：`--mesh-engine {trellis32|trellis64|pixal3d|pixal3d_mv|hunyuan21|hunyuan2mv|direct3d_s2|partpacker|partcrafter|xpart|holopart}`（預設 `trellis32`）, `--tris 20000`, `--height 1.8`, `--texture 2048`  
- **拆件、綁骨與衣料（M12）**：`--pose-spec {auto|on|off}`, `--split {p3sam|off}`（預設 `p3sam`）, `--rigger {skintokens|unirig}`, `--rig-tries 3`, `--garment {s1|s2|s3|off}`, `--legs {auto|off|base|a|b|c}`, `--secondary {auto|off}`, `--cloth {auto|off}`  
- **動作與輸出**：`--motions "run,jump,wave"`, `--motion-engine`, `--proportion {auto|off}`, `--preview {fast|hq}`, `--out /mnt/c/ai_projects/assets3d`, `--from-raw`, `--resume-from-rig`  
- **交付分級（`delivery.py`）**：自動評定 `preview < mesh < textured < rigged_animated < game_ready`，並標記非商用元件。

### 2\. `motion3d`（為角色追加動作至 GLB / FBX，並快取至動作庫）

- **來源（三選一）**：`--text`（HY-Motion 1.0 主力 / Kimodo 備援）、`--video`（GVHMR 單人固定鏡頭擷取）、`--ltx`（先以 LTX 生成 5 秒影片再進 GVHMR）  
- **重定向與輸出**：`--char <dir|glb>`, `--engine {hymotion|kimodo}`, `--name`, `--loop`, `--root-motion`, `--duration 4.0`, `--cloth {auto|off}`, `--proportion {auto|off}`, `--preview {fast|hq|none}`  
- **批次與查詢**：`--batch jobs.json`、`--list`；動作庫存放於 `/mnt/c/ai_projects/motions/`（以 `.npz` \+ `.bvh` \+ `meta.json` 去重快取）。

---

## 四、依賴權重模型與授權邊界（`/mnt/c/ai_models/3d/`）

本機 `/mnt/c/ai_models/3d/` 已就位約 **74.3 GB**（含 M11 匯入之 62.6 GB），所有獨立 runner 均強制 `HF_HUB_OFFLINE=1` 離線載入：

| 模型目錄 | 佔用空間 | 對應引擎／用途 | 授權與商用風險 |
| :---- | :---- | :---- | :---- |
| `hunyuan3d/` | 32 GB | `hunyuan21`, `hunyuan2mv`, `xpart`, `p3sam`, HY Paint 2.1, DINOv2-giant | **Tencent Community License（排除 EU/UK/KR，\>1M MAU 需另授權）** |
| `trellis2/` | 19 GB | `trellis32`, `trellis64`, `pixal3d`, `pixal3d_mv`（ComfyUI） | **MIT（商用安全）** |
| `unirig/` | 5.5 GB | `--rigger unirig`（目前 venv 未就位時會拒跑） | 需確認個別權重條款 |
| `direct3d/` \+ `dinov2_vitl14_reg/` | 5.2 GB | `direct3d_s2` | **MIT / Apache-2.0（商用安全）** |
| `holopart/` | 3.6 GB | `holopart` | 模型 **MIT**，但管線依賴 Sonata/HY Paint |
| `partcrafter/` | 3.3 GB | `partcrafter` | 模型 **MIT**，但貼圖依賴 HY Paint |
| `partpacker/` | 3.0 GB | `partpacker` | **NVIDIA 非商用授權（Non-Commercial）** |
| `skintokens/` | 1.6 GB | ComfyUI SkinTokens 自動綁骨 | 依 ComfyUI 節點套件條款 |
| `moge/` | 632 MB | `pixal3d` FOV 推估 | **MIT** |
| `sonata/` | 414 MB | `p3sam` / `xpart` / `holopart` 編碼器 | **CC-BY-NC 4.0（嚴格非商用）** |

> 另 `motion3d` 依賴 HY-Motion 1.0（Tencent 地域限制）、Kimodo（NVIDIA Open Model License）、GVHMR（非商用研究授權）與 YOLOv8（AGPL-3.0）。

---

## 五、`gpu-lease` 呼叫現況（關鍵安全發現）

經全文檢索 `/mnt/c/ai_tools/3dgen/`、`/mnt/c/ai_tools/media/asset3d/` 與 `/mnt/c/ai_tools/media/motion3d/`：

- **現況：完全未呼叫 `gpu-lease`（0 處引用）**。  
- **既有替代做法**：  
  - `asset3d` 直接透過 HTTP 與 ComfyUI（`127.0.0.1:8188`）通訊，並以背景執行緒輪詢 `/proc/meminfo`（`<16 GiB` 拒跑、`<8 GiB` 中斷）與 `nvidia-smi`。  
  - `motion3d` 使用 `/run/user/<uid>/motion3d.lock`（`flock`）避免重複執行，並自行呼叫 ComfyUI `POST /free` 後檢查 RTX 5080 剩餘 VRAM（`hymotion`: 10.5 GB、`gvhmr`: 7.5 GB、`kimodo`: 2.5 GB）。  
  - `p3sam/run.py` 等獨立 runner 直接透過 `nvidia-smi` 解析 RTX 5080 UUID 鎖定 `CUDA_VISIBLE_DEVICES`。  
- **風險**：若未透過 `gpu-lease run --class BATCH|HIGH --tag <name> -- ...` 包裝，直接啟動獨立 Python runner 會被 `gpu-lease` 視為「未知算力行程（Implicit HIGH）」，進而搶佔或中斷 Hub 上其他受管 BATCH/INTERACTIVE 任務。

---

## 六、現有可用模組

1. **8/8 穩定通過的 Image-to-3D 引擎（RTX 5080 16 GB）**：  
   - ComfyUI 原生（MIT 商用友善）：`trellis32`、`pixal3d`、`pixal3d_mv`  
   - 獨立 venv：`hunyuan21`、`hunyuan2mv`、`partpacker`、`partcrafter`、`holopart`（需先清 VRAM）  
2. **端到端角色產線與確定性 QA**：  
   - `asset3d` 完整串接：概念圖（Qwen-Image 2.1）→ Mesh → Blender 清模／減面 → SkinTokens 自動綁骨 → 次級動態（裙擺／尾巴／耳朵）→ GLB/FBX 匯出 → `gltf-validate` 與 Blender 重匯驗證 → `delivery.py` 分級。  
   - `motion3d` 完整串接：文字／影片動作生成 → 動作庫快取 → Mixamo 比例感知重定向 \+ 雙骨腳底鎖定 IK → 動作 QA（腳滑、穿地、拉扯、循環接縫）與極端姿態 Contact Sheet。  
3. **共用調度介面**：`3dgen/common/mesh_engines.py` 已將 11 個引擎抽象成統一的 `generate(ns, engine, front_rgba, mv_rgbas, out_glb, seed, tag)` 介面。

---

## 七、瓶頸／缺口

1. **算力排程缺口（高優先）**：完全未對接 `gpu-lease`，違反 Spoke B 與 Hub 的「所有 RTX 5080 算力走 `gpu-lease`」介面契約。  
2. **16 GB VRAM 天花板**：`trellis64`（5/8 OOM）、`direct3d_s2`（僅能跑 512 中間解析度，3/8 OOM）、`xpart`（6/8 OOM）；R9700 ROCm 方案因硬體異常已中止。  
3. **僅涵蓋「人形角色」，缺乏場景與硬表面道具產線**：現有 `asset3d` 預設強綁 A-pose 人物提示詞、Mixamo 骨骼與步態動畫，尚無模組化場景（modular environment）、硬表面道具（props）、碰撞體（collision proxy）與多引擎材質轉換管線。  
4. **商用授權污染風險**：預設 `--split p3sam`（引入 CC-BY-NC `sonata`）與 Qwen-Image / HY Paint 皆帶非商用或地域條款，缺少「純商用安全模式（Commercial-Clean Profile）」開關。  
5. **環境碎片化**：`3dgen` 內多達 10 個獨立 venv（且混用 Python 3.11 / 3.12）與多處硬編碼路徑（如 `/mnt/c/ai_projects/assets3d`），難以直接作為 Python 套件匯入。  
6. **跨引擎整合缺口**：僅輸出通用 GLB/FBX，尚未自動生成 Godot（`.uid` / `.tscn` / 碰撞體）、Unity（`.meta` / Prefab / Humanoid Avatar）與 Three.js（壓縮優化 / LOD）之引擎即用包。

---

## 八、後續整合建議（對接 Spoke B `src/asset_factory/`）

1. **建立 `gpu-lease` 包裝層（優先落地）**：  
   - 在 `src/asset_factory/` 建立統一的 Subprocess Adapter，所有呼叫 `asset3d`、`motion3d` 或 `3dgen` 獨立 runner 的任務，一律透過 `gpu-lease run --class BATCH --tag 3d-factory:<job> -- ...` 執行（並配合 `gpu-lease free-comfy` 釋放 ComfyUI 顯存），嚴禁繞過租約直佔 RTX 5080。  
2. **以「只呼叫、不修改」原則封裝既有產線**：  
   - 將 `/mnt/c/ai_tools/media/asset3d/asset3d.py` 與 `motion3d.py` 視為唯讀下游 CLI 引擎，在 `src/asset_factory/` 實作結構化設定檔（YAML/JSON Spec）、輸出目錄導向 `artifacts/`（再由 `scripts/archive_to_6tb.sh` 定期鏡像至 6TB），以及統一的 JSON QA 彙整器。  
3. **區分「商用安全 Profile」與「研究／高細節 Profile」**：  
   - 商用安全 Profile 預設鎖定 `trellis32` / `pixal3d`（MIT）+ `--split off`（避開 `sonata` CC-BY-NC），並於 `delivery.py` 之上強化授權閘門，確保 `agent-gate` 可自動稽核。  
4. **擴充非角色資產管線（DR-B1 重點）**：  
   - 復用 `mesh_engines.py` 的 `pixal3d` / `trellis32` / `hunyuan21` 靜態 Mesh 階段，於 `src/asset_factory/` 新增「道具／場景」無綁骨管線（自動原點對齊、真實尺度正規化、凸包／簡化碰撞體生成與 Blender `bmesh` 確定性品管）。  
5. **預留 24 GB+ VRAM 擴充點**：  
   - 將 `trellis64`、`direct3d_s2 (1024)`、`xpart` 標記為 `vram_tier: 24gb`，待未來 RTX 3090 24 GB 就位後透過設定檔一鍵解鎖，不影響現有 16 GB 穩定路徑。