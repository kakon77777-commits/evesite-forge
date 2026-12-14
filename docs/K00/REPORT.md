# K00 基線審查與驗收紀錄

- [原始基線 commit](https://github.com/kakon77777-commits/evesite-forge/commit/5a938952216bdcf8f9d77531faeb506d755e2ff4)；公開個人倉庫。
- [憲章](CHARTER.md)、[路線圖](ROADMAP.md)、[機器可讀基線](legacy-baseline.json)。
- 已審查：生成器、批次建置、登錄、兩份來源 JSON、測試、CI、部署流程、歷史回執及根目錄入口。原始碼與發布流程維持不變。
- 現行批次建置刪除 public/sites 後重建，失敗可造成部分產物；現行產物輸出包含完整 theory.json 及其 documents，未建立獨立的公開 allowlist；文件路徑未做嚴格 confinement；部分互動數值直接插入 HTML 屬性；原驗證只覆蓋基本欄位與文件存在性。禁止把不受信任輸入交給舊生成器。K01/K05/K07 需處理。
- 現行部署 workflow 由 main push、合併事件及手動觸發，整個 workflow 具 contents:write，並寫回 main 回執。現有 main 分支 metadata 顯示未受保護。K08 之前不得把私人或未核准內容合併進 main；發布治理需獨立封閉。
- 舊回執記錄 2026-07-24 成功，不代表當前網站在線或現行 commit 已部署。K00 不重新部署。
- 測試命令：`python tests/test_legacy_compat.py`。五個 unittest case 驗證兩站登錄與入口、產物與原稿內容、互動契約標記、重建確定性、根頁保留。只在暫存資料夾生成，不接觸實站；不等於瀏覽器互動、安全或真實部署驗收。
- 本地 clone 嘗試因環境無法解析 github.com 而失敗；提交前未執行真實舊站回歸。CI 結果須依實際 run 核對，不得預先標記 PASS。
- 下一輪 K01：通用 Site Manifest v1、版本及公開權限契約、有效及拒絕樣例；先建立資料契約，保持舊資料向後相容。
