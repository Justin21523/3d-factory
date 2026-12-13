# P2-1：Tier-1 九道硬門禁 ＋ Tier-2 AMD iGPU 6 視角拼圖與 R9700 合取式 VLM 審查

- **實作日期**：2026-12-13  
- **範圍**：`src/asset_factory/blender_qc_gate.py`、`qc_cli.py`、`blender_qc_sheet.py`（新）、`qc_sheet_cli.py`（新）、`vlm_qc_audit.py`（新）  
- **測試**：`tests/test_blender_qc_gate.py`（3 → 11 項）、`tests/test_vlm_qc_audit.py`（新 18 項）；全專案 `python3 -m unittest discover -s tests -v` → **47 項全通過（1 項 live 預設跳過）**

---

## 一、Tier-1：九道確定性硬門禁（零 LLM，Blender 4.5.17 LTS 無頭）

報告新增 `gates[]`（每道門禁 `status` \= PASS / FAIL / WARN / SKIP ＋ `evidence` 數值）、`gate_summary`、`fail_reasons`（依門禁順序攤平，向後相容）。

| \# | 門禁 ID | 判定邏輯 | 預設門檻 |
| :---- | :---- | :---- | :---- |
| G1 | `G1_manifold_topology` | 非流形邊／頂點、孤立頂點、孤立邊、`allow_open_surface=false` 時要求 watertight（boundary edge \== 0） | 全部 0 |
| G2 | `G2_normal_orientation` | 零長度／非有限面法線；封閉殼 `signed_volume > 0`（反向法線直接 FAIL） | 法線警告、負體積 FAIL |
| G3 | `G3_degenerate_geometry` | 零面積面、退化邊（`< 1e-5 m`）、非有限頂點、空幾何 | 全部 0 |
| G4 | `G4_floating_fragments` | 連通殼計數＋微碎片（`faces < 20` **且** 體積 `< 0.5%` 總體積） | shells 依 profile；微碎片 0 |
| G5 | `G5_lod_polycount_budget` | 分級 LOD 預算（LOD0/1/2，依物件名 `_LOD0/1/2` 分組）＋單檔三角面預算與硬上限 | 見下表 |
| G6 | `G6_uv_integrity_and_utilization` | UV 全部落在 `[0,1]²`（越界 loop \== 0）、512² 光柵覆蓋率（利用率）、重疊面積估計、UV layer／材質／貼圖完整性 | 越界 0；利用率 ≥ 0.70（hero 0.78）；重疊 ≤ 0.1% |
| G7 | `G7_skin_weight_integrity` | 綁骨網格（vertex group / armature modifier / armature parent）每頂點 `1 ≤ k ≤ 4`、\` | Σw − 1.0 |
| G8 | `G8_grounding_and_metric_scale` | \` | min\_z |
| G9 | `G9_gltf2_spec_and_extension_contract` | GLB JSON chunk 解析、`asset.version == 2.0`、chunk 4-byte 對齊、POSITION 屬性、**Master `.glb` 禁用 `KHR_draco_mesh_compression` / `KHR_mesh_quantization` / `EXT_meshopt_compression`**、Khronos `gltf_validator` `numErrors == 0` ＋ 關鍵 Warning 攔截 | 見下 |

### 1\. 分級 LOD 預算（DR-B1 4.1 第 5 項）

| profile | LOD0 | 硬上限 | LOD1 | LOD2 | max\_disconnected\_shells | min\_uv\_utilization |
| :---- | ----: | ----: | ----: | ----: | ----: | ----: |
| `hero` | 35,000 | **50,000** | 12,000 | 4,500 | 8 | 0.78 |
| `prop` | 10,000 | 10,000 | 3,500 | 1,200 | 1 | 0.70 |
| `modular` | 4,000 | 4,000 | 1,200 | 400 | 64 | 0.70 |
| `env` | 4,000 | 4,000 | 1,200 | 400 | 64 | 0.70 |

- `env` 保留為 **`modular` 的別名**（`profile_resolved` 欄位記錄解析結果）；注意 `env` 的面數預算由舊的 30,000 改為 4,000。  
- 超過 `max_tris` → `triangle_budget_exceeded`；超過 `max_tris_hard_cap` → `triangle_hard_cap_exceeded`；LOD 群組超標 → `lod_budget_exceeded`。

### 2\. UV 越界與利用率（實測）

- 以 `mesh.loop_triangles` ＋ UV loop 做 512×512 光柵化，`uv_coverage_ratio` \= 覆蓋格數／總格數（加權平均），`uv_overlap_ratio` \= (ΣUV 三角面積 − 覆蓋面積)／ΣUV 面積。  
- 實測 `good_prop.glb`（Blender 預設 cube UV）：`uv_coverage_ratio = 0.375015`、`uv_out_of_bounds_loops = 0`、`uv_overlap_ratio = 0.0` → **WARN**（`uv_utilization_low`，不阻擋）。  
- 可配置：`uv_utilization_hard_fail: true` 時同一資產轉為 **FAIL**（測試 `test_uv_utilization_estimate_reported` 實測兩條路徑）。  
- 越界 fixture（`uv_oob.glb`，UV 經 `u*1.6+0.15`／`v*1.2-0.1` 後 u 最大 1.55、v 最小 −0.1）→ `uv_out_of_bounds_loops = 21`、`uv_out_of_bounds_verts = 14`、`uv_min = [0.35, -0.1]`、`uv_max = [1.55, 1.1]` → G6 FAIL，其餘門禁維持 PASS。

### 3\. 骨骼權重（G7）

- fixture `rigged_bad.fbx`（5 骨 armature、vertex 0 有 5 個影響、vertex 1 權重和 0.5）實測：`skin_max_influences_seen = 5`、`skin_verts_over_max_influences = 1`、`skin_verts_non_normalized_weights = 1`、`skin_max_abs_weight_sum_error = 0.49999999` → **只有 G7 FAIL**（`gate_summary.failed_gates == ["G7_skin_weight_integrity"]`）。  
- 注意：**glTF 匯出器會把影響骨數裁到 4 並自動歸一化**，因此該缺陷用 FBX round-trip 重現（glb 版本量測到 `maxk = 4`、`maxerr = 3e-08`）。

### 4\. glTF 2.0 擴充與驗證（G9）

- 內建 GLB 容器解析（header／chunk 對齊／JSON chunk／`extensionsUsed`／primitive extensions）永遠執行。  
- 外部驗證器搜尋順序：`GLTF_VALIDATOR_BIN` → `gltf_validator`／`gltf-validator`（PATH）→ `/mnt/c/ai_tools/media/gltf-tools/gltf-validate`（本機 Khronos 包裝，唯讀執行，不改動 `/mnt/c/ai_tools/`）。  
- 實測：`good_prop.glb` → `validator_version 2.0.0-dev.3.10`、`num_errors = 0`；找不到驗證器時輸出 `gltf_validator_unavailable` warning 並以內建檢查保底。  
- 模擬 Draco 夾帶（直接改寫真實 `.glb` 的 JSON chunk，加入 `KHR_draco_mesh_compression`）：  
  - `--asset-class master`（預設）→ `forbidden_gltf_extension: [...]` → G9 FAIL、exit 2。  
  - `--asset-class web` → 轉為 warning `compressed_extensions_allowed_for_web`，不再因此 FAIL。

---

## 二、Tier-2：6 視角診斷拼圖（AMD iGPU 離屏）

`blender_qc_sheet.py`（Blender 內）＋ `qc_sheet_cli.py`（本機包裝）：

- **版面**：2×3、cell 512×512 → **1536×1024 JPEG**；上排 `FRONT / BACK / LEFT` 正交，下排 `RIGHT` 正交、`3/4 PERSPECTIVE`（方位 45°／仰角 35°、50 mm）、`WIREFRAME + RIG DIAGNOSTIC`。  
- **棚燈**：`view_transform = Standard`，世界背景線性 0.2140 → 輸出 **sRGB \#808080**（四角實測 128±6）；三盞 SUN（3.2／1.5／1.4）；地面在 `min_z`（Blender Z-up ＝ glTF 匯出 min\_y）＋連續地面線＋**0.25 m 次要／1.0 m 主要公制刻度**；每格左上角白字視角標籤（含 ortho scale／persp 距離）。  
- **線框＋骨架**：`WIREFRAME` modifier 產生實際管線幾何（深色自發射）＋骨架 box 診斷網格；綁骨資產預設套用「舉手 55°／微蹲 −20°／脊柱 −8°」壓力姿態以暴露肩胯撕裂（可用 `--no-diagnostic-pose` 關閉）。  
- **GPU 紅線**：包裝層移除 `DISPLAY`／`WAYLAND_DISPLAY`／`XAUTHORITY` 並設 `MESA_VK_DEVICE_SELECT=renderD129`；腳本內把 `OPTIX/CUDA/HIP/ONEAPI` 全部停用、`compute_device_type=NONE`，因此 **不碰 RTX 5080（gpu-lease）也不碰 R9700 推論卡**。渲染鏈：`BLENDER_EEVEE_NEXT → BLENDER_WORKBENCH → CYCLES(CPU)`。  
  - 本機 Blender 4.5.17 的 Cycles **沒有 Vulkan 後端**（`('NONE','CUDA','OPTIX','HIP','ONEAPI')`），故 EEVEE Next 走 Mesa/OpenGL 離屏；`MESA_VK_DEVICE_SELECT` 仍照工單設定（對 Vulkan 路徑生效）。  
  - 實測（1536×1024、6 格）：`render_seconds = 2.065`（EEVEE Next）、整張像素變異數 **1560（0–255 尺度）**、各 cell 變異數 456–1811、`nvidia-smi` 前後皆 `util 0% / 284 MiB`（未變動）、`renderD129` amdgpu busy 有活動訊號。

## 三、Tier-2：合取式 VLM 審查（`vlm_qc_audit.py`）

- 端點 `http://127.0.0.1:8082/v1/chat/completions`，預設模型 `llm-local/iq3s`；先探測 `/v1/models` 的 `input_modalities` 決定是否送圖（本機 `["text","image"]` → 送圖）。  
- **5 項合取布林**：`semantic_alignment`、`structural_integrity`、`anatomy_or_symmetry`、`pbr_texture_cleanliness`、`scale_and_grounding_visual`。  
  - **任一 false → 強制 `overall_pass = false`**，並記錄 `override_applied`（VLM 宣稱 `overall_pass=true` 但欄位有 false 時，實測 `override_applied = true`）。  
  - 另外 `confidence < 0.80` 或 Tier-1 未過 → 同樣擋下。  
- **最小回退動作 `retry_action`**（取所有失敗項之中「足以修好」的最便宜階段）： `anatomy_or_symmetry → RERIG_ONLY(1)`、`pbr_texture_cleanliness → REBAKE_OR_DELIGHT(2)`、`semantic_alignment → REGENERATE_2D(3)`、`structural_integrity / scale_and_grounding_visual → REGENERATE_3D(4)`。  
- **有界重試**：`--max-attempts 3`（state JSON 累計 attempts）→ 第 3 次仍未過即 `QUARANTINE`，並把 Tier-1 報告、拼圖、審計報告複製到 `artifacts/quarantine/<asset_id>/`。  
- **fail-closed**：端點連不上（`ENDPOINT_UNREACHABLE`）、無圖片輸入（`IMAGE_INPUT_UNAVAILABLE`）、輸出無法解析／缺欄位（`VLM_OUTPUT_INVALID`）一律 `overall_pass = false`，且**不消耗重試次數**（`attempt_consumed = false`）。  
- 離線測試用 `--mock-vlm`（`--mock-verdict` / `--mock-verdict-file`，可故意餵非 JSON 測 fail-closed）。

### 真實端點實測（`llm-local/iq3s`，2026-12-13）

| 案例 | 結果 | 延遲 | token |
| :---- | :---- | ----: | :---- |
| `good_prop.glb`（Tier-1 PASS）＋拼圖 | 5 項全 true、`confidence 0.90`、`overall_pass true`、`retry_action NONE` | 23.8 s | prompt 2512（含圖）／completion 817 |
| `bad_prop.glb`（破洞＋懸浮 1.5 m＋孤立頂點，Tier-1 FAIL） | `semantic/structural/anatomy/scale = false`、`confidence 0.92`、`overall_pass false`、`retry_action REGENERATE_3D`；defects 精確點出「4 non-manifold edges、1 loose vert、min\_z=1.5 m 懸浮」 | 28.9 s | prompt 2583／completion 1081 |

- 實測修正：本機推理模型曾把整個 token 預算花在 reasoning 而 `content` 空字串 → 加入 **token 預算自動升級（1600 → 最多 4096）**、`reasoning_effort=low`、以及 **schema 修復回合**（把驗證錯誤回給模型要求重送，`--parse-retries` 預設 2）。

---

## 四、日常指令

```sh
# Tier-1（9 道硬門禁）
python3 src/asset_factory/qc_cli.py --input asset.glb --profile prop --out qc_report.json
python3 src/asset_factory/qc_cli.py --input asset_master.glb --profile hero --asset-class master --out qc.json

# Tier-2 6 視角拼圖（AMD iGPU，零 X11）
python3 src/asset_factory/qc_sheet_cli.py --input asset.glb --out qc_sheet.jpg

# Tier-2 合取式 VLM 審查（真實端點）
python3 src/asset_factory/vlm_qc_audit.py --tier1-report qc_report.json --asset-id crate_001 \
  --prompt "wooden cargo crate" --category prop --height-m 1.0 --render-sheet --input asset.glb \
  --out vlm_audit.json
# 離線／CI：加 --mock-vlm；live 測試：VLM_QC_LIVE=1 python3 -m unittest discover -s tests
```

## 五、已知限制（誠實記錄）

1. 本機 Blender 4.5.17 無 Cycles Vulkan 後端 → iGPU 路徑實際由 Mesa/OpenGL（EEVEE Next）離屏完成；`MESA_VK_DEVICE_SELECT=renderD129` 保留給 Vulkan 路徑，並已用 `nvidia-smi`＋amdgpu busy 證明未用 RTX 5080。  
2. UV 利用率是 512² 光柵**估計值**（預設只 warning）；重疊率同理。  
3. glTF 匯出器會裁到 4 骨並歸一化權重，G7 的缺陷重現需 FBX round-trip。  
4. `env` profile 現為 `modular` 別名，面數預算 30,000 → 4,000（既有測試未使用 `env`，無回歸）。  
5. 綁骨壓力姿態採名稱啟發式（`upper_arm|shoulder|thigh|spine…`）；非人類命名骨架（例如 `B0..B4`）不會套用姿態，報告如實記錄 `applied: false`。  
6. 拼圖目前為純視覺診斷圖（公制刻度為幾何刻度，非文字數值標籤）；VLM 的公制判斷主要來自 Tier-1 metadata JSON。