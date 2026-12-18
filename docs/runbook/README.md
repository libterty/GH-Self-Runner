# Runbook

`docs/runbook/` 放要照著一步步做的步驟書：部署、發版、查某類故障、出事時怎麼止血。讀者可能在壓力下照著做，所以每一步都要能判斷成功或失敗。

## 從你要做的事找文件

| 你要做什麼 | 看哪份、哪一節 |
| --- | --- |
| 第一次部署一台主機，或合併後把新版部署上去 | [`runbook-deploy.md`](./runbook-deploy.md)〈先看這裡〉 |
| 部署停下來或結果不對 | [`runbook-deploy.md`](./runbook-deploy.md)〈常見故障〉 |
| 把整台主機上這個 repo 裝的東西拿掉 | [`runbook-deploy.md`](./runbook-deploy.md)〈移除〉 |
| 共用池的 listener 起不來、PAT 失效，或主機要停機 | [`runbook-ci-runner.md`](./runbook-ci-runner.md)〈回退到 GitHub-hosted〉，再看〈常見故障〉 |
| CI 排隊比平常久、共用池的告警響了 | [`runbook-ci-runner.md`](./runbook-ci-runner.md)〈常見故障〉 |
| 巡檢共用池 | [`runbook-ci-runner.md`](./runbook-ci-runner.md)〈確認健康〉 |
| 換共用池的 GitHub PAT | [`runbook-ci-runner.md`](./runbook-ci-runner.md)〈換 token〉 |
| 讓另一個 repo 的 CI 跑在共用池，或拿掉 | [`runbook-ci-runner-add-repo.md`](./runbook-ci-runner-add-repo.md) |
| 在 main 打 tag 發版 | [`runbook-release.md`](./runbook-release.md) |
| 一個功能拆成幾支疊著的 PR | [`runbook-stacked-prs.md`](./runbook-stacked-prs.md) |

## 一覽

| 文件 | 什麼時候用 |
|---|---|
| [`runbook-deploy.md`](./runbook-deploy.md) | 從 Mac 部署主機（目前只有 `local`）：打包、存 PAT、dry-run、部署、確認、Memory QoS、移除、換環境、常見故障（共用池本身的操作在下一列） |
| [`runbook-ci-runner.md`](./runbook-ci-runner.md) | 共用池：準備 PAT、存進加密檔與更換、部署與升版、確認健康、調整並行數、隔離的自我檢查、回退、全部移除、常見故障 |
| [`runbook-ci-runner-add-repo.md`](./runbook-ci-runner-add-repo.md) | 把一個 repo 加進共用池或拿掉：前提檢查、repo 清單與告警、PAT 的範圍、部署、複製 `examples/consumer-workflows/` 的範本、切換與回退 |
| [`runbook-release.md`](./runbook-release.md) | 在 main 打 tag 發版、退版 |
| [`runbook-stacked-prs.md`](./runbook-stacked-prs.md) | 一個功能拆成幾支互相疊著的 PR |

## 寫新的 runbook

寫法見 `runbook` skill，骨架在 `.rulesync/skills/runbook/template.md`。檔名 `runbook-<主題>.md`；給外部讀者（客戶、值班人員）的版本加 `.client` 後綴，例如 `runbook-<主題>.client.md`。

讀完要建立某種能力的角色指南放 [`../guide/`](../guide/)，不放這裡。
