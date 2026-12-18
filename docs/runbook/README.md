# Runbook

`docs/runbook/` 放要照著一步步做的步驟書：部署、發版、查某類故障、出事時怎麼止血。讀者可能在壓力下照著做，所以每一步都要能判斷成功或失敗。

## 從你要做的事找文件

| 你要做什麼 | 看哪份、哪一節 |
| --- | --- |

## 一覽

| 文件 | 什麼時候用 |
|---|---|

## 寫新的 runbook

寫法見 `runbook` skill，骨架在 `.rulesync/skills/runbook/template.md`。檔名 `runbook-<主題>.md`；給外部讀者（客戶、值班人員）的版本加 `.client` 後綴，例如 `runbook-<主題>.client.md`。

讀完要建立某種能力的角色指南放 [`../guide/`](../guide/)，不放這裡。
