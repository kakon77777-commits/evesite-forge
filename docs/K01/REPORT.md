# K01 — 工程紀錄

- K00 PR #3 commit 36ea1873eb7244078e330125ff699caa703e537a 的 Validate CI 已完成 success；[Run 49372281694](https://github.com/kakon77777-commits/evesite-forge/actions/runs/49372281694) 的 K00 legacy compatibility 步驟亦成功。
- 新增 Site Manifest v1 JSON Schema、stdlib 參考驗證器、CLI、合成正反例與 K00 精確快照的無副作用遷移。
- 24 個 unittest case 覆蓋結構、未知欄位、固定來源、路徑、分類、發布意圖、預設拒絕、JSON 解析、舊格式橋接及 CLI。CI 新增 K01 步驟；本輪提交時尚未取得新 commit 執行結果，不能預稱通過。
- 原生成器、參考網站、既有登錄及部署 workflow 未修改；Draft PR 不合併。公開倉庫不存私人清冊。
- 下一輪 K02：資產登錄與分類。建立 site identity、aliases、endpoint/domain/deployment/source 分離的資料模型及統計規則，不將 K01 manifest 宣告當作營運事實。
