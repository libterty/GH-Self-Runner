---
status: "accepted"
date: 2026-12-21
outcome: "拿掉探測的 workflow dispatch：共用池的任何元件都不在被服務的 repo 建立、取消、重跑或刪除 workflow run；共用池的健康只看 listener 的事件（poll_ok、job_start_overdue、pod_retries_exhausted、demand_read_failed）與對帳的 reconcile_cycle；排隊時間的對帳維持獨立、唯讀的 CronJob ci-reconcile，它的 PAT 只有 Actions 讀取與 Metadata 讀取。"
notes: "沒有真實 job 的被服務 repo 沒有端到端的訊號：共用池還能 poll GitHub、卻跑不了 job 時，要到下一個真實 job 被指派後 10 到 25 分鐘才會發現；「沒有任何 PAT 有 Actions 寫入」要靠管理者自己縮減原本探測的 PAT，沒有東西檢查；門檻都是暫定，對帳 240 秒的期限也還沒量過。"
---
[English](./0006-pool-health-without-synthetic-jobs.md) | **繁體中文**

# 共用池的健康只從共用池這一側取得，不在被服務的 repo 跑合成 job

## Context and Problem Statement

CronJob `ci-probe` 每 5 分鐘對每個被服務的 repo 用 `workflow_dispatch` 觸發 `ci-probe.yml`，確認 runner 能接 job，同一個 Pod 接著對帳真實 job 的排隊時間。最近有真實 job 的 repo 會略過、成功的探測 run 會刪掉，雜訊少了一些，但閒著的 repo 還是每 5 分鐘多一個不是自己觸發的 run，失敗的探測 run 留在它的 Actions 紀錄裡；每個被服務的 repo 都得放一份 `ci-probe.yml`；探測的 PAT 在每個被服務的 repo 都有 Actions 寫入，限制它只碰探測 run 的只有探測程式。被服務 repo 的擁有者不接受一個會在他們 repo 建立 run 的排程工作（[issue #66](https://github.com/libterty/GH-Self-Runner/issues/66)）。

要決定的事：不准在被服務的 repo 建立任何 run 之後，共用池的健康怎麼觀察，真實 job 的排隊時間怎麼繼續回報。

## Decision Drivers

* 共用池的任何元件都不能在被服務的 repo 建立、取消、重跑或刪除 workflow run，頻率再低也不行；共用池需要的 PAT 都不能有 Actions 寫入，讓寫入被 GitHub 的權限擋下，不只靠我們的程式。
* 排隊時間的回報（`job_queue_time`、`job_cancelled_before_start`、`reconcile_gap`）維持 5 分鐘的週期、原本的欄位與對齊時鐘的窗口，`ci-runner-queue-slo` 也要繼續能用。
* 每條建在探測事件上的告警，不是換掉就是拿掉並寫明理由。
* 2026-12-20 在 `local` 看到的 listener 中斷會自己恢復（兩段各約 10 分鐘內重啟 9 次，DNS 逾時），告警不能因此響；共用池一直壞著時仍然要抓到。
* PAT 加密檔與相關工具不需要遷移。

## Considered Options

* 繼續在被服務的 repo 跑合成 job，但降低頻率，或只在 repo 閒著時跑
* 由管理者擁有一個由共用池服務的 canary repo，改探測它，不探測被服務的 repo
* 發一份沒有 job 的 JIT runner 設定當 canary
* 只看共用池這一側的訊號：listener 的事件加上唯讀的對帳

## Decision Outcome

選擇「只看共用池這一側的訊號」，因為只有這個選項不在任何 repo 建立東西，PAT 也才能拿掉 Actions 寫入。

* **對帳維持 CronJob，改成唯讀**：CronJob、ServiceAccount 與 container 是 `ci-reconcile` / `reconcile`，binary `/reconcile`，Secret `ci-reconcile-pat`，NetworkPolicy `ci-reconcile-egress`，`activeDeadlineSeconds: 240`。它只對 run 與 job 送 `GET`；scheduler 的非測試程式碼出現寫入端點，或 `internal/ghrest` 用了其他 HTTP method，就有一個 Go 測試失敗。每次執行不留狀態，對齊時鐘的窗口跟原本完全一樣。把對帳併進 listener 的做法不採用：listener 每重啟一次就會漏掉窗口，對帳也會變成用 listener 那把有 Administration 寫入的 PAT。
* **憑證沿用探測的名字**：加密檔的 `probe` 鍵、`CI_PROBE_PAT`、`github_runner_probe_pat` 與 `make ci-pat-store FOR=probe` 都不改，部署把那個值複製進 `ci-reconcile-pat`。只改 PAT 的權限，縮成 Actions: Read-only 與 Metadata: Read-only，所以加密檔與工具都不用遷移。
* **五條看 listener 與對帳事件的健康規則**：「Listener is not polling」（每個 scale set 20 分鐘內沒有 `poll_ok`）、「Runner Pods keep failing」（`pod_retries_exhausted`）、「Runner cannot pick up jobs」（`job_start_overdue`）、「Listener cannot read the queue」（每個 repo 20 分鐘內讀佇列有四分之三失敗，預設間隔下是 60 筆 `demand_read_failed`）與「Reconcile is not running」（20 分鐘內沒有 `reconcile_cycle`）。其中三種事件是新的：`poll_ok`，因為健康而閒著的 listener 原本不會定期印任何東西；`job_start_overdue`，listener 對指派 10 分鐘還沒開始也沒結束的 job 印出；以及 `reconcile_cycle`。門檻都是暫定。
* **「指派了卻沒有 runner 接」在 listener 裡面判斷**（`job_start_overdue`），不另做 `assignment_reclaimed` 事件，也不做看佇列進度的停滯偵測：每個 scale set 改動小，不需要在 LogQL 做 join；GitHub 重新排隊的指派，`JobCompleted` 會帶什麼也還沒驗證過。
* **不發告警的 listener 事件**：重啟次數（`listener_start`）不採用，因為抓得到 crash loop 的門檻，也會在 2026-12-20 那種短暫中斷時響；持續的 crash loop 本來就會觸發「Listener is not polling」。`reconciled` 每次啟動只印一次，不是定期印。持續的 `session_conflict_retry` 與 `poll_failed` 會讓 poll 停下，觸發規則 1。`slot_granted` 沒辦法在 LogQL 跟 `job_started` join。`reconcile_gap` 是資料缺漏，不是共用池故障。`pod_create_failed` 已經算進 `pod_retries_exhausted`，不然就是 quota 拒絕。這些都留在 dashboard 上。
* **舊規則的 uid 放進 `deleteRules`**：`ci-runner-probe-failing` 與 `ci-runner-probe-cycle-missing` 不挪作新用途，新規則用新的 uid。規則離開檔案時 Grafana 不會刪掉已經 provision 的規則，不放 `deleteRules` 的話，名稱帶探測的規則會一直留著。
* **不做功能開關**：有開關就代表能寫入的 dispatch 路徑還能部署，而這次要拿掉的正是它。以 v0.4.0 發版，標成 Breaking。

### Consequences

* Good: 被服務 repo 的 Actions 紀錄裡沒有任何來自共用池的東西，被服務的 repo 不再需要 `ci-probe.yml`；對帳的 PAT 縮減後，它送的任何寫入都會被 GitHub 拒絕。
* Good: listener 沒辦法 poll，或它的 PAT 在某個 repo 失去 Actions 讀取時，20 分鐘內就會告警，閒著時也一樣；後者以前完全不會告警。
* Good: 對帳不再排在探測後面，探測那一輪超過 5 分鐘時 `concurrencyPolicy: Forbid` 跳過窗口的問題也就沒了；閒著的 repo 不再花 runner 時間與 API 呼叫。
* Bad: **沒有真實 job 的被服務 repo 沒有端到端的訊號。** 共用池還能 poll GitHub、卻跑不了 job（runner 映像壞了、JIT 失敗、runner 連不到 GitHub）時，要到下一個真實 job 被指派後 10 到 25 分鐘才會發現；閒著的 repo 在 GitHub 那邊的指派出問題，則完全偵測不到。
* Bad: 管理者升級時沒有縮減原本的 PAT，`ci-reconcile-pat` 裡就還是一把有 Actions 寫入的 token，部署不會發現；這時目標就只能靠大家照升級說明做。
* Bad: 240 秒的期限沒有量過只跑對帳要多久，五條規則的門檻也是暫定，要在正式主機上跑兩週後重新檢討。
* Bad: 升級前的排隊時間資料在 `container="probe"` 底下，面板不再顯示。

### Confirmation

Go 的防護測試在加回 `Dispatch` 的 `ci-scheduler/` 副本上會失敗；對帳在 HTTP 測試伺服器上收到任何非 `GET` 請求就失敗；controller 測試鎖住 `poll_ok` 與 `job_start_overdue`；`tests/test_ci_runner_alerts.py` 預期剛好八個 uid 與兩筆 `deleteRules`。升級後在 `local` 檢查 [PRD](../prd/__ARCHIVED__/2026-12-21-remove-probe-dispatch.md) 的驗收條件：四個舊探測物件都不在，用只有兩項讀取權限的 PAT 時 `reconcile_cycle` 回報 `gaps: 0`，listener 縮到 0 個 25 分鐘時「Listener is not polling」會響、10 分鐘則不響。現在的行為寫在 [`ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md#排隊時間的對帳) 與 [`observability.zh-TW.md`](../spec/observability.zh-TW.md#ci-的告警與-dashboard)。

## Pros and Cons of the Options

### 繼續跑合成 job，降低頻率或只在閒著時跑

* Good: 閒著的 repo 仍有端到端的訊號。
* Bad: 還是會建立 repo 自己沒觸發的 run，頻率再低，被服務 repo 的擁有者都不接受。
* Bad: PAT 仍要有 Actions 寫入，每個被服務的 repo 也仍要放 `ci-probe.yml`。

### 管理者擁有的 canary repo

* Good: 不在被服務的 repo 建立任何東西；一個 repo 就能給整個共用池端到端的訊號。
* Bad: 仍然是共用池上的合成 job，會佔真實 job 的名額，而且要一把在 canary repo 有 Actions 寫入的 PAT。
* Bad: 多一個要負責、要維持 private、要接進來的 repo，而且看不出只發生在某個被服務 repo 的問題。

### 沒有 job 的 JIT runner 設定

* Good: 不用 workflow run 就能走過 JIT 與 runner 啟動。
* Bad: 這個 runner 會以離線狀態出現在被服務 repo 的 runner 清單裡，等於共用池又在被服務的 repo 留下東西。
* Bad: 證明不了 GitHub 會把 job 指派給 scale set，也證明不了 runner 跑得了 job。

### 只看共用池這一側的訊號（選這個）

* Good: 見上面的 Consequences。
* Bad: 所有 repo 都閒著時沒有端到端的訊號；要多維護三種新的 listener 與對帳事件，以及五條規則。

## More Information

* PRD：[`2026-12-21-remove-probe-dispatch.md`](../prd/__ARCHIVED__/2026-12-21-remove-probe-dispatch.md)，含健康告警表與取捨表。
* [ADR-0005](0005-grafana-sidecars-owned-by-the-runner-role.zh-TW.md) 說明告警規則怎麼進 Grafana、怎麼移除；裡面提到的五條規則與「Probe is not running」是當時的紀錄。
