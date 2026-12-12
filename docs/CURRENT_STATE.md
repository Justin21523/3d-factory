# Spoke B（3D Factory）當前進度狀態

- **最後更新**：2026-12-13  
- **目前階段**：**Phase 0（專案初始化完成，準備執行 DR-B1 與 DR-B2 深度調研）**  
- **主專案底座基準**：`workstation_ops` M17 Phase D 結案（commit `4e50f87`，紅線違規 0）。  
- **已就位之本機引擎與工具**：  
  - Blender `4.5.17 LTS`（`/mnt/c/ai_tools/blender/current/blender`）  
  - Godot `4.7.2-stable`（`/mnt/c/ai_tools/godot/current/Godot_v4.7.2-stable_linux.x86_64`）  
  - Three.js `0.187.0`（離線 vendor 於 `/mnt/c/ai_tools/app-adapters/vendor/`）  
  - Unity Editor `6000.4.9f1`（`/home/justin/Unity/Hub/Editor/6000.4.9f1/Editor/Unity` — 授權已啟用，見下方「Unity 驗收（2026-12-13）」）  
  - 既有一代 3D 工具：`asset3d` / `motion3d`（`/mnt/c/ai_tools/3dgen/`）  
- **下一步**：執行 **DR-B1（3D 資產全自動產線）** 與 **DR-B2（跨引擎空間幾何與 Unity/Godot/Three.js 橋接）** → 彙整 Spoke B 實作藍圖 v1。

## Unity 驗收（2026-12-13）

- **Unity Hub 修復**：根因是使用者層 `~/.local/share/applications/unityhub.desktop` 的 `Exec` 指向不存在的 `/opt/unityhub/unityhub`（journal：status 127），Hub 本身無崩潰。實際安裝為 `/usr/lib/unityhub`（入口 `/usr/bin/unityhub`）。已新增 `~/.local/bin/unityhub-safe`（清除 NVIDIA PRIME 變數後呼叫 `/usr/bin/unityhub`），`.desktop` 改指向它（備份：`unityhub.desktop.bak-20261213`）。啟動後存活 >30 秒。未動任何 GPU 驅動 / 共用底座。
- **授權狀態**：Unity 6 使用 entitlement 授權（`~/.config/unity3d/Unity/licenses/UnityEntitlementLicense.xml`，2026-12-13 00:15 更新），不產生 `Unity_lic.ulf`；Licensing Client 回報 `Found 1 entitlements`。
- **6000.4.9f1 `-batchmode` 驗收**（測試專案已清理）：
  - 測試 1：`-batchmode -nographics -quit -projectPath ... -logFile -` → Exit 0，無 `error CSxxxx`、無 License 失敗（僅有無害訊息 `Access token is unavailable; failed to update`，隨後 `Successfully updated license`）。
  - 測試 2：Justin 已安裝 `xvfb`（`sudo apt install xvfb`）。以 `Xvfb :97 -screen 0 1280x720x24` + `DISPLAY=:97` 不加 `-nographics` 執行 → Exit 0，初始化 OpenGL 4.6 / llvmpipe 渲染上下文成功（先前以 Xephyr 亦通過）。注意：在 agent 工具環境下 `xvfb-run` 會卡住（等待 SIGUSR1），請改為手動啟動 Xvfb 再設 `DISPLAY`。DR-B2 截圖與視覺 QA 可行（CPU 軟體渲染）。
