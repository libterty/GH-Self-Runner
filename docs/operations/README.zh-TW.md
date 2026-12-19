[English](./README.md) | **繁體中文**

# 維運

`docs/operations/` 放要照著一步步做的步驟書：部署、共用池的操作，以及查出故障與修好它。讀者可能在壓力下照著做，所以每一步都寫了怎麼判斷成功或失敗。

## 從你要做的事找文件

| 你要做什麼 | 看哪份、哪一節 |
| --- | --- |
| 第一次部署一台主機 | [快速上手](../getting-started/quick-start.zh-TW.md) |
| 合併之後把新版部署上去 | [`deploy.zh-TW.md`](deploy.zh-TW.md#合併後重新部署) |
| 只重跑 k3s、觀測元件或共用池 | [`deploy.zh-TW.md`](deploy.zh-TW.md#只重跑其中一段) |
| 把這個 repo 在主機上裝的東西拿掉 | [`deploy.zh-TW.md`](deploy.zh-TW.md#移除) |
| 部署停下來或結果不對 | [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) |
| 共用池的 listener 起不來、PAT 失效，或主機要停機 | 先看 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#回退到-github-hosted)，再看 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) |
| CI 排隊比平常久，或共用池的告警響了 | [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) |
| 巡檢共用池 | [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#確認健康) |
| 換共用池的 GitHub PAT | [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#換-pat) |
| 讓另一個 repo 的 CI 跑在共用池，或拿掉 | [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) |
| 在 main 打 tag 發版 | [`../contributing/release.zh-TW.md`](../contributing/release.zh-TW.md) |
| 一個功能拆成幾支疊著的 PR | [`../contributing/stacked-prs.zh-TW.md`](../contributing/stacked-prs.zh-TW.md) |

## 一覽

| 文件 | 什麼時候用 |
| --- | --- |
| [`deploy.zh-TW.md`](deploy.zh-TW.md) | 從 Mac 部署主機（目前只有 `local`）：合併後重新部署、只重跑其中一段、確認已生效、Memory QoS、移除、換環境 |
| [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md) | 共用池：部署與升版、確認健康、調整並行數、存與換 PAT、隔離的自我檢查、回退、全部移除 |
| [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md) | 部署與共用池的症狀、原因與修法，以及什麼時候要停下來 |

## 寫新的步驟書

寫法見 `runbook` skill，骨架在 `.rulesync/skills/runbook/template.md`。部署與維運的步驟書放這個目錄，第一次上手的放 [`../getting-started/`](../getting-started/)，開發與協作慣例放 [`../contributing/`](../contributing/)。

讀完要建立某種理解的概念說明放 [`../concepts/`](../concepts/)，不放這裡。
