[English](./README.md) | **繁體中文**

# 文件

這裡是 GH-Self-Runner 的文件首頁，可以依你要做的事找頁面，或照目錄找。專案是什麼、怎麼試用，見 [repo 的 README](../README.zh-TW.md)。

## 從你要做的事找頁面

| 你要做什麼 | 看哪裡 |
|---|---|
| 確認主機、被服務的 repo 與 Mac 要準備什麼 | [`getting-started/requirements.zh-TW.md`](./getting-started/requirements.zh-TW.md) |
| 第一次部署 `local` 環境 | [`getting-started/quick-start.zh-TW.md`](./getting-started/quick-start.zh-TW.md) |
| 把一個 repo 加進共用池，或拿掉 | [`getting-started/onboard-a-repository.zh-TW.md`](./getting-started/onboard-a-repository.zh-TW.md) |
| 在 `local` 加一個 repo 要跑的指令，照順序 | [`getting-started/onboard-a-repository-checklist.zh-TW.md`](./getting-started/onboard-a-repository-checklist.zh-TW.md) |
| 從 Mac 重新部署主機、重跑其中一段、全部移除 | [`operations/deploy.zh-TW.md`](./operations/deploy.zh-TW.md) |
| 共用池的日常維運：巡檢、調並行數、升版、換 PAT、回退 | [`operations/runner-pool.zh-TW.md`](./operations/runner-pool.zh-TW.md) |
| 部署停下來、共用池不正常，或告警響了 | [`operations/troubleshooting.zh-TW.md`](./operations/troubleshooting.zh-TW.md) |
| 了解共用池怎麼運作、job 為什麼會排隊 | [`concepts/architecture.zh-TW.md`](./concepts/architecture.zh-TW.md) |
| 查 inventory 與主機的設定 | [`configuration/inventory.zh-TW.md`](./configuration/inventory.zh-TW.md) |
| 查共用池的設定：repo、並行數、Pod 資源、映像 | [`configuration/runner-pool.zh-TW.md`](./configuration/runner-pool.zh-TW.md) |
| 查觀測元件的設定：Loki、Grafana、Alloy | [`configuration/observability.zh-TW.md`](./configuration/observability.zh-TW.md) |
| 查每個機密放在哪裡、怎麼送到主機 | [`configuration/secrets.zh-TW.md`](./configuration/secrets.zh-TW.md) |
| 查網域詞彙、不要用的說法，以及它的英文名稱 | [`concepts/glossary.zh-TW.md`](./concepts/glossary.zh-TW.md) |
| 確認某個元件現在的確切行為 | [`spec/`](./spec/README.zh-TW.md) |
| 查當時為什麼這樣做 | [`adr/`](./adr/README.zh-TW.md) |
| 了解怎麼參與貢獻：提問、issue、PR | [`CONTRIBUTING.zh-TW.md`](../CONTRIBUTING.zh-TW.md) |
| 準備開發環境、跑測試與檢查 | [`contributing/development.zh-TW.md`](./contributing/development.zh-TW.md) |
| 寫或翻譯文件 | [`contributing/documentation.zh-TW.md`](./contributing/documentation.zh-TW.md) |
| 開 issue、選 label | [`contributing/issues-and-labels.zh-TW.md`](./contributing/issues-and-labels.zh-TW.md) |
| 發版 | [`contributing/release.zh-TW.md`](./contributing/release.zh-TW.md) |
| 把一個功能拆成幾支疊著的 PR | [`contributing/stacked-prs.zh-TW.md`](./contributing/stacked-prs.zh-TW.md) |

## 目錄

| 目錄 | 放什麼 |
|---|---|
| [`getting-started/`](./getting-started/) | 第一次上手的步驟 |
| [`concepts/`](./concepts/) | 架構與詞彙 |
| [`configuration/`](./configuration/) | 變數與預設值、機密 |
| [`operations/`](./operations/README.zh-TW.md) | 部署與維運的步驟、故障排除 |
| [`spec/`](./spec/README.zh-TW.md) | 系統現在怎麼運作（真相來源） |
| [`adr/`](./adr/README.zh-TW.md) | 當時為什麼這樣決定 |
| [`prd/`](./prd/README.zh-TW.md) | 一次變更要做什麼、怎樣算完成 |
| [`contributing/`](./contributing/) | 開發、發版與協作慣例 |
| [`images/`](./images/) | 文件用的圖（兩種語言共用） |

## 語言

英文是正本。每一頁旁邊都有繁體中文翻譯，檔名是 `<頁面>.zh-TW.md`；改了其中一種語言，同一支 PR 就要一起改另一種，`make docs-check` 會擋。網域詞彙照[詞彙表](./concepts/glossary.zh-TW.md#中英對照表)的譯名翻。PRD 與範本只有英文。
