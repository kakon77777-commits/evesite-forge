# EveSite Forge v2.0 RC — 本地端接續入口

## 已封存的工程證據
- 分支：`feat/esf-k00-lifecycle-foundation`，Draft PR #3（未合併）。
- 精確 CI 驗收版本：`64ff119e1d53dec91a67caac3a13b29ca66da1b5`；[CI 49408702528](https://github.com/kakon77777-commits/evesite-forge/actions/runs/49408702528)。
- K00–K19 共 524 項測試，8/8 合成端到端驗收。參考網站來源回歸已通過。
- 封版文件提交僅更新文件與驗收證據，不更改已驗收程式；不要將後續版本的 CI 成果套用到其他未測程式碼。
- 正式營運：HOLD。真實站群、平台執行器、真實模型接入與 Windows 權限尚未驗收。

## 1. 本地驗收（Windows PowerShell 或其他 shell）
先將可信 Git 工作樹檢出至上面精確已驗收版本，避免在仍會觸發舊版部署的 main 直接修改。使用 Python 3.12，從倉庫根目錄執行：
```powershell
python tests/test_final_acceptance.py
python -m core.acceptance.synthetic
python scripts/benchmark_parallel_previews.py
```
上列命令使用合成資料及私人臨時儲存，不會掃描企業站點或發布。全部通過不等於正式營運授權。全量回歸依照 .github/workflows/validate.yml 執行。

## 2. 私人資產與本地預覽
建立受控、只允許本人/指定服務帳號讀寫的私人目錄，位於 Git 工作樹之外。Windows 必須由操作者確認 ACL；Python 的 POSIX 模式檢查不能替代 Windows ACL。以下路徑請換成實際絕對路徑。先建立資料庫、匯入已人工確認的 K02 清冊，再使用 K17 接收來源和 K07 私人建置。逐份保存精確 digest 與回執；不要直接採用合成範例作為公司清冊。預覽建置的本地權限須另行確認。

| 需求 | 文件 |
|---|---|
| 資產清冊與資料庫 | [K02](../K02/REPORT.md)、[K04](../K04/REPORT.md) |
| 來源包與本地交付 | [K17](../K17/HANDOFF.md) |
| 私人預覽與多站建置 | [K07](../K07/REPORT.md)、[K18](../K18/CONCURRENCY.md) |
| 發布計畫與回滾演練 | [K08](../K08/REPORT.md)、[K09](../K09/LEDGER.md) |
| 健康與資源 | [K10](../K10/MONITOR.md)、[K11](../K11/RESOURCES.md) |
| 人工唯讀控制台 | [K13](../K13/CONSOLE.md) |
| 上游系統交換 | [K14](../K14/EXCHANGE.md) |
| 權限、工具與任務 | [K12](../K12/GOVERNANCE.md)、[K15](../K15/MANAGER.md)、[K16](../K16/TASKS.md) |

控制台的 config-template.json 只含路徑範例；先在私人目錄準備獨立金鑰及實際設定。只於本機 loopback 操作：
```powershell
python -m core.console.server --config "C:\private-esf\console.json" --key-file "C:\private-esf\console.key"
```
依輸出開啟 127.0.0.1 的本機入口。不可公開轉發、放在 Pages、交給 AI 根權限或金鑰。tasks_db 是選填，舊 v1 任務帳本應由可信操作者先完成遷移；控制台不會自行遷移。K14 交換仍使用私人 CLI。

## 3. 真實營運試點（另行授權）
下一階段不是繼續增加版本號，而是選定最小可控試點。先由企業操作者提供確切網站/來源/部署範圍、資料權利與私有目錄，完成獨立核驗。唯讀觀測與私人預覽先於外部寫入。真實模型主機需程序隔離、身份驗證及 K12 授權邊界；正式發布需另建真實 provider 執行器、共用母站打包、部署回執及可驗證回滾。任何未完成項保持 HOLD；不得以 CI、回執聲稱或合成測試代替。詳見 [ACCEPTANCE_MATRIX.json](ACCEPTANCE_MATRIX.json)。

小型靜態批次先採 1 worker，再依實測調整；既有測試不支持「四執行緒必然更快」的結論。K16 任務仍是明確的單步 dispatch，不是已啟動常駐服務。
