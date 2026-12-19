---
status: "accepted"
date: 2026-12-14
outcome: "CI runner 改成自己寫的 listener（用 actions/scaleset，不裝 ARC）管理每個 repo 兩個 repo 層級的 scale set（<repo>-push、<repo>-pr），以每個 scale set 的 capacity 控制先後（push 優先於 PR），排隊需求用 REST 查，runner 是一個 job 一個 Pod 的 ephemeral JIT runner；listener 用 repo admin 建的 fine-grained PAT，放在叢集裡，推翻 ADR-0002 的「叢集不放 PAT」。"
notes: "PAT 要 Administration 寫入與 Actions 讀取，綁在建立者的個人帳號上，人離開或 PAT 到期 CI 就停；listener 沒關 session 就重啟時約 75 秒開不了 session；REST 查排隊會吃 PAT 的 rate limit；同一個 scale set 裡哪個 job 先跑由 GitHub 決定，listener 管不到。"
---
[English](./0003-own-listener-with-two-repo-level-scale-sets.md) | **繁體中文**

# CI runner 改由自己寫的 listener 管理每個 repo 兩個 repo 層級的 scale set，靠 capacity 決定先後，PAT 放進叢集

> 出處：這份 ADR 搬自另一個 private repo，原始情境是那個 repo（一台同時跑著其他正式服務的主機），不是這個 repo。決策與理由照原文保留，只把公司、主機與 repo 名稱換成中性的說法，ADR 編號換成這個 repo 的編號。內文提到的 PRD、issue、報告、檔案路徑與沒有搬過來的 ADR 都在原 repo，這裡不一定存在。這個 repo 的現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Context and Problem Statement

[ADR-0002](0002-ci-runner-as-resident-pods-in-k3s.zh-TW.md) 讓每個 repo 有一組常駐的 runner Pod，叢集裡不放能管理 repo 的憑證。2026-12-10 一個被服務的 repo 的 4 個 PR 排在 1 個 runner 後面，CI 從約 6 分鐘拖到 21 到 26 分鐘，其他 repo 的 runner 卻閒著；常駐 runner 的 job 之間也不隔離。原 repo 的 PRD `2026-12-12-ci-runner-scheduler` 要求三個 repo 共用最多 5 個 runner、main 的 job 先跑、runner 用完就丟。

PRD 原本的設計假設 listener 收到 `JobAvailable` 之後能挑一個 job 再 acquire。2026-12-14 的 spike（未進版控）推翻了這個假設：repo 層級的 scale set 在 capacity 大於 0 時，GitHub 直接把 job 指派給 scale set，不送 `JobAvailable`；capacity 是 0 時什麼都不送，連 session 的統計都看不出有 job 在等。

要決定的是：誰來向 GitHub 要 runner、push 先於 PR 怎麼做得到、排隊需求從哪裡知道，以及叢集裡要不要放能管理 repo runner 的憑證。

## Decision Drivers

* 三個 repo 共用一個全域上限（最多 5 個 runner），不能每個 repo 各自 5 個。
* push 的 job 要先於 PR 的 job 拿到空出的 runner；同一級裡 repo 之間輪流。
* runner 一個 job 一個 Pod，跑完就刪，job 之間不共用 `_work`。
* 不用 org 層級權限、不用 GitHub App：只有 repo admin 的權限（spike 確認 repo admin 的 token 建得起 repo 層級的 scale set）。
* 主機不連 registry，叢集裡的元件越少越好；ARC 的 controller、CRD 與映像都要打包、升版、監控。
* GitHub 在同一個 scale set 內自己決定指派哪個 job，listener 只能控制每個 scale set 的 capacity。

## Considered Options

* 自己寫 listener，每個 repo 兩個 repo 層級的 scale set（`<repo>-push`、`<repo>-pr`），用 capacity 控制先後，排隊需求用 REST 查
* 自己寫 listener，每個 repo 一個 scale set，靠 `JobAvailable` 挑 job 再 acquire（PRD 原本的設計）
* 不用 scale set：每個 job 的 `runs-on` 帶專屬標籤，listener 輪詢排隊的 job，用 `generate-jitconfig` 建只帶那個標籤的 runner（PRD 的退路）
* ARC（Actions Runner Controller），每個 repo 一個 runner scale set
* 維持 ADR-0002 的常駐 StatefulSet，只調 Pod 數

## Decision Outcome

選擇「自己寫 listener，每個 repo 兩個 repo 層級的 scale set，用 capacity 控制先後，排隊需求用 REST 查」，因為它是唯一在 spike 實測的派工行為下，同時做得到全域上限、push 優先、repo 之間輪流，又不用改每個 job 的 `runs-on` 的方案。

* **自己寫 listener，不用 ARC**：跟 GitHub 溝通（建 scale set、message session、long-poll、JIT 設定）用官方的 `actions/scaleset` Go client，listener 只寫名額分配、建刪 Pod 與對帳。ARC 每個 scale set 各算各的上限，做不到跨 repo 的全域 5 個與優先順序。
* **每個 repo 兩個 scale set**：workflow 的 `runs-on` 依 `github.event_name` 選 `<repo>-push` 或 `<repo>-pr`。GitHub 決定同一個 scale set 裡哪個 job 先跑，所以要讓 push 先於 PR，只能把它們放在不同的 scale set，由 listener 決定空位先加給哪一個的 capacity。優先級只有兩級，release 不另列一級：各 repo 的 release 流程不同（2026-12-14 決定）。
* **用 capacity 控制先後**：每個 scale set 的 capacity 是它已經佔用的數量加上 listener 剛分給它的名額；不分名額時 job 就留在 GitHub 排隊。GitHub 指派之後，listener 依 `TotalAssignedJobs` 比現有 runner Pod 多幾個就建幾個 JIT runner Pod。
* **需求用 REST 查**：capacity 是 0 的 scale set 不會告訴 listener 有 job 在等，所以 listener 定期用 REST API 讀各 repo 排隊中的 job，依標籤對到 scale set，再決定名額給誰。
* **ephemeral JIT runner**：每個 Pod 帶一份 JIT 設定，跑完一個 job 就從 GitHub 註銷，listener 刪掉 Pod。
* **PAT 放進叢集**：listener 用 repo admin 建的 fine-grained PAT（只涵蓋三個 repo，Administration 寫入、Actions 讀取），放在只掛給 listener 的 Secret。這推翻 ADR-0002「叢集裡不放 PAT 或 GitHub App 私鑰」：沒有能管理 runner 的憑證，就沒辦法每個 job 註冊一個新的 runner。

沿用 ADR-0002 的決定：runner 只跑 CI、不放 secret、repo 層級、repo 改成 public 前先移除、公網 DNS、runner 映像自己建進 bundle、runner Pod 的隔離設定。

不再成立的 ADR-0002 決定：每個 repo 一組常駐 StatefulSet 與 PVC、一次性註冊 token、叢集裡不放 PAT、每天重啟的 CronJob（已在原 repo 的 #70 拿掉）。

### Consequences

* 好處：三個 repo 共用最多 5 個 runner，忙的 repo 用得到其他 repo 閒著的容量；加一個 repo 只加兩個 scale set 與 PAT 的範圍，不改 ResourceQuota。
* 好處：push 的 job 在下一個空位先拿到 runner；runner 一個 job 一個 Pod，job 之間不共用工作目錄與 runner 憑證。
* 代價：叢集裡有一份 fine-grained PAT，能在三個 repo 註冊與刪除 runner、讀 Actions 的資料。拿到它的人能把自己的機器註冊成 runner 接走 CI 的 job。listener 能建 Pod，所以要用 admission 鎖住它建的 Pod，不能掛到這個 Secret。
* 代價：PAT 綁在建立者的個人帳號上。那個人離開、失去 repo admin，或 PAT 到期時，listener 開不了 session、發不了 JIT 設定，CI 一直排隊。誰建、到期日多久、誰換新要另外定。
* 代價：listener 沒關 session 就結束（OOM kill、節點重開）時，重啟後約 75 秒開不了 session（409 `RunnerScaleSetSessionConflictException`），要退避重試，這段時間新的 job 會多排隊。
* 代價：REST 查排隊會用掉 PAT 的 rate limit（fine-grained PAT 每小時 5000 次）。每輪要先列排隊與執行中的 run，再逐一列 run 的 job，三個 repo 一起忙時次數會跟著 run 數變多；查詢的間隔要跟 rate limit 一起訂，查不到時名額照舊、不會多開。
* 代價：同一個 scale set 裡哪個 job 先跑由 GitHub 決定，listener 管不到；同一個 repo 兩個 PR 誰先跑、多個 job 同時排隊時的指派順序，spike 沒量到。
* 代價：每個 repo 的 workflow 都要改 `runs-on` 的寫法，事件與 scale set 的對應寫在各 repo 的 workflow 裡，改錯不會報錯，只是 job 進到另一級。

### Confirmation

* `ci-scheduler/` 的單元測試鎖住名額分配：全域上限、push 先於 PR、同級 repo 輪流、PR 的最長等待、409 的退避重試。
* `tests/` 的模板測試鎖住 listener 的 RBAC、admission 規則、NetworkPolicy 與 PAT 的 Secret 只掛給 listener。
* 預發 VM 上照 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)「驗證到哪裡」一節的清單實測：三個 repo 同時丟 PR 再推一個 push，push 的 job 先開始；listener 被 kill 後恢復。

## Pros and Cons of the Options

### 每個 repo 兩個 scale set，capacity 控制先後，REST 查需求

* 好處：符合 spike 實測的派工行為，不需要 `JobAvailable` 與 acquire。
* 好處：workflow 只改一行 `runs-on`，不用為每個 job 組專屬標籤。
* 壞處：同一個 scale set 裡的先後交給 GitHub；優先級的數量就是每個 repo 的 scale set 數，要加一級就要多一個 scale set 與 workflow 的改動。
* 壞處：需求靠 REST 輪詢，有延遲（每輪的間隔）也有 rate limit。

### 每個 repo 一個 scale set，靠 `JobAvailable` 挑 job 再 acquire

* 好處：listener 能逐個 job 挑，優先級可以任意分。
* 壞處：spike 實測 repo 層級的 scale set 根本不送 `JobAvailable`，這個設計做不出來。

### 專屬標籤加 `generate-jitconfig`（PRD 的退路）

* 好處：listener 確實能逐個 job 指定 runner，不依賴 scale set 的派工協定。
* 壞處：三個 repo 每個 job 的 `runs-on` 都要組一個由 job key、`run_id`、`run_attempt` 與 matrix 值構成的標籤，`github.job` 在 `runs-on` 求值時拿不到，寫錯會讓多個 job 撞同一個標籤；rerun、matrix、同名 job 都要另外驗。
* 壞處：每個 job 一個標籤，GitHub 上會留下大量只用一次的 runner 與標籤，取消時要 listener 自己清。

### ARC

* 好處：官方維護，每個 job 一個新 Pod，依排隊自動擴縮。
* 壞處：每個 scale set 各自算上限，做不到三個 repo 共用 5 個，也沒有跨 scale set 的優先順序。
* 壞處：同樣要在叢集裡放 PAT 或 GitHub App 私鑰，還多一個 controller、CRD 與映像要打包與升版。

### 維持常駐 StatefulSet

* 好處：叢集裡不放能管理 repo 的憑證。
* 壞處：每個 repo 的 Pod 數寫死，不共用；job 之間不隔離；加 repo 或加 Pod 都要重調 quota。2026-12-10 的排隊事件就是這個形狀造成的。

## More Information

* 被取代的決策：[ADR-0002](0002-ci-runner-as-resident-pods-in-k3s.zh-TW.md)
* spike 報告：`../reports/2026-12-14-scaleset-repo-level-spike/README.md`（未進版控）
* 研究報告：`../reports/2026-12-12-ci-runner-scheduling-research/README.md`（未進版控）
* PRD：原 repo 的 `2026-12-12-ci-runner-scheduler`（沒有搬過來）
* 規格：[`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
