# K01 — Site Manifest v1

狀態：契約實作／離線測試；沒有部署、授權或資產資料庫。

## 使用
```sh
python -m core.manifest.contract validate examples/manifests/research-preview.json
python -m core.manifest.contract validate examples/manifests/rejected-production.json
python -m core.manifest.contract migrate-legacy
python tests/test_manifest_contract.py
python tests/test_legacy_compat.py
```
第一條應 exit 0，第二條應 exit 1。遷移命令只向 stdout 輸出，不寫入 registry、public 或任何服務。不可將真實私人清冊重導向公開倉庫。

## 契約
- schema_version：固定 v1；site_id：穩定、不含網址的邏輯身份；title/site_type：展示名稱與站點形態。
- classification：purpose / technology / audience 三個獨立分類。audience 是預定可見性，不是實際訪問權證。
- lifecycle：來源宣告的候選／參考／開發／測試／營運／維護／退役／封存／未知。它不是線上可用性證據。K02 將分離聲稱與觀測資料。
- source：Git 使用 owner/name + 完整 40 位小寫 SHA-1，或來源包使用 64 位 SHA-256；兩種來源互斥。root 是來源內部相對目錄。visibility 是來源分類；未知不得用於 production 意圖。K01 未拉取來源或檢驗來源包內容。
- projection：none 或精確檔案 allowlist，路徑相對於 source.root；不支援 glob、絕對路徑、..、隱藏檔、保留裝置名、大小寫碰撞與檔案/目錄衝突。v1 採可攜 ASCII 路徑；Unicode 路徑留待後續受測試的契約升級。僅詞法檢查；不等於檔案存在、無符號連結、內容安全或公開批准。
- deployment：provider、strategy、target_id（邏輯目標）、mount_path（subpath 才使用）。不收憑證、URL、真實 DNS 或任意執行命令。Pages 在 v1 僅描述靜態輸出；適配器實作留待 K08。
- release.request：none / preview / production，都是意圖。production 須公開受眾、明確 allowlist、已知來源可見性、非本地目標及 approval_ref；不支援私人 production 直到有認證適配器。preview 同樣需要隔離與授權，不能視為公開許可。
- governance：policy_id、approval_ref、auto_update_requested。approval_ref 是不透明引用，不驗證真實批准；auto_update_requested 只是提案，不開啟任何執行器。
- origin：舊格式來源追溯，不是授權。
- 不在 manifest 表示實際上線版本、當前健康、成本、部署回執或權限 token。這些應由後續獨立事件與權威儲存表示。

JSON Schema 定義結構，Python 參考驗證器實作本 Schema 使用的有限關鍵字與跨欄位約束，拒絕未知欄位、重複 JSON key、非有限常數及控制字元。不是通用 JSON Schema 引擎。兩層皆須通過才能接受描述；VALID 絕不表示執行授權。

## 舊版橋接
K00 登錄原始 Git blob 雜湊作為遷移門檻，只接受原始兩筆 reference；任何漂移拒絕自動遷移。映射至固定舊版 commit、兩個原始來源目錄，保留身份與標題。預設 none projection、none deployment、none release，無自動更新權。原 registry、來源 JSON、生成器及公開路徑不修改。

## 未閉合
實際來源、檔案及 symlink 檢驗、內容公開審查、目標權限、簽章、發布回執、安全沙箱、持久化資料庫、跨站唯一性與路徑衝突屬後續輪次。公開樣例全部合成或既有公開基線。沒有外部網路調用。
