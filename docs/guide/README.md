# Guide

`docs/guide/` 放**某個角色讀完建立能力**的指南，例如新人上手、後端開發、資料科學、可觀察性。跟 [`../runbook/`](../runbook/) 的差別：runbook 是出事或要做某件事時照著跑，guide 是平常讀、讀完知道這塊怎麼運作與怎麼動手。

寫法見 `runbook` skill（同一套文字規則），檔名 `guide-<角色或主題>.md`。一份指南只寫一個角色的部分，不要把另一個角色的步驟套進來。

## 一覽

| 文件 | 給誰 |
|---|---|
| [`guide-issues-and-labels.md`](./guide-issues-and-labels.md) | 開 issue、整理 issue 的人：用哪個範本、每一欄寫到什麼程度、該掛哪個 label |
| [`guide-ci-runner-architecture.md`](./guide-ci-runner-architecture.md) | 要改 workflow、加 repo，或 CI 卡住時想知道發生什麼事的工程師：job 跑在哪、名額怎麼分、為什麼會排隊、出事時去哪看 |
