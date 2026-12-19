[English](./README.md) | **繁體中文**

# 文件

這裡是 GH-Self-Runner 的文件首頁，可以依你要做的事找頁面，或照目錄找。專案是什麼、怎麼試用，見 [repo 的 README](../README.zh-TW.md)。

## 從你要做的事找頁面

| 你要做什麼 | 看哪裡 |
|---|---|
| 把一個 repo 加進共用池，或拿掉 | [`getting-started/onboard-a-repository.zh-TW.md`](./getting-started/onboard-a-repository.zh-TW.md) |
| 從 Mac 部署主機、重跑其中一段、全部移除、處理部署失敗 | [`operations/deploy.zh-TW.md`](./operations/deploy.zh-TW.md) |
| 共用池的日常維運：巡檢、調並行數、升版、換 PAT、回退 | [`operations/runner-pool.zh-TW.md`](./operations/runner-pool.zh-TW.md) |
| 了解共用池怎麼運作、job 為什麼會排隊 | [`concepts/architecture.zh-TW.md`](./concepts/architecture.zh-TW.md) |
| 查 inventory、共用池、觀測元件的變數與預設值，以及機密放在哪裡 | [`./configuration/`](./configuration/) |
| 查網域詞彙、不要用的說法，以及它的英文名稱 | [`concepts/glossary.zh-TW.md`](./concepts/glossary.zh-TW.md) |
| 確認某個元件現在的確切行為 | [`spec/`](./spec/README.zh-TW.md) |
| 查當時為什麼這樣做 | [`adr/`](./adr/README.zh-TW.md) |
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

英文是正本。每一頁旁邊都有繁體中文翻譯，檔名是 `<頁面>.zh-TW.md`；改了其中一種語言，同一支 PR 就要一起改另一種，`make docs-check` 會擋。網域詞彙照[詞彙表](./concepts/glossary.zh-TW.md#中英對照表)的譯名翻。還只有中文、所以英文頁仍連到 `.zh-TW.md` 的頁面列在 [`.i18n-pending`](./.i18n-pending)。PRD 與範本只有英文。
