# K03 — Read-only Website Discovery v1

## 使用
```sh
python -m core.discovery.engine import-github examples/discovery/synthetic-github-capture.json --registry examples/registry/synthetic-registry.json
python -m core.discovery.engine import-urls examples/discovery/synthetic-url-intake.json --registry examples/registry/synthetic-registry.json
python tests/test_discovery_engine.py
```

真實 GitHub 掃描：複製 synthetic-scope.json 至受控私人位置，填寫明確授權的 owner 或 repository 清單後執行 `python -m core.discovery.engine scan-github /private/scope.json`。預設匿名，只讀 GitHub.com API；選擇 `--authenticated` 才從環境讀取 GITHUB_TOKEN，使用具必要 read-only metadata/Pages 權限的最小憑證，禁止使用全域管理 token。真實掃描輸出可能含私人 repository、網址或關聯；保存在受控外部資料夾，不進公開 Git、Pages 或 CI。範例全部合成，不向它們發出網路請求。

## Scope
exact 模式僅接受明確 repository；owner 模式須明確 owner 及 organization/user 類型。每次至多 500 repository、20 頁、每頁 100 筆；可調低上限。Pages 設定讀取須顯式 pages_details=true 且 API 宣告 has_pages=true。每個 repo 最多讀一次 Pages 設定；403/404 等不可讀為 unavailable，不是無網站。固定 https://api.github.com，GET only，拒絕重導、環境代理與任意路徑；不 fetch homepage、DNS、網站內容、不 clone。讀取失敗停止該 listing/exact 階段，不重試。無 API rate-limit 恢復、認證連接測試或持續排程。使用者或組織列舉只涵蓋 API 回傳的可見範圍；不是完整企業清冊。exact-complete / listing-exhausted / capped / partial 僅描述該次範圍的讀取。掃描時間是批次完成記錄時間，不是每筆精確觀測時間。

## Evidence / Candidate
Capture 可以離線匯入最小 GitHub metadata（id、full_name、visibility、has_pages、homepage）與 Pages 設定結果；不信任額外欄位，不輸出原始 API response。scope 驗證拒絕越界、名稱與 ID 衝突；同一 id 的相同投影去重，衝突則拒絕整份 capture。homepage 與 html_url 只保留 K02 接受的標準化網址，無法表示的網址僅標記 unsupported，不回顯可能含秘密的原文。Pages flag 不推測 github.io URL。證據 ID 是確定性 SHA-256（標準化 JSON 的內容指紋）；不構成簽章或不可竄改歷史帳本。imported-claim 與 github-api-read 的來源區分；匯入聲稱未經驗證。

每個有訊號的 GitHub repository 產生一個候選群組（非一個已確認網站），穩定 ID 為 GitHub repository ID。可能有零至多個候選網址。一倉多站仍需後續路由與來源解析，不能把候選群組數當網站數。registry 的來源 repo 或精確 endpoint 匹配僅提供可能的 site_id；同 URL 被不同 repo 聲稱則標記衝突，永不自動合併或寫入 Registry。手動 URL intake 必須明確列出允許 hostname，無 wildcard 或子網域擴張；同一正規化網址去重。兩個 intake 的報告各自獨立，跨批次持久化去重由 K04 負責。

## Safety / limitations
報告永遠保留 needs-review，verified_live_sites/verified_ownership=null，grants_management_or_release_authority=false。沒有網站健康測試、域名所有權或公開內容授權判定；沒有任何寫入 GitHub 或部署能力。ASCII URL 限制沿用 K02。無自動啟用、網站身份分配、人工裁決持久化或自主任務。K04 接受經驗證的候選與獨立審核記錄；K10 才設計受限網站健康探測。
