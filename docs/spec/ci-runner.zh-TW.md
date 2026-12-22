[English](./ci-runner.md) | **繁體中文**

# CI 的 self-hosted runner 共用池

這份文件負責共用池本身：k3s 裡 namespace `ci-runners` 的 listener、依需求建出來的 runner Pod 與對帳 CronJob。內容包括部署、job 怎麼排程與佔用名額、權限、隔離、伸縮、升版、回退與移除；被服務的 repo 怎麼在共用池與 GitHub-hosted runner 之間切換；listener 與探測的 PAT 怎麼加密放在管理者的 Mac、怎麼交給部署。目前服務的 repo 只有一個 private 的驗證 repo，部署過的環境只有 `local`。repo 也內建範例環境 `server`，還沒部署過（[合法的環境](k3s-host.zh-TW.md#怎樣算合法的環境)）。共用池的任何元件都不會在被服務的 repo 建立、取消、重跑或刪除 workflow run。

主機、k3s、kubelet 的 Memory QoS、打包與 airgap 匯入映像見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md)。Alloy、Loki、Grafana，以及 CI 的告警規則與 dashboard（由 `github_runner` role 部署與移除）見 [`observability.zh-TW.md`](observability.zh-TW.md#ci-的告警與-dashboard)，以及 [CI 內容怎麼部署與移除](observability.zh-TW.md#ci-內容的部署與移除)。操作步驟見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md) 與 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)；設計的理由見 [`../adr/`](../adr/README.zh-TW.md)。給被服務的 repo 用的 workflow 範本在 [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.zh-TW.md)。

## 概觀

被服務的 repo 用一個 repo variable `CI_SELF_HOSTED` 決定要不要用共用池。打開之後，它的 job 會指定 listener 在 GitHub 上替它註冊的兩個 runner scale set 之一：一個給 `push` 與 `workflow_dispatch`，一個給其他事件。listener 是單一個 Deployment，跟每個 scale set 都開著 session，用 GitHub 的 REST API 讀排隊狀況，決定下一個空名額給哪個 scale set：push 先於 pull request，等太久的 pull request 會被提前，每個 repo 另有上限。GitHub 指派 job 之後，listener 用固定的範本建一個只跑一個 job 的 runner Pod，job 結束就刪掉。名額上限跟著節點使用率，在最小值與硬上限之間調整。

runner Pod 以非 root 執行、沒有任何 capability、沒有 Kubernetes 憑證，連不到叢集、主機與區網；admission 規則鎖住 listener 能建的 Pod 範本。對帳 CronJob `ci-reconcile` 每 5 分鐘用唯讀的 GitHub 請求，回報共用池上真實 job 的排隊時間。沒有東西會在被服務的 repo 跑合成 job，共用池的健康告警只看 listener 與對帳的事件。所有數字都以 JSON 事件印到 stdout，Grafana 從 Loki 讀取。

## 名詞

| 名詞 | 意思 |
|---|---|
| 被服務的 repo | 把 CI 跑在共用池上的 repo，列在 repo 清單裡。一定要是 private。目前只有一個驗證 repo，名稱不寫進這個 repo。 |
| scale set | 在 GitHub 上註冊的一組 repo 層級的 runner（runner scale set），名稱同時是 workflow `runs-on` 用的唯一標籤。每個 repo 兩個：`<repo>-push` 與 `<repo>-pr`，例如 `example-repo-push`、`example-repo-pr`。不用 org 層級權限。 |
| listener | `ci-runners` 裡的 Deployment `ci-listener`（1 個副本），程式在 `ci-scheduler/cmd/listener`。用 GitHub 官方的 `actions/scaleset` Go client 連著每個 scale set，用 REST 查排隊中的 job，決定空出的名額給哪個 scale set，建立與刪除 runner Pod。 |
| runner | 只接一個 job 的 runner Pod（JIT runner）。GitHub 把 job 指派給某個 scale set 之後，listener 向那個 scale set 要一份 JIT 設定建 Pod；runner 跑完一個 job 就向 GitHub 註銷，Pod 結束後被 listener 刪掉。Pod 名稱是 `<scale set 名稱>-<5 碼十六進位>`，GitHub 上看到的 runner 名稱就是這個。 |
| JIT 設定 | listener 為每個 runner Pod 向 GitHub 要的一次性設定，放在 Secret `jit-<Pod 名稱>`，只以環境變數 `ACTIONS_RUNNER_INPUT_JITCONFIG` 交給 runner，不進進入點的 argv。JIT 設定不綁特定 job，runner 接的是那個 scale set 上已指派的 job。 |
| 共用池 | 所有被服務的 repo 共用的 runner 容量，由 listener 以整個池計算，不是每個 repo 各自。 |
| 硬上限 | 共用池同時最多幾個 runner Pod：`github_runner_max_runners`，預設 20，經 ConfigMap 的 `hardMax` 交給 listener。程式不另設上限：`hardMax` 必填、至少 1，沒設時 listener 啟動失敗；放不放得進 ResourceQuota 由部署前的 `validate.yml` 檢查。 |
| repo 上限 | 一個 repo 同時最多用幾個名額（push 與 PR 兩個 scale set 合計）：`perRepoMax`（預設 3），`repoMax` 逐 repo 覆寫（目前是空的）。見[每個 repo 的上限](#每個-repo-的上限)。 |
| 名額上限 | listener 目前允許的 runner 數，跟著節點使用率在最小值與硬上限之間調整，見[容量跟著節點使用率伸縮](#容量跟著節點使用率伸縮)。 |
| 名額 | 共用池裡的一個 runner 位置。listener 分給某個 scale set 的那一刻開始佔用，runner Pod 從 API server 消失之後才釋放。 |
| 優先級（job 的） | listener 分名額用的兩級：push 優先於 PR。job 屬於哪一級由 workflow 的 `runs-on` 選哪個 scale set 決定：`push` 與 `workflow_dispatch` 進 `<repo>-push`，其他事件（`pull_request`、`schedule`）進 `<repo>-pr`。跟 Kubernetes 的 PriorityClass 無關。 |
| repo 清單 | `github_runner_repos`，每個環境設在不進版控的 `inventories/<環境>/host_vars/<主機>.yml`；`group_vars/all/github_runner.yml` 的預設值是空清單。每筆有 `name`（跟 GitHub 上的 repo 名稱相同，小寫）與 `url`。沒有 Pod 數：同時幾個 runner 由硬上限與名額上限決定。 |
| 合法的環境 | 通過[怎樣算合法的環境](k3s-host.zh-TW.md#怎樣算合法的環境)規則的 inventory 目錄 `inventories/<環境>/`。沒有允許環境的清單。其他 inventory，`deploy_runner.yml` 與 `site.yml` 的 preflight 都會停下。 |
| 切換開關 | `CI_SELF_HOSTED`，被服務的 repo 自己的 repo variable。值是 `true` 時，那個 repo 的 job 跑在共用池；其他值或沒設時全部跑在 `ubuntu-latest`。 |
| repo admin | 在 GitHub 上對某個 repo 有 admin 權限的人，能改 repo variable、管理 scale set。跟「管理者」（在 Mac 上跑 playbook、在主機上有 sudo 的人）不同。 |
| listener 的 PAT | listener 用的 GitHub 憑證，放在 Secret `ci-listener-pat`。fine-grained PAT，只涵蓋被服務的 repo：Administration 寫入（建 scale set、開 session、發 JIT 設定）與 Actions 讀取（用 REST 查排隊中的 job）。 |
| 探測的 PAT | 對帳用的 GitHub 憑證，放在 Secret `ci-reconcile-pat`。另一把 fine-grained PAT，只涵蓋被服務的 repo：Actions 讀取與 Metadata 讀取。名字沿用 v0.4.0 以前的探測；見 [PAT 從哪裡來](#pat-從哪裡來)。 |
| PAT 加密檔 | `inventories/<環境>/ci-runner.vault`：listener 與探測的 PAT 用 ansible-vault 整檔加密，鍵只有 `listener` 與 `probe`。**不進版控**（`.gitignore` 擋住），只放在管理者的 Mac，要另外備份；vault 密碼也只在 Mac 上。 |
| 對帳 | CronJob `ci-reconcile`，每 5 分鐘跑一次：只用 `GET` 請求列每個被服務 repo 的 run 與 job，印出上一個對齊時鐘的 5 分鐘窗口裡真實 job 的排隊時間。它不觸發任何東西。程式在 `ci-scheduler/cmd/reconcile`。v0.4.0 以前跑的是探測 CronJob `ci-probe`，會在每個被服務的 repo 觸發 `ci-probe.yml`；它留下的物件由部署刪掉（[部署與註冊](#部署與註冊)）。 |
| runner 映像 | `gh-self-runner-runner:<runner 版本>-<12 碼雜湊>`。以官方 `ghcr.io/actions/actions-runner`（依 linux/amd64 manifest 的 digest 釘住）為底，加上 `git`、`make`、`python3`、`perl`、`libxml2-utils`（`xmllint`）、`jq` 與官方 release 的 shellcheck 0.11.0，拿掉 sudo。Dockerfile 在 `images/ci-runner/`，由 `bundle.yml` 建置。 |
| 工具映像 | `gh-self-runner-tools:<12 碼雜湊>`，distroless static nonroot，內含 `/listener` 與 `/reconcile` 兩支 binary。Dockerfile 在 `images/ci-tools/`，由 `bundle.yml` 建置。 |

## 運作方式

### 哪些 job 跑在哪裡

這個 repo 自己的 CI（`.github/workflows/ci.yml` 與 `release.yml`）每個 job 都跑在 GitHub-hosted 的 `ubuntu-latest`，`runs-on` 只准寫這個字面值，不看任何開關。這個 repo 會公開，fork 來的 PR 也會觸發 CI，所以**它的 job 一旦能跑在共用池，任何人開一個 fork PR 就能在 runner Pod 裡執行程式碼**。不讓它上共用池也代表共用池壞掉時，這個 repo 的 CI 還能跑，才修得了共用池。CI 跑的是 `make check` 的全部項目，含 pytest 與 ruff format。

被服務的 repo 用 `CI_SELF_HOSTED` 切換：

| job | `CI_SELF_HOSTED` 是 `true` | 其他情況 |
|---|---|---|
| 要上共用池的 job，`push` 與 `workflow_dispatch` 觸發 | `<repo>-push` | `ubuntu-latest` |
| 要上共用池的 job，其他事件（`pull_request`、`schedule`）觸發 | `<repo>-pr` | `ubuntu-latest` |
| `runner-selftest.yml` 的 `selftest` | `<repo>-push`（不看開關） | `<repo>-push` |

已經沒有東西會觸發或讀取 `ci-probe.yml`。被服務的 repo 如果還留著 v0.4.0 以前的那一份，隨時可以刪掉，不刪也沒關係。

- 被服務的 repo 在自己的 workflow 裡這樣寫 `runs-on`（跟 [`examples/consumer-workflows/README.zh-TW.md`](../../examples/consumer-workflows/README.zh-TW.md) 裡的寫法相同，用佔位 repo `example-repo`，實際的 repo 只換 scale set 名稱）：

  ```yaml
  runs-on: >-
    ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
    (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && 'example-repo-push' || 'example-repo-pr') }}
  ```

  **事件與 scale set 的對應寫在被服務 repo 的 workflow 裡，listener 檢查不到：寫錯時 job 照樣跑，只是進到另一級，不會有任何錯誤。**

- **只跑 CI**：runner 上的 job **不得（MUST NOT）** 部署或使用 `sudo`。runner 跟共用池在同一個叢集，部署步驟一旦能在 runner 上跑，就得給 runner 叢集的管理權限，隔離就整個失效。
- runner 上的 job 不引用任何 secret，生效的 `permissions` 沒有任何 `write`。在這裡用了 secret，同一個 repo 的分支 PR 就拿得到，等於把 secret 交給所有 repo admin。
- 任何 workflow 都不用 `pull_request_target` 與 `workflow_run` 觸發。這兩種事件用 base 分支的權限跑，搭配 self-hosted runner 會讓 PR 的程式碼拿到比 PR 本身更多的權限。
- runner Pod 裡沒有 docker：要 `docker run` 的 job 留在 `ubuntu-latest`。

listener 建 runner Pod 時，把 runner 映像的名稱加 tag 寫進環境變數 `GH_SELF_RUNNER_IMAGE`（例如 `gh-self-runner-runner:2.338.2-<12 碼雜湊>`）。被服務的 repo 想在映像換版時讓快取失效，可以把它加進快取的 key：tag 由 Dockerfile 與進入點的內容算出來，同一個 tag 就是同一份映像內容。GitHub-hosted 上沒有這個變數。workflow 不要自己設它，不然 key 就不再代表實際的映像。

### 部署與註冊

共用池由 `deploy_runner.yml`（`roles/github_runner`）部署，`site.yml` 最後一段也 import 它。入口都在管理者的 Mac 上跑：`make deploy-runner ENV=local`、`make deploy-runner-check ENV=local`，或整套的 `make deploy-site ENV=local`；Ansible 從 Mac 經 SSH 連主機。inventory 不是[合法的環境](k3s-host.zh-TW.md#怎樣算合法的環境)就停下。叢集裡不裝 Actions Runner Controller（ARC）。

GIVEN `bundle/` 有 runner 映像與工具映像，WHEN 管理者跑 `make deploy-runner ENV=local`，THEN 依序：

1. 在 Mac 上讀 PAT 加密檔（見 [PAT 從哪裡來](#pat-從哪裡來)）。
2. 檢查 repo 清單（不是空的、名稱格式、不重複、跟 URL 的 repo 名稱相同）與資源總額（見[資源上限](#資源上限)），放不進就停下，什麼都還沒改。
3. 不帶憑證讀 `https://api.github.com/repos/<owner>/<repo>`，回 404 才當成 private。回 200 代表 public；其他狀態碼（含 403 的 rate limit）或連不上也停下，什麼都不部署。
4. 依序從加密檔、環境變數 `CI_LISTENER_PAT`、不回顯的提示取得 listener 的 PAT。都沒有就停下，叢集與主機都沒有改。
5. 確認 Grafana 有 dashboard 與告警的 sidecar（唯讀）。沒有就停下，要求先跑 `make deploy-observability`。
6. 照 `bundle/ci-runner-image` 與 `bundle/ci-tools-image` 的紀錄匯入兩個映像（`roles/airgap_images`，見 [airgap 匯入映像](k3s-host.zh-TW.md#airgap-匯入映像)）。紀錄的內容不符 `<名稱>:<tag>` 的格式就停下，提示重跑 `make deploy-bundle`。匯入之前，role 會先建立它要寫入的部署目錄（`infra_deploy_dir`、`manifests`、`airgap` 與 `airgap/images`，root 擁有、0700），所以沒跑過 `deploy_k3s.yml` 的主機也能部署；這一步在前面所有停下的檢查之後，因此中途停下時仍不會改動任何東西。
7. 套用 namespace `ci-runners`（Pod Security enforce、warn、audit 都是 `restricted`），再套用 ResourceQuota、ServiceAccount `ci-runner`、runner 的 NetworkPolicy 與 PriorityClass。
8. 讀節點的 IPv4 InternalIP，刪掉舊版留在 `ci-runners` 的探測物件（見下方），再套用 listener 與對帳的 NetworkPolicy（`ci-listener-egress`、`ci-reconcile-egress`）。
9. 套用兩組 admission 規則（ValidatingAdmissionPolicy `ci-runner-pod-template` 與 `ci-listener-secrets`，各帶同名的 Binding）。它們要在 listener 啟動前就生效。
10. 以 server-side apply 經 stdin 建 Secret `ci-listener-pat`。
11. 套用 listener 的 ServiceAccount、Role、ClusterRole、ConfigMap `ci-listener-config` 與 Deployment `ci-listener`。設定的 sha256 與 listener 的 PAT 的 sha256 各放一個 Pod 範本的 annotation（`gh-self-runner/config-sha256`、`gh-self-runner/pat-sha256`，PAT 的雜湊在 `no_log` 的 task 裡算），任一個改了，Deployment 就重建 listener。listener 只在啟動時讀一次 PAT，所以換 PAT 一定要重建。
12. 對帳：同樣依序從加密檔的 `probe` 鍵、`CI_PROBE_PAT`、提示取得 PAT。都沒有就印一行 `[SKIPPED]`、不部署對帳，叢集裡已經有的 `ci-reconcile` 物件原樣留著，舊的探測物件照樣在第 8 步刪掉；有的話套用 Secret `ci-reconcile-pat`，以及 ServiceAccount 與 CronJob `ci-reconcile`。
13. 用 repo 清單 render `roles/github_runner/templates/ci-runner-alerts.yaml.j2` 產生告警規則，連同 CI 的 dashboard 以 ConfigMap 放進 `monitoring`，由 Grafana 的 sidecar 載入。

第 2 步之後、主機還沒有任何改動前，會檢查主機有沒有 AppArmor：`/sys/kernel/security/lsm` 列有 `apparmor`，而且 `/sys/kernel/security/apparmor/profiles` 存在，就算有；有 AppArmor 卻沒有 `apparmor_parser` 時就在這裡停下。第 8 步與第 9 步之間安裝並載入設定檔，結果決定第 9 步的 admission 規則，以及第 11 步 listener 設定裡的 `appArmorProfile`（見 [runner Pod 的 AppArmor 設定檔](#runner-pod-的-apparmor-設定檔)）。

不支援同時對同一台主機跑兩次部署，設定檔的 task 也不為此另外處理。

- PAT 只經 stdin 交給 `kubectl apply --server-side`：不上命令列，也不寫成主機上的檔案。`deploy_runner.yml` 開了 pipelining，模組參數也不落成暫存檔。碰到 PAT 的 task 一律 `no_log`。
- 重跑時設定沒變，除了兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外都是 `changed=0`。
- `make deploy-runner-check` 與 `make deploy-site-check` 跑 `--check --diff`：不讀加密檔、不提示 PAT、不建 Secret，只列出會建立或修改的物件。沒給 PAT 時 `gh-self-runner/pat-sha256` 沿用叢集上 listener 現有的值，diff 不會因此顯示 listener 要重建。
- 沒有註冊 token：runner 由 listener 用 JIT 設定依需求建立。

刪掉舊版的探測物件（第 8 步）：部署從 `ci-runners` 刪掉 `cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe` 與 `networkpolicy/ci-probe-egress`（`roles/github_runner/tasks/remove_probe.yml`，一個 `kubectl delete --ignore-not-found --cascade=foreground --wait --timeout=120s`）。有沒有探測的 PAT 都會跑。物件本來就不在不算錯誤，也不算變更，所以重跑仍是 `changed=0`。**刪除失敗（包括等滿 120 秒逾時）會讓這個 task 失敗、部署停下，所以還在觸發 `ci-probe.yml` 的 CronJob 不會在沒人發現的情況下留著。** `--check` 或讀不到叢集時跳過這個 task，什麼都不刪。

### 共用一池與 listener

listener 同時連著每個 scale set，它們共用同一個名額上限。runner 一個 job 一個 Pod：GitHub 把 job 指派給某個 scale set 之後，listener 才建 runner Pod，job 結束就刪。

- 啟動時照名稱找每個 scale set（runner group 1），找不到就建，只給一個跟名稱相同的標籤，並設 `DisableUpdate`。scale set 依 repo 加 ID 識別：GitHub 為 repo 層級的 scale set 各自編號，不同 repo 的 ID 會重複。listener 從不刪 scale set。
- 跟 GitHub 溝通（建 scale set、每個 scale set 一個 message session、long-poll、產生 JIT 設定）用 `actions/scaleset`；排隊中的 job 用 GitHub 的 REST API 查。
- 設定在 ConfigMap `ci-listener-config` 的 `config.json`，由 `github_runner_repos` 與 `group_vars/all/github_runner.yml` 組成：`repos`（`owner/name`）、`hardMax`、`runnerImage`、`namespace`、`kubeletUrl`，加上 `github_runner_listener_settings` 的 `scaleSetPrefix`（空字串）、`capacityMin`、`memAvailableMinPercent`、`cpuMaxPercent`、`capacityStep`、`demandInterval`、`usageInterval`、`maxWait`、`perRepoMax` 與 `repoMax`。多了程式不認得的鍵時 listener 啟動失敗。設定裡還有 `appArmorProfile`，由部署依主機的 AppArmor 檢查結果填入：有 AppArmor 的主機是 `gh-self-runner-runner`，其他是空字串；它不是 inventory 的值。
- listener 用一份固定的 runner 範本建 Pod（`ci-scheduler/internal/kube/pod.go`）；repo、scale set 名稱與事件種類只會進環境變數、label 與 annotation，改不到 Pod 的安全欄位。
- listener 收到 SIGTERM 時關掉每個 session（最多等 10 秒）。**沒關 session 就結束（OOM kill、節點重開）時，GitHub 在約 75 秒內拒絕同一個 scale set 開新的 session（409 `RunnerScaleSetSessionConflictException`，在原本的部署環境實測過一次）。** listener 記 `session_conflict_retry`，從 5 秒開始加倍退避、最長間隔 30 秒，一直重試到成功；這段時間新的 job 留在 GitHub 排隊。
- 409 以外的錯誤（token 無效、scale set 不見）等也不會好：同一個 scale set 失敗 3 次，listener 就記 `session_open_giving_up` 並結束程序，由 Deployment 重啟。
- 一個 session 的 long-poll 連續失敗 6 次（間隔從 5 秒加倍、最長 60 秒，加減 20% 抖動），listener 記 `poll_failed` 帶 `fatal: true` 並結束程序，重啟後重開 session。
- listener 對每個 scale set，在啟動後第一次沒出錯的 long-poll 印 `poll_ok`（`scale_set` 加上下面的統計欄位），之後每個 scale set 最多每 5 分鐘印一次。空的 long-poll 也算成功。listener 沒辦法 poll 時一筆都不印，告警「Listener is not polling」數的就是這個。
- `poll_ok` 與 `reconciled` 帶著 GitHub 給這個 scale set 的每一項統計，取 listener 手上最新的值：`assigned`（`TotalAssignedJobs`）、`running`（`TotalRunningJobs`）、`available`（`TotalAvailableJobs`）、`acquired`（`TotalAcquiredJobs`）、`registered_runners`（`TotalRegisteredRunners`）、`busy_runners`（`TotalBusyRunners`）與 `idle_runners`（`TotalIdleRunners`）。空的 long-poll 沒有統計值，而 `poll_ok` 是在套用訊息之前印的，所以數字可能落後一則訊息。名額只用 `assigned` 與 `running`。
- 某則訊息讓 scale set 的 `TotalAvailableJobs` 從 0 變成大於 0 時，listener 記一筆 `jobs_available`（`scale_set`、`available`），之後要等數字回到 0 才會再記。[ADR-0003](../adr/0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md) 的 spike 看到 repo 層級的 scale set 完全不回報有 job 在等，所以出現這個事件代表 GitHub 的行為變了。名額不用這個數字。

### 誰決定先跑哪個 job

| 決定什麼 | 由誰 | 怎麼決定 |
|---|---|---|
| 空出的名額給哪個 scale set | listener | 照下面的規則挑一個排隊中的 job，把名額加到它所在的 scale set |
| scale set 裡哪個 job 先跑 | GitHub | scale set 的 capacity 有空時，GitHub 自己挑一個排隊中的 job 指派過來，listener 不能指定 |
| Pod 放在哪個節點 | kube-scheduler | 只有一個節點，實際上只是把 Pod 放上去，並套用 ResourceQuota 與 PriorityClass |

GitHub 對 repo 層級的 scale set 不給 listener 逐個挑 job 的機會：capacity 大於 0 時直接把 job 指派給 scale set（`JobAssigned`），capacity 是 0 時什麼都不送，job 留在 GitHub 排隊（在原本的部署環境以 spike 實測）。所以先後只能靠「哪個 scale set 先拿到 capacity」決定，push 與 PR 分在不同的 scale set 就是為了這個。

listener 每 15 秒（`demandInterval`）用 REST 讀每個 repo 排隊中的 job：`GET /repos/{owner}/{repo}/actions/runs?status=queued` 與 `status=in_progress`（每種最多 5 頁、每頁 100 筆），再列每個 run 的 job（`filter=latest`），取 `status` 是 `queued` 的，依 job 的 `labels` 對到 scale set。GitHub 在 runner 開始跑之前仍把已指派的 job 列成 queued，所以每個 scale set 最舊的「已指派、還沒開始」加上「已分名額、還沒指派」那幾個不算排隊。這假設 GitHub 在同一個 scale set 裡先指派最舊的 job，未驗證。

挑選規則（每有一個空名額挑一次）：

1. 先排除已經用滿上限的 repo（[每個 repo 的上限](#每個-repo-的上限)）：用滿的 repo 什麼都分不到，排隊超過 `maxWait` 的 PR 也一樣。
2. 有 PR 的 job 已經排隊超過 `maxWait`（15 分鐘，暫定）時先給它，避免 push 一直進來時 PR 無限等待。
3. 否則挑最高的優先級：push 先，PR 後。
4. 同一級裡 repo 之間依名稱輪流；同一個 repo 裡先來先跑。
5. 挑到的 job 只決定名額加給哪個 scale set；GitHub 實際指派的可能是同一個 scale set 裡的另一個 job。

REST 查詢失敗時，那個 repo 沿用上一次讀到的排隊清單，但最多 5 分鐘。超過就記 `demand_snapshot_expired`，當成那個 repo 沒有排隊，不再為看不到的 job 保留名額。查詢回 429、帶 rate limit 訊號的 403，或剩餘額度低於 100 時，listener 暫停 REST 查詢到 GitHub 給的重設時間（沒給就 1 分鐘，最長 1 小時），這段期間記 `demand_rate_limited`。額度以 PAT 所屬的帳號計，跟同一個帳號的其他 API 呼叫共用。

### 每個 repo 的上限

一個 repo 的佔用是它兩個 scale set（push、PR）的已佔用加已分出；不屬於任何已知 scale set 的 runner Pod 只算全域佔用。repo 能用的名額是它的上限與當下名額上限取小的那個，所以名額上限降低時會跟著降。

| 設定 | 值 | 在哪 |
|---|---|---|
| `perRepoMax` | 3 | `github_runner_listener_settings` |
| `repoMax` | 空（`{}`） | 同上；鍵是 `owner/name`，只能是 `repos` 裡的 repo |

- 上限是嚴格的：repo 用滿時，就算池裡還有空名額、其他 repo 也沒有 job 在排隊，名額也留空，不分給它。已經在跑的 job 不會被收回。
- 每個 scale set 交出去的 capacity 最多是 repo 的上限減掉同一個 repo 另一個 scale set 的佔用（[job 的狀態與名額](#job-的狀態與名額)），所以同一個 repo 的兩個 scale set 加起來，給 GitHub 的不會超過上限。**曾經看到 GitHub 在一個 scale set 上掛的 job 比上限多（[issue #76](https://github.com/libterty/GH-Self-Runner/issues/76)，原因還沒確認）；這個限制不會收回這種 job，只是它結束後不會再補一個進來，而它要等硬上限有空位才拿得到 Pod。**
- 一輪分好幾個名額時，每分出一個就馬上把那個 repo 的佔用加 1，同一輪不會超過上限。
- 池裡還有空名額、某個 repo 用滿上限而且還有 job 在排隊時，listener 記一筆 `slot_repo_capped`（`repo`、`held`、`cap`）。同一段用滿只記一次，佔用降到上限以下、再次用滿時才記下一筆。
- 每個 repo 的數字有變時，listener 記 `repo_slots`（`repo`、`held`、`cap`、`limit`；`cap` 是設定的上限，沒有取小），沒變也至少每分鐘記一次。CI dashboard 用它畫每個 repo 的佔用。
- listener 重啟後，repo 的佔用從 runner Pod 與 `TotalAssignedJobs` 重算。已經超過上限的 Pod 不刪，只是不再分給那個 repo。
- `perRepoMax` 或 `repoMax` 的值不在 1 到 `hardMax` 之間，或 `repoMax` 寫了不在 `repos` 裡的 repo：部署時 `validate.yml` 先停下，listener 啟動時也會印錯誤後結束。

### job 的狀態與名額

名額以 scale set 為單位計算，不以單一 job：

| 數字 | 怎麼來 |
|---|---|
| 已佔用（held） | 這個 scale set 的 runner Pod 數，與 GitHub 回報的 `TotalAssignedJobs`，取大的那個 |
| 已分出（grants） | listener 分給這個 scale set、GitHub 還沒指派的名額。`TotalAssignedJobs` 每增加一個就減一個；那個 scale set 的排隊數變少時跟著收回 |
| capacity | held 加 grants，每次 long-poll 時交給 GitHub，但不超過 repo 的上限減掉同一個 repo 另一個 scale set 的佔用，也不超過硬上限減掉其他所有 scale set 與不明 runner Pod 的佔用，最小是 0。這個值可能比 GitHub 已經指派的 job 數還小。capacity 變了，進行中的 long-poll 會取消重來，不用等滿約 50 秒。long-poll 要帶出去的 capacity 跟上一次 long-poll 不同時，listener 在送出前記一筆 `capacity_sent`（`scale_set`、`from`、`to`）；兩次 long-poll 之間 capacity 變了好幾次，只記真正送出去的那個值 |
| 全域佔用 | 每個 scale set 的 held 加 grants 的總和，再加上不屬於任何已知 scale set 的 runner Pod |

capacity 比已經指派的 job 數還小時，用意是讓 GitHub 先不要再指派，等到夠多 job 結束；GitHub 是否只是停止指派、不會收回已經指派的 job，還沒驗證（`actions/scaleset` 自己的 listener 一律送固定的 `MaxRunners`，沒有送更小值的例子）。空名額是名額上限減全域佔用。每有一個空名額，listener 就照[誰決定先跑哪個 job](#誰決定先跑哪個-job)的規則挑一次，並記 `slot_granted`。一個 job 從 listener 這邊看到的狀態：

```mermaid
stateDiagram-v2
  [*] --> queued: REST 查到排隊中
  queued --> granted: 有空名額、輪到它，scale set 的 capacity 加 1
  granted --> assigned: GitHub 指派（TotalAssignedJobs 增加）
  assigned --> provisioning: 建 JIT runner Pod
  provisioning --> running: runner 開始跑
  running --> terminal: JobCompleted
  queued --> [*]: GitHub 取消
  granted --> [*]: GitHub 取消，grant 在下一次查詢收回
  assigned --> terminal: GitHub 取消
  provisioning --> terminal: GitHub 取消
  terminal --> [*]: Pod 消失、釋放名額
```

- `TotalAssignedJobs` 比這個 scale set 的 runner Pod 多幾個，就建幾個 runner Pod（記 `pod_created`）。Pod 總數到硬上限時不再建（`pod_create_blocked`）。
- 收到 `JobCompleted` 時刪掉那個 runner 名稱對應的 Pod，而且只刪帶著這個 scale set label 的 Pod：runner 名稱來自 GitHub，不能拿來刪別的 Pod。
- Succeeded 的 Pod 要等 GitHub 算的指派數少於 Pod 數才刪。在那之前它是「這個指派已經有 runner」的紀錄，提早刪會替同一個指派再建一個 Pod。
- Failed 的 Pod，以及排上節點之後停在 Pending 超過 10 分鐘的 Pod（例如 `jit-<Pod>` 的 Secret 沒建成），刪掉並記 `pod_failed_reclaimed` 或 `pod_pending_reclaimed`，各算那個 scale set 的一次失敗。10 分鐘從 `PodScheduled` 變成 `True` 的時間算起，沒有這個時間才用建立時間。補建前等 30 秒，之後每多一次連續失敗加倍；連續 3 次之後 listener 記 `pod_retries_exhausted`，不再替那個 scale set 建 Pod，直到有 runner 真的開始跑 job，或 GitHub 算那個 scale set 沒有指派。
- 節點放不下的 Pod（`PodScheduled` 是 `False`、reason `Unschedulable`）不因為等太久而回收、不算失敗，持續佔著名額，放得下時 kube-scheduler 自己排上去。例外是 GitHub 已經不算它的 job（還沒排上就被取消）：那個 scale set 的 Pod 數多於 `TotalAssignedJobs` 時，刪掉多出來的放不下的 Pod，記 `pod_unschedulable_released`，不算失敗。等滿 30 分鐘時 listener 記一筆 `pod_unschedulable`（`scale_set`、`pod`、`pending_seconds`），之後每 30 分鐘再記一筆；listener 重啟後計數歸零，已經等超過 30 分鐘的 Pod 會馬上再記一筆。**這種 Pod 不會因為等太久被回收，Pod 範本寫錯導致永遠排不上時，只有這個事件與它的告警會出聲。**
- **不靠 `JobStarted` 判斷 runner 在跑：spike 看到 `JobStarted` 跟 `JobCompleted` 在同一則訊息才到，比 runner 實際開始晚了 25 秒。** 名額只看 runner Pod 與 `TotalAssignedJobs`。
- listener 依 job ID（訊息裡的 `jobId`）記下每個 scale set 收到的 `JobAssigned`，GitHub 把同一個 job 再指派一次時，保留第一次指派的時間。收到同一個 job ID 的 `JobStarted` 或 `JobCompleted` 就拿掉這筆。不能用 runner request ID：GitHub 在 `JobStarted` 與 `JobCompleted` 裡送的是 0，而 `TotalAssignedJobs` 會算進執行中的 job，用它當 key 的話，每個跑超過 10 分鐘的 job 都會被回報。沒有 job ID 的指派不記。scale set 的 `TotalAssignedJobs` 是 0 時整份紀錄清空。每次讀佇列的週期（15 秒，`demandInterval`）檢查一次，指派超過 10 分鐘（`pendingTimeout`）的就印 `job_start_overdue`（`scale_set`、`job_id`、`waited_seconds`，從第一次指派算起）；job 還在等就每 10 分鐘再印一次，讓「Runner cannot pick up jobs」的 15 分鐘窗口裡一直有事件，直到 job 開始、完成或紀錄被清空。每筆事件最多晚 15 秒。指派了但沒開始就收到 `JobCompleted` 時，只印 `job_completed`。listener 重啟會忘掉還在等的指派，也不會替它們印事件：可能漏報，不會誤報。這份紀錄不影響名額，名額只看 runner Pod 與 `TotalAssignedJobs`。
- 名額在 Pod 從 API server 消失之後才釋放。**Terminating 的 Pod 仍算佔用：只看 listener 記憶體裡的計數、把 Terminating 當成空位，會在 quota 還沒放出來時多建 Pod，建不起來又佔著 job。** 現在不強制刪除卡在 Terminating 的 Pod，卡住的 Pod 會一直佔著名額。
- Pod 建立被 ResourceQuota 擋下時，listener 記 `pod_create_failed` 帶 `quota_rejected: true`，30 秒內不再建 Pod，job 留在 assigned 等下一次。
- 建 runner Pod 時先建 Pod，再建它的 Secret `jit-<Pod 名稱>`（ownerReference 指向 Pod，Pod 刪掉時 Secret 一起被回收）。Secret 建不成時刪掉 Pod，不讓失敗的建立佔著名額。JIT 設定視為 secret，不進 log。

GIVEN listener 在任何狀態之間 crash，WHEN Deployment 把它重啟，THEN：

- 重新找每個 scale set、開 session（遇到 409 照[共用一池與 listener](#共用一池與-listener)退避），從 session 的初始統計拿每個 scale set 的 `TotalAssignedJobs`，列出現有的 runner Pod，照上表重算佔用，每個 scale set 記一筆 `reconciled`。grants 不保存，重啟後從 0 開始，靠下一次 REST 查詢重新分。
- 對帳完成之前，每個 scale set 的 capacity 是 0，不建新的 Pod。
- 已存在的 runner Pod 照原本的 scale set 算名額，不重複建。

listener 一直起不來時 CI 會一直排隊，照[回退到 GitHub-hosted](#回退到-github-hosted)處理。

### 容量跟著節點使用率伸縮

listener 每 30 秒（`usageInterval`）讀一次節點使用率，在最小值與硬上限之間調名額上限：

- 用量：kubelet 的 `/stats/summary`（`https://<節點 IP>:10250`，用 listener 自己的 ServiceAccount token）的 `node.memory.availableBytes` 與 `node.cpu.usageNanoCores`。
- 容量：summary 的 `node.nodeName` 指到的 Node 物件的 `status.capacity`（`cpu`、`memory`）。用 capacity 不用 allocatable，因為兩個用量都是整台機器的數字（kubelet 的 `availableBytes` 是整台機器的記憶體減掉 workingSet，`usageNanoCores` 含系統程序），分母要同一個範圍；用 allocatable 會把比例算高，CPU 甚至超過 100%。
- 可用記憶體比例 = `availableBytes` ÷ 記憶體容量 × 100；CPU 使用率 = `usageNanoCores` ÷（CPU 核數 × 10⁹）× 100。

| 狀況 | 上限怎麼變 |
|---|---|
| 可用記憶體低於 `memAvailableMinPercent`（15%） | 直接降到最小值 `capacityMin`（2） |
| CPU 使用率高於 `cpuMaxPercent`（80%） | 減 `capacityStep`（1） |
| 兩者都沒超過門檻（剛好等於門檻不算超過） | 加 `capacityStep`，最多到硬上限 |
| 讀不到，或最後一次成功的讀值超過 90 秒（三次輪詢） | 降到最小值，直到讀得到 |

「讀不到」包括：kubelet 或 Node 物件連不上或回非 200；summary 少了 `nodeName`、`availableBytes` 或 `usageNanoCores`；Node 的 capacity 缺 `cpu` 或 `memory`；容量是 0。容量是 0 時不做除法，直接當成讀不到。

- 上限有變時 listener 記 `capacity_limit`（`from`、`to`、`usage_ok`；`usage_ok` 是這次讀不讀得到）。listener 啟動時上限是最小值，節點沒有壓力時每 30 秒加 1。
- 降上限只停止分新的名額，不刪正在跑的 runner。已經在跑的 job 照樣用資源到結束或逾時，使用率只管得到之後的 job。
- ResourceQuota 照硬上限數量的 runner 的 limits 算（[資源上限](#資源上限)），節點的 requests 放不下的部分由 Pending 吸收，不靠 quota 擋。
- 門檻、步距與輪詢間隔都是暫定值（`group_vars/all/github_runner.yml` 的 `github_runner_listener_settings`），之後依部署環境的實測再調。門檻要在 0 到 100 之間，否則 listener 啟動失敗。
- 使用率比資源壓力（PSI）粗：它看的是「用了多少」，不是「有沒有程式在等資源」。CPU 一直滿載但沒有人在等時照樣會減名額；可回收的 page cache 算在可用記憶體裡（kubelet 的 workingSet 已經扣掉 inactive file），不會讓名額掉下來。不用 PSI，是因為不是每個核心都有，而且核心沒有 PSI 時 kubelet 照樣回 `psi` 欄位但全是 0，看起來跟「完全沒有壓力」一樣。

### 排隊時間的對帳

對帳量的是共用池上真實 job 等 runner 等了多久。這些數字只用來發告警，不會自動取消或重跑任何東西。不用 GitHub webhook：網路只允許往外連，webhook 進不來。所有數字都以 JSON 事件印到 stdout；Alloy 收 `ci-runners` 裡 Pod 的 stdout 送進 Loki，Grafana 的告警與 dashboard 直接查 Loki（見 [`observability.zh-TW.md`](observability.zh-TW.md)）。

- CronJob `ci-reconcile`（ServiceAccount `ci-reconcile`、container `reconcile`、binary `/reconcile`）：schedule `*/5 * * * *`、`concurrencyPolicy: Forbid`（上一次沒結束就跳過這一次）、`backoffLimit: 0`（重跑會把同樣的樣本印兩次）、`activeDeadlineSeconds: 240`，所以一次一定在下一次排程前被停掉，`Forbid` 不會跳過窗口。
- 環境變數：`GITHUB_TOKEN_FILE`（`/run/ci-reconcile-pat/token`）、`RECONCILE_REPOS`（逗號分隔的 `owner/repo`，由 `github_runner_repos` 產生；帶 `@ref` 的項目算設定錯誤）、`RECONCILE_SCALE_SET_PREFIX`（listener 的 `scaleSetPrefix`），以及在模板裡明寫的 `RECONCILE_PERIOD=5m` 與 `RECONCILE_LOOKBACK=6h`。設定錯誤時程式在送出任何請求前就結束、不印事件，所以 Job 失敗，也不會有 `reconcile_cycle`。
- 只送 `GET /repos/{owner}/{repo}/actions/runs` 與 `GET /repos/{owner}/{repo}/actions/runs/{id}/jobs`，不觸發、不取消、不重跑、不刪除任何東西。
- 每個 repo 列出窗口終點往回 6 小時內（`RECONCILE_LOOKBACK`，不能小於 `RECONCILE_PERIOD`）建立的 run 與它們的 job。回查從對齊後的窗口終點回推，不從 Pod 啟動的時間回推，所以回查的起點一定不晚於窗口起點。只報告跑在該 repo 共用池上的 job：job 的 `labels` 要含該 repo 的 push 或 pr scale set 名稱（`<scaleSetPrefix><repo 名稱>-push`、`<scaleSetPrefix><repo 名稱>-pr`）。只寫 `ubuntu-latest` 或其他 label 的 job（GitHub-hosted runner 或別的 runner）不報告，`runs-on` 同時列了 `ubuntu-latest` 與池的 label 時照算。報告的是對帳窗口內開始（或沒開始就被取消）的 job。
- **窗口對齊時鐘的邊界，不看 Pod 實際啟動的時間**：窗口是 `[floor(啟動時間, 5 分鐘) - 5 分鐘, floor(啟動時間, 5 分鐘))`。所以相鄰兩次的窗口首尾相接、不重疊，只要啟動延遲小於一個週期，每個 job 都剛好落在一個窗口裡、只報一次（例：10:00:10 與 10:05:40 啟動的兩次，窗口分別是 `[09:55, 10:00)` 與 `[10:00, 10:05)`）。窗口長度取 `RECONCILE_PERIOD`（預設 5 分鐘），**必須等於 CronJob `ci-reconcile` 的排程間隔**（`*/5 * * * *`；兩邊不是從同一個變數產生，改一邊要一起改另一邊）。報告的是上一個完整週期，所以資料最多晚一個週期加啟動延遲才出現。程式不保存跨次的狀態。
- 被期限或訊號中斷的那一次不印 `reconcile_cycle`，下一次只補自己的窗口，所以漏掉的窗口裡的 job 永遠不會被報告，缺口只會表現成少一筆 `reconcile_cycle`；告警「Reconcile is not running」數的就是這個。啟動延遲超過一個週期時，同樣會漏掉一個窗口（只靠讀程式碼推論）。
- 開始了的 job 印 `job_queue_time`：`repo`、`event_type`（run 的事件）、`priority`（`push` 與 `workflow_dispatch` 是 0，其他是 1）、`queue_seconds`（`created_at` 到 `started_at`）、`run_id`、`run_attempt` 與 `job_id`。`needs` 與 concurrency 的等待不算在內。沒跑在共用池上的 job 不算，所以 p95 只反映共用池。
- repo 歷史裡 v0.4.0 以前留下的 `ci-probe.yml` run，跟其他 run 一樣對帳。只有 `scripts/ci_benchmark.py` 預設仍把歷史裡的 `ci-probe.yml` run 排除，並另外計數。
- 沒開始就被取消、而且 `labels` 屬於該 repo 共用池的 job 印 `job_cancelled_before_start`，`reason` 一律是 `cancelled`（API 不說是誰取消的），不會悄悄從分母消失。
- 某個 repo 的 API 失敗時，對帳印 `reconcile_gap`（`repo`、`from`、`to`）：那段時間是資料缺漏，不是沒有排隊。
- 沒被中斷的一次跑完時，印一筆 `reconcile_cycle`，帶 `repos`（對帳的 repo 數）與 `gaps`（印了 `reconcile_gap` 的 repo 數），有缺漏時也印。PAT 沒有 Actions 讀取權限時，`gaps` 會等於 `repos`。
- p95 目標只用 `job_queue_time` 算。
- 執行時間在 `local` 量過一次，跟 240 秒的期限比：對一個 repo 跑一次花 5 秒（[在 `local` 實際驗證過的](#在-local-實際驗證過的)）。每次都撞到期限的話，排隊時間與 `reconcile_cycle` 都不會出現，「Reconcile is not running」會響。
- 沒有任何東西會量「沒有真實 job 的 repo 還能不能讓 runner 接 job」。共用池還能 poll GitHub、卻跑不了 job 時，要等下一個真實 job 被指派而沒開始（`job_start_overdue`）才會發現；見 [runner 不能接 job 時](#runner-不能接-job-時)。告警規則見 [CI 的告警與 dashboard](observability.zh-TW.md#ci-的告警與-dashboard)。

listener 也以同樣的 JSON 格式（`event`、`ts`）印出它的動作，名稱與意思見 [stdout 事件](#stdout-事件)。runner 自己的 log（`Running job`、`Job ... completed`）不轉成事件，所以沒有「job 卡住」的偵測。

## 安全模型

### 權限分開

| 身分 | 能做的 | 不能做的 |
|---|---|---|
| listener（ServiceAccount `ci-listener`，掛 token） | 讀自己的 PAT；用 PAT 建 scale set、開 session、發 JIT 設定、讀 Actions 的 run 與 job；在 `ci-runners` 對 pods `get`、`list`、`watch`、`create`、`delete`，對 secrets 只有 `create`、`delete`（admission 再限制成 `jit-` 開頭、`Opaque`），對 events `create`；cluster 層級只有 nodes 與 `nodes/stats` 的 `get` | 讀任何 Secret（沒有 secrets 的 `get`、`list`、`watch`）、用任何 pods 子資源（exec、attach、log、ephemeralcontainers）、`nodes/proxy`、跨 namespace、建立範本以外的 Pod |
| runner（ServiceAccount `ci-runner`，不掛 token） | 執行 job、連公網 | 讀任何 Secret、連 kube API |
| 對帳（ServiceAccount `ci-reconcile`，不掛 token） | 讀自己的 PAT；用它只列 run 與 run 底下的 job（`GET`） | 連 kube API、讀 listener 的 PAT、建立、取消、重跑或刪除任何 workflow run |

- **listener 能建 Pod，就等於能讓 Pod 掛載同 namespace 的任何 Secret**，所以 ValidatingAdmissionPolicy `ci-runner-pod-template` 鎖住它建的 Pod（只對 `system:serviceaccount:ci-runners:ci-listener` 建的 Pod 生效，`failurePolicy: Fail`）。listener 建的 Pod 只准：volume 全是 emptyDir；不掛 hostPath 與 Secret volume；ServiceAccount 是 `ci-runner` 且明寫 `automountServiceAccountToken: false`；每個 container 的映像是當次部署的 runner 映像；不要求 `nvidia.com/gpu` 這類延伸資源；不設 `runtimeClassName`；`priorityClassName` 是 `ci-runner-low`；沒有 `imagePullSecrets`；不是 privileged；不 `allowPrivilegeEscalation`；Pod 層級明寫 `seccompProfile.type: RuntimeDefault`，容器有設 `seccompProfile` 時也只能是 `RuntimeDefault`（不能是 `Unconfined` 或 `Localhost`）；沒有 `envFrom`；`secretKeyRef` 只能指向 `jit-<Pod 名稱>`；沒有 hostNetwork、hostPID、hostIPC；帶 label `app.kubernetes.io/name: ci-runner` 與 `app.kubernetes.io/component: runner`。這兩個 label 就是 runner 的 NetworkPolicy 用來選 Pod 的 label（見 [runner Pod 的網路](#runner-pod-的網路)），少鎖一個，listener 就能建出 NetworkPolicy 選不到、網路不受限的 Pod。
- 同一條規則也鎖 `appArmorProfile`。有 AppArmor 的主機上，listener 建的 Pod 必須在 Pod 層寫 `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}`，容器不能寫 `appArmorProfile`；`Unconfined`、`RuntimeDefault`、別的 `Localhost` 設定檔與沒寫都會被拒絕。沒有 AppArmor 的主機上，Pod 或容器寫了任何 `appArmorProfile` 都會被拒絕。拒絕的訊息會寫出是哪一條規則沒過。listener 建的 Pod 不能帶以 `container.apparmor.security.beta.kubernetes.io/` 開頭的 annotation，不論主機有沒有 AppArmor。
- listener 的 Role 有 secrets 的 `create` 與 `delete`（JIT 設定的 Secret 名稱是動態的，不能用 `resourceNames` 限制），所以 ValidatingAdmissionPolicy `ci-listener-secrets` 只准它建立、更新、刪除名稱 `jit-` 開頭、型別 `Opaque` 的 Secret。**少了這組規則，listener 能刪掉 `ci-listener-pat`、`ci-reconcile-pat` 再用自己的內容重建，或建一個 `kubernetes.io/service-account-token` 的 Secret 讓叢集替別的 ServiceAccount 簽 token，而且不會有任何東西報錯。**
- 不給 `nodes/proxy`：它能通往 kubelet 執行容器命令的介面。讀節點使用率只要 `nodes/stats` 的 `get`（kubelet 的 summary）與 nodes 的 `get`（Node 的容量）。
- 兩個 PAT 放在不同的 Secret，以檔案掛給各自的 Pod（`defaultMode: 0440`），不用環境變數。
- listener 的 PAT 要 Administration 寫入與 Actions 讀取。少了 Actions 讀取時 session 照樣開得起來，但 REST 查不到排隊中的 job，listener 一個名額都不分：**CI 會一直排隊，listener 不會停下來**；log 預期只有 `demand_read_failed`（只靠讀程式碼推論，還沒實測）。
- 對帳的 PAT 只有 [PAT 從哪裡來](#pat-從哪裡來)寫的讀取權限，所以觸發、取消、重跑、刪除 run 都會被 GitHub 拒絕，不只是程式沒有呼叫。`internal/ghrest` 只送 `GET`；`ci-scheduler/` 的非測試檔出現 `/dispatches`、`/cancel`、`/force-cancel` 或 `/rerun`，或 `internal/ghrest` 用了其他 HTTP method，就有一個 Go 測試失敗。**部署不檢查 PAT 的權限：管理者升級時沒有縮減 PAT，`ci-reconcile-pat` 裡就還是一把有 Actions 寫入的 token，而且不會有任何警告。** cancel 已經在 `local` 驗過：用縮減後的 PAT 取消一個已經結束的 run 回 403。待確認：GitHub 的 dispatch、rerun、delete 端點對 fine-grained PAT 是否也都要求 Actions 寫入；要查 GitHub 的 REST 文件，不能送可能改動被服務 repo 的寫入請求來試。

### runner Pod 的隔離

每個 runner Pod 的設定（`ci-scheduler/internal/kube/pod.go`，由 `pod_test.go` 與 `testdata/runner-pod.golden.json` 鎖住）：

| 項目 | 設定 | 擋住什麼 |
|---|---|---|
| 執行身分 | `runAsNonRoot: true`、`runAsUser` 與 `runAsGroup` 1001（官方映像的 `runner` 使用者；映像的 `USER` 不是數字，不寫數字的話 kubelet 無法確認不是 root） | job 以 root 身分改容器或掛載的檔案 |
| 提權 | `allowPrivilegeEscalation: false`、`capabilities.drop: [ALL]`；runner 映像拿掉 sudo | `sudo`、setuid 程式、capability |
| 系統呼叫 | Pod 與容器都明寫 `seccompProfile: RuntimeDefault`（containerd 的預設設定檔），admission 只准這個值。AppArmor 見 AppArmor 那一列 | `mount`、`kexec_load`、`keyctl` 這類核心介面；沒有 capability 的程序本來就用不了，seccomp 是第二層 |
| AppArmor | 有 AppArmor 的主機：Pod 層寫 `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}`，容器不寫；admission 只准這個值。沒有 AppArmor 的主機：不寫 `appArmorProfile`，寫了會被 admission 擋下。 | `/proc`、`/sys` 敏感路徑的寫入、`mount`、`ptrace` 設定檔以外的程序；取代 containerd 的預設設定檔，那份在 Ubuntu 26.04 上讓 job kill 不了自己的子程序 |
| 叢集 API | ServiceAccount `ci-runner`，`automountServiceAccountToken: false`，不綁任何 Role | job 拿 ServiceAccount token 讀寫叢集 |
| 延伸資源 | 不要求 `nvidia.com/gpu`，不設 `runtimeClassName` | 拿到主機上的特殊裝置；設了也會被 admission 擋下 |
| docker | 不掛 `docker.sock`、不跑 docker-in-docker | 主機的 container runtime |
| 主機路徑 | 不掛任何 hostPath | `/etc/rancher/k3s/k3s.yaml`、管理者的家目錄 |
| 工作目錄 | emptyDir：`_work` 20Gi、快取（`/home/runner/.cache`）5Gi、`/tmp` 1Gi | 前一個 job 留下的檔案：每個 job 一個新 Pod，`_work` 一定是空的 |
| JIT 設定 | Secret `jit-<Pod 名稱>`，只以 `secretKeyRef` 進 runner 容器的環境變數 `ACTIONS_RUNNER_INPUT_JITCONFIG` | Pod 掛不到其他 Secret；JIT 設定不出現在行程的 argv |
| 重啟 | `restartPolicy: Never` | runner 跑完不會在同一個 Pod 裡再接一次 |

Pod Security `restricted` 只強制執行身分、提權、系統呼叫三列與「不掛 hostPath」，少了會在建立時被拒絕；它的系統呼叫一列也接受 `Localhost`，只准 `RuntimeDefault` 是 admission 的規則。**`automountServiceAccountToken: false`、不要求延伸資源與資源上限不在 PSA 的檢查範圍：漏了 Pod 照樣跑起來，不會有任何錯誤。** 這幾項靠 admission 規則、`tests/` 的範本測試與[隔離的自我檢查](#隔離的自我檢查)把關。

有 AppArmor 的主機上，runner Pod 用這個 repo 提供的設定檔（[runner Pod 的 AppArmor 設定檔](#runner-pod-的-apparmor-設定檔)）。沒有 AppArmor 的主機上（`local` 的 OrbStack 機器的 LSM 只有 `capability,landlock,yama,bpf`），runner Pod 不寫 `appArmorProfile`。這時只少了 `/proc`、`/sys` 敏感路徑的寫入限制，由非 root、拿掉所有 capability 與 containerd 預設遮蔽的路徑涵蓋。

**核心有 AppArmor 的主機上，容器沒寫 `appArmorProfile` 時 containerd 會套它的預設設定檔，而 Ubuntu 26.04 上那份設定檔讓 job 連自己的子程序都 kill 不了。** 這種主機上 runner Pod 用這個 repo 提供的設定檔。這種主機上[隔離的自我檢查](#隔離的自我檢查)裡 kill 子程序那一項失敗時，通常代表 `gh-self-runner-runner` 沒有載入，見 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#job-在-runner-上失敗)。

### runner Pod 的 AppArmor 設定檔

有 AppArmor 的主機上，runner Pod 套用設定檔 `gh-self-runner-runner`。它由這個 repo 提供（`roles/github_runner/files/gh-self-runner-runner.apparmor`），裝成 `/etc/apparmor.d/gh-self-runner-runner`（root、`0644`）。規則照 containerd 的預設設定檔（`cri-containerd.apparmor.d`，來自 k3s 所帶 containerd 版本的 `contrib/apparmor/template.go`；2026-12-22 量到的主機是 v2.3.7），名稱換成 `gh-self-runner-runner`，加上 `abi <abi/3.0>,`，只改一處：五條限定 peer 的 `signal` 規則合成

```text
signal (send,receive),
```

`ptrace (trace,tracedby,read,readby) peer=gh-self-runner-runner,` 是 containerd 原本就有的規則，只是換成這個設定檔的名稱。

runner Pod 有自己的 PID namespace，信號只送得到同一個 Pod 裡的程序。`/sys/kernel/security/apparmor/profiles` 列出的是 `gh-self-runner-runner (enforce)`。Ubuntu 26.04 會疊加容器的標籤，所以 runner 的 job 裡 `/proc/self/attr/current` 印出的是 `gh-self-runner-runner//&unconfined (enforce)`。listener 與對帳的 Pod 仍用 containerd 的預設設定檔：兩者都不會 kill 子程序。

GIVEN 主機有 AppArmor 也有 `apparmor_parser`，WHEN 跑 `make deploy-runner`，THEN 裝上設定檔；檔案有變，或 `/sys/kernel/security/apparmor/profiles` 裡沒有這個設定檔時，用 `apparmor_parser --replace --write-cache` 載入；接著才帶著設定檔套用 admission 規則與 listener 設定。載入失敗就停下，admission 規則、listener 設定與任何 Pod 都還沒改，並印出 `apparmor_parser` 的輸出。

GIVEN 主機有 AppArmor 但沒有 `apparmor_parser`，WHEN 跑 `make deploy-runner`，THEN 在改動主機之前停下，請管理者安裝 `apparmor` 套件。

GIVEN 主機沒有 AppArmor，WHEN 跑 `make deploy-runner`，THEN 不裝檔案、不載入，listener 設定的 `appArmorProfile` 是空字串；runner Pod 跟現在一樣。

- 重跑時檔案沒變、設定檔也已載入，設定檔的 task 回報 `ok`，listener 不會因此重建。
- 主機重開機後，AppArmor 服務會從 `/etc/apparmor.d/` 重新載入設定檔。沒載入（例如被人卸載）時，runner Pod 起不來，走現有的重試與 `pod_retries_exhausted`；重跑 `make deploy-runner` 就會再載入。
- 規則是某個時間點的 containerd 預設設定檔的複本。**有 AppArmor 的主機上 k3s 換了版本，包括共用叢集由別人升級時，管理者 MUST 拿 containerd 產生的規則跟 `gh-self-runner-runner` 比對，並重跑[隔離的自我檢查](#隔離的自我檢查)**（步驟見 [主機的 k3s 變更之後](../operations/runner-pool.zh-TW.md#主機的-k3s-變更之後)）；否則 containerd 之後新加的限制，runner Pod 不會有，自我檢查也抓不到。

### 資源上限

`ci-runners` 的 ResourceQuota `ci-runners` 管 namespace 裡所有 Pod：

| 項目 | 總額 | 設定 |
|---|---|---|
| `limits.cpu` | 40500m | `github_runner_quota_cpu_millicores` |
| `limits.memory` | 41472Mi | `github_runner_quota_memory_mib` |
| `requests.ephemeral-storage` | 41040Mi | `github_runner_quota_ephemeral_storage_requests_mib` |
| `limits.ephemeral-storage` | 512192Mi | `github_runner_quota_ephemeral_storage_limits_mib` |
| `pods` | 22 | `github_runner_quota_pods` |

每個 Pod 的 requests 與 limits：

| Pod | CPU requests／limits | 記憶體 requests／limits | ephemeral-storage requests／limits |
|---|---|---|---|
| runner（最多 20 個） | 500m／2000m | 1024Mi／2048Mi | 2Gi／25Gi |
| listener | 100m／200m | 128Mi／256Mi | 64Mi／128Mi |
| 對帳 | 50m／300m | 64Mi／256Mi | 16Mi／64Mi |

20 個 runner、listener 與對帳的 limits 合計剛好是 40500m、41472Mi，Pod 數 22。這是 `group_vars/all/` 的預設值；各環境的硬上限與 quota 在 `inventories/<環境>/group_vars/<環境>.yml` 覆寫。**記憶體 limits 合計通常超過節點的實體記憶體，quota 不擋超賣**：節點上其他 Pod 靠 Guaranteed QoS、PriorityClass、Memory QoS 與節點使用率的降載保護，放不下的 runner Pod 停在 Pending 等（[job 的狀態與名額](#job-的狀態與名額)）。runner 的 requests 與 limits 寫在 `pod.go` 的常數，也寫在 `group_vars/all/github_runner.yml` 的 `github_runner_pod_resources` 供總額計算，兩邊要一起改。runner 的記憶體 requests 貼近實測的尖峰 886Mi：記憶體吃緊時，kubelet 先趕「用量超過 requests 最多」的 Pod。

`local`（8 核、約 8 GiB 記憶體、磁碟剩約 17 GiB 的 OrbStack 機器）在 `inventories/local/group_vars/local.yml` 覆寫：

| 值 | `local` | 理由 |
|---|---|---|
| 硬上限 `github_runner_max_runners` | 2 | 每個 runner 的記憶體 limits 2048Mi，兩個就佔掉 4 GiB |
| quota | cpu 4500m、記憶體 4608Mi、ephemeral-storage requests 4176Mi、limits 51392Mi、Pod 4 | 2 個 runner 加 listener 與對帳剛好的合計 |
| `perRepoMax` | 2 | 不能超過硬上限 |
| `capacityMin` | 1 | 最小值等於硬上限時名額永遠不動，本機就看不到節點使用率的降載 |

ephemeral-storage 的 limits 合計比磁碟大：每個 runner 的 25Gi 寫在 `pod.go`，不能只改 `local`。一個 job 寫滿磁碟時由 kubelet 的驅逐處理。

- playbook 在套用前把「硬上限個 runner 加 listener 加對帳」的 CPU、記憶體、ephemeral-storage 合計與 Pod 數算一遍，超過總額就停下。**ResourceQuota 擋的是新 Pod：超過總額時，多出來的 runner Pod 只是建不起來，listener 記 `pod_create_failed`，不會有任何東西停下來。**
- listener 的 Deployment 用 `Recreate`：20 個 runner、listener、對帳都在時 Pod 數已滿，RollingUpdate 多出來的那一個 Pod 會被 quota 擋住。
- runner、listener、對帳都用 PriorityClass `ci-runner-low`：值 `-100`，比沒設 PriorityClass 的 Pod（0）低，`preemptionPolicy: Never`。節點資源不夠時 runner Pod 停在 Pending 等，不搶佔其他 Pod；kubelet 因記憶體吃緊要趕 Pod 時，同樣超用 requests 的情況下先趕 CI。kernel 的 OOM killer 不看 PriorityClass，看的是 QoS，見[資源保護](k3s-host.zh-TW.md#資源保護)。
- runner Pod 是 Burstable，kubelet 的 Memory QoS 替它設 `memory.high = request + 0.9 x (limit - request)`：記憶體逼近上限時先被拖慢，超過 `memory.max` 仍會被 OOM kill，那個 job 失敗。
- 一個 job 寫超過 ephemeral-storage 的 limit 或 emptyDir 的 `sizeLimit` 時，kubelet 逐出那個 Pod。上限值是暫定，還沒依 nodefs 與資料目錄是否同一顆磁碟重訂。

### runner Pod 的網路

NetworkPolicy `ci-runner-public-egress-only` 選中所有 runner Pod（label `app.kubernetes.io/name: ci-runner` 與 `app.kubernetes.io/component: runner`）。`ci-runners` 沒有預設拒絕的 NetworkPolicy，沒被選中的 Pod 網路完全不受限，所以 admission 規則 `ci-runner-pod-template` 要求 listener 建的 Pod 帶齊這兩個 label，`tests/test_runner_admission.py` 鎖住 admission 檢查的 label 涵蓋 podSelector 的每一個鍵與值：

- 不接受任何 ingress。
- egress 只允許公網位址：`0.0.0.0/0` 扣掉 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`127.0.0.0/8`、`100.64.0.0/10`（`github_runner_denied_networks`）。這擋掉叢集（Pod 網段 `10.42.0.0/16`、Service 網段 `10.43.0.0/16`，含 CoreDNS、k3s API 的 ClusterIP、Loki）、主機自己的私有 IP 與區網。叢集是單一 IPv4，Pod 沒有 IPv6 位址。
- 不限 port；job 實際只用到 443（GitHub、套件來源、setup action 的下載點）與 53（公網 nameserver）。

DNS 不走叢集的 CoreDNS：runner Pod 設 `dnsPolicy: None`，nameserver 只有 `1.1.1.1`、`8.8.8.8`（`github_runner_nameservers`，`pod.go` 裡也寫了一份），沒有 search domain。nameserver 只能是公網位址，私有位址會被上面的 egress 規則擋掉，job 會查不到任何名稱。代價是 job 查不到叢集的 Service 名稱與區網的主機名稱。

listener 與對帳各有自己的 NetworkPolicy，不受上面這條影響：

| NetworkPolicy | 選中 | egress |
|---|---|---|
| `ci-listener-egress` | listener | `<節點 IP>/32` 的 TCP 6443（kube API）與 10250（kubelet）；兩個公網 nameserver 的 53；公網（同樣扣掉私有網段）的 TCP 443 |
| `ci-reconcile-egress` | 對帳 | 兩個公網 nameserver 的 53；公網的 TCP 443 |

兩者都不接受 ingress，DNS 也是 `dnsPolicy: None` 加公網 nameserver。節點 IP 是部署時讀的；主機換 IP 之後要重跑 `make deploy-runner`，不然 listener 連不到 kube API 與 kubelet。

### job 之間剩下的風險

每個 job 一個新 Pod，`_work`、快取與容器檔案系統都不跟之前的 job 共用，runner 的 JIT 設定只能接一個 job、跑完就註銷。剩下的風險：

- 被服務 repo 的任何 admin 都能透過 PR 讓自己改過的 workflow 跑在同一池 runner 上。隔離做到位的話，拿不到叢集 API、Secret、docker 與區網，但能連外、用到 Pod 資源上限內的 CPU 與記憶體、佔用共用池的名額。
- runner 上的綠燈只代表「在這個 Pod 上跑過」，不能當成安全審核的依據。
- repo 層級的 scale set 無法限制哪支 workflow 能用。

### workflow 的測試擋住什麼

`tests/test_ci_workflow.py` 讀這個 repo 的 `.github/workflows/` 與 `examples/consumer-workflows/` 的 YAML。判斷「會不會跑在 self-hosted」用允許清單：`runs-on` 的字面值是 `ubuntu-latest` 的 job 才算 GitHub-hosted，其他寫法（含運算式、`vars.`、matrix、只寫 scale set 名稱、`[ubuntu-latest]`、`ubuntu-24.04`）一律當成可能是 self-hosted。下列任一情況測試失敗：

- `.github/workflows/` 裡任何 job 的 `runs-on` 不是字面值 `ubuntu-latest`，或用 `uses:` 呼叫 reusable workflow；任何 workflow 出現 `CI_SELF_HOSTED` 或 scale set 名稱。例外是 `compatibility.yml`：它的 job 也可以用字面值 `ubuntu-24.04` 與 `macos-latest`，而且不能引用 secret，任何層級都不能有 `write` 權限。`ci.yml` 與 `release.yml` 仍然只能用 `ubuntu-latest`。
- `examples/consumer-workflows/` 裡可能是 self-hosted 的 job：
  - 生效的 `permissions`（job 沒寫就看 workflow 層級；兩層都沒寫也算，因為那時生效的是 repo 預設值）有任何 `write`，或是 `read-all` 以外的字串；
  - 引用 secret，包括 `secrets.X`、`secrets['X']`、`toJSON(secrets)`，也包括經過 workflow 層級的 `env`；
  - 用 `uses:` 呼叫 reusable workflow；
  - `run`、step 的 `shell` 或 job 與 workflow 的 `defaults` 裡出現 `sudo`；或 `run` 裡出現 `deploy-`，或不帶 `--syntax-check` 的 `ansible-playbook`。
- 任何 workflow 或範本的觸發條件有 `pull_request_target` 或 `workflow_run`。
- `ci.yml` 的 `pull_request.types` 不是 `opened`、`synchronize`、`reopened`、`ready_for_review`，或 `push` 不是只有 `main`；任一 job 的 `if` 不是以 draft 判斷開頭（`ci-ok` 是 `always() &&` 後面接 draft 判斷）；`make check` 有某個 target 沒有 job 在跑；`ci-ok` 的 `needs` 少了某個 job。
- `release.yml` 的 job 不在 `ubuntu-latest`、沒有 checkout `main`，或提到 `dev` 分支；建立 tag 或 Release（或有 write 權限）的 job 沒有用 `release` environment，或試算時沒有被跳過；試算時會跑的 job 引用了 environment。
- 第三方 action 沒有釘 40 碼的 commit SHA。

`ci-ok` 是唯一的 required check，判定在 `scripts/ci_ok.py`：`changes` 必須成功；每個 job 是 success，或在 PR 上因 path filter 判定沒變而 skipped（只有 `ansible`、`docs`、`agent-config`、`shell`、`go` 有 path filter；`test` 與 `hygiene` 每次都要跑）。**GitHub 把 skipped 的 required check 當成通過，所以 `ci-ok` 本身用 `always()`，非 draft 時絕不能被跳過；它若被跳過，上游的失敗就攔不住。**

這個測試是防手誤的護欄，不是隔離邊界：它只看 workflow 的字面內容，把指令藏進 `Makefile` 或 `scripts/` 就看不到；範本複製到被服務的 repo 之後，那邊的改動這裡也看不到。擋住惡意 PR 靠的是 [runner Pod 的隔離](#runner-pod-的隔離)與 [runner Pod 的網路](#runner-pod-的網路)。

### 隔離的自我檢查

被服務的 repo 放一份 `runner-selftest.yml`（範本在 `examples/consumer-workflows/runner-selftest.yml`），只能手動觸發（`workflow_dispatch`），固定跑在 `<repo>-push`，在 runner Pod 裡執行唯讀檢查。它印出檢查的項目數，每一項明確成功或失敗，任一項不符就整個 job 失敗：

- `id -u` 不是 0；`/proc/self/status` 的 `NoNewPrivs` 是 1。不呼叫 `sudo`，所以不違反 [workflow 的測試擋住什麼](#workflow-的測試擋住什麼)。
- `/var/run/secrets/kubernetes.io/serviceaccount/token` 不存在；連不上 `/var/run/docker.sock`；`/dev/nvidia0` 不存在。
- kill 得了自己的子程序。有 AppArmor 的主機上，runner Pod 用的是 `gh-self-runner-runner` 時這一項才會通過（[runner Pod 的 AppArmor 設定檔](#runner-pod-的-apparmor-設定檔)）；Ubuntu 26.04 上用 containerd 的預設設定檔會失敗。
- 連 k3s API 的 ClusterIP、CoreDNS、Loki 的 ClusterIP、主機 IP 的 6443 與 443、同網段的另一台主機都失敗；查不到 `kubernetes.default.svc.cluster.local`。k3s 的 NetworkPolicy（kube-router）用 `REJECT --reject-with icmp-port-unreachable` 擋，Pod 裡看到的是 `Connection refused`（在原本的部署環境實測），所以逾時、`Connection refused` 與封包送不出去的錯誤都算擋下。對方沒在聽也會是 `Connection refused`，因此每個目標都要先在主機上確認本來連得上。
- `/etc/resolv.conf` 的 nameserver 剛好是 `1.1.1.1 8.8.8.8`，沒有 search domain。
- `getent hosts api.github.com` 成功，連 `api.github.com:443` 成功。

輸入怎麼填見[跑隔離的自我檢查](../operations/runner-pool.zh-TW.md#跑隔離的自我檢查)。

## 憑證

### PAT 從哪裡來

`deploy_runner.yml` 在 Mac 上用 `include_vars` 讀 `inventories/<環境>/ci-runner.vault`（控制端的動作，`no_log`），值只經 Ansible 的 SSH 連線送到主機。每一把 PAT 依序找：

| 順序 | 來源 | 什麼時候用 |
|---|---|---|
| 1 | PAT 加密檔的 `listener`、`probe` 鍵 | 加密檔存在，不是 `--check`，也不是移除（`github_runner_state: absent`）。`make deploy-runner` 與 `make deploy-site` 在加密檔存在時加 `--ask-vault-pass`，vault 密碼在 playbook 一開始就問 |
| 2 | 環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT` | 加密檔不存在，或裡面沒有那一把 |
| 3 | 不回顯的提示 | 前兩者都沒有。listener 的 PAT 沒給就停下；探測的 PAT 沒給就跳過對帳 |

對帳 job 讀的是存在 `probe` 鍵底下的 PAT（沒有就用 `CI_PROBE_PAT`，再沒有就提示輸入，順序同上表）；部署透過 Ansible 變數 `github_runner_probe_pat` 把它複製進 Secret `ci-reconcile-pat`，沒有這把 PAT 就跳過對帳。這把 PAT 是 fine-grained，只涵蓋被服務的 repo，權限只有 Actions: Read-only 與 Metadata: Read-only。加密檔的鍵、環境變數、Ansible 變數與 `make ci-pat-store FOR=probe` 都沿用 v0.4.0 以前探測的名字。

`make ci-pat-store FOR=<listener|probe|both> [ENV=local]` 在 Mac 上寫加密檔（`scripts/secrets_vault.py pat-store`）：

- 先問 PAT、再問 vault 密碼，都用不回顯的終端機提示；開不了終端機就停下，不退回讀 stdin。PAT 與 vault 密碼不進 argv 與環境變數，不寫明文檔，不印在終端機。
- `listener`、`probe` 只換那一把，另一把照舊；`both` 兩把存同一個值。
- PAT 前後的空白會去掉。去掉之後是空的、不符合 classic 或 fine-grained PAT 的格式（規則是 `scripts/secrets_vault.py` 的 `PAT_RE`；中間有空白也算不符合）、vault 密碼錯、現有的加密檔解不開，或現有的加密檔有 `listener`、`probe` 以外的鍵：停下，加密檔不變，也不印出輸入的內容。
- 加密檔還不存在時，vault 密碼要輸入兩次確認，而且至少 20 個字元。寫入先寫暫存檔再改名，失敗或被中斷不會留下寫一半的檔案。
- 不碰 git：加密檔不進版控，不開分支、不 commit。
- 在行程內用 Ansible 的 `VaultLib` 加解密，沿用 [ADR-0004](../adr/0004-encrypted-secrets-in-repo-with-ansible-vault.zh-TW.md) 的做法；不呼叫 `ansible-vault` CLI，也不讀 `ANSIBLE_VAULT_PASSWORD_FILE` 或 `ansible.cfg`。

**加密檔不進 repo，加密過的也一樣：這個 repo 會公開，公開的加密檔可以被離線暴力破解。** 加密檔只在管理者的 Mac 上，Mac 壞了就沒了，所以要另外備份；沒有備份時只能在 GitHub 重建 PAT 再存一次。

### 換 PAT

PAT 到期前、權限要調整，或懷疑外洩時，照[換掉 PAT](../operations/runner-pool.zh-TW.md#換掉-pat)換：

1. 在 GitHub 建新的 PAT，用 `make ci-pat-store` 存進加密檔。
2. 跑 `make deploy-runner ENV=<環境>`。PAT 的雜湊變了，Pod 範本的 annotation `gh-self-runner/pat-sha256` 跟著變，listener 重建。
3. 確認 listener 開得了 session、接得到 job，下一筆 `reconcile_cycle` 是 `gaps: 0`。
4. 在 GitHub 撤銷舊的 PAT。

新的 PAT 部署後 listener 開不了 session 時，把加密檔換回舊的 PAT 重新部署；舊的 PAT 撤銷前都還能用。vault 密碼外洩時，除了換 vault 密碼，也照上面的步驟換新的 PAT、撤銷舊的。

### GitHub 憑證放在哪裡

| 憑證 | 在哪 | 誰讀得到 | 拿到的人能做什麼 |
|---|---|---|---|
| listener 的 PAT | Secret `ci-listener-pat` | listener 的 Pod；在主機上有 sudo、能讀 k3s 資料的人 | 以那把 token 的權限動被服務的 repo（Administration 寫入與 Actions 讀取） |
| 探測的 PAT | Secret `ci-reconcile-pat` | 對帳的 Pod；同上 | 讀被服務 repo 的 run 與 job（Actions 讀取、Metadata 讀取）；PAT 沒縮減過的話，還有它剩下的其他權限 |
| JIT 設定 | Secret `jit-<Pod 名稱>`，與那個 runner 容器的環境變數 | 那個 runner Pod 裡的 job | 冒充那台 runner 接一個 job |
| listener 與探測的 PAT | 管理者 Mac 上的 `inventories/<環境>/ci-runner.vault`（ansible-vault 加密，不進版控）與它的備份 | 有 vault 密碼的管理者；主機與 CI 都沒有 vault 密碼 | 同上兩列 |

PAT 在叢集以外只存在 PAT 加密檔，Mac 上不需要明文檔。`make hygiene-check` 擋 git 追蹤的檔案裡的 GitHub token（classic 與 fine-grained，規則在 `scripts/hygiene-check.sh`）與 ansible-vault 的加密檔，失敗時只列檔名與行號、不印 token。已經 push 出去的 PAT 當成外洩，照[換 PAT](#換-pat) 換新、撤銷舊的。

## 生命週期

### runner 版本與升版

runner 的自動更新關掉（scale set 設 `DisableUpdate`）：自動更新會在容器裡換掉執行檔，跟映像裡的版本對不上。

GIVEN `group_vars/all/versions.yml` 的 `github_runner_version` 與 `images/ci-runner/Dockerfile` 的底層映像一起調高，WHEN 管理者跑 `make deploy-bundle` 重建 runner 映像，再跑 `make deploy-runner`，THEN listener 的設定（`runnerImage`）與 admission 規則換成新映像，listener 重建；之後新建的 runner Pod 用新映像，已經在跑的 runner Pod 用舊映像跑完。工具映像（`images/ci-tools/`、`ci-scheduler/`）用同一套流程升版，listener 與對帳換成新的 tag。

GitHub 會拒絕太舊的 runner 版本（新版發布後約 30 天內要升，未對照官方文件驗證）。過了期限沒升，runner 會無法收 job，照 [runner 不能接 job 時](#runner-不能接-job-時)處理。

### runner 不能接 job 時

GIVEN 某個被服務 repo 的 `CI_SELF_HOSTED` 是 `true`，WHEN listener 起不來、session 開不了、PAT 失效、runner Pod 建不起來，或主機與 k3s 停機，THEN：

- 那個 repo 要上共用池的 job 一直排隊。
- 那個 repo 的 required check 不會出結果，直到 GitHub 的排隊逾時（24 小時，未對照官方文件驗證）把 job 取消。
- listener 掛掉、session 開不起來或 PAT 失效時，「Listener is not polling」在 20 分鐘內響，所有 repo 都閒著時也一樣。真實 job 被指派、卻沒有 runner 開始跑時，「Runner cannot pick up jobs」（`job_start_overdue`）與「Runner Pods keep failing」（`pod_retries_exhausted`）在指派後 10 到 25 分鐘響。**所有被服務的 repo 都閒著時，共用池還能 poll GitHub、卻跑不了 job（runner 映像壞了、JIT 失敗、runner 連不到 GitHub），要等到下一個真實 job 被指派才會有告警。** 規則見 [CI 的告警與 dashboard](observability.zh-TW.md#ci-的告警與-dashboard)。

PAT 到期、被撤銷，或建立者失去 repo admin 時，listener 開不了 session、發不了 JIT 設定、用 REST 也查不到排隊，CI 一直排隊。

### 回退到 GitHub-hosted

GIVEN 共用池出問題，WHEN repo admin 把那個 repo 的 `CI_SELF_HOSTED` 設成 `false`，THEN 之後觸發的 run 全部用 `ubuntu-latest`，不帶任何 scale set 標籤。不用開 PR，也不用動叢集：

```bash
gh variable set CI_SELF_HOSTED --body false --repo <owner>/<repo>
```

- 改成 `false` 而不是刪掉：組織層級若有同名的 variable，刪掉 repo 的之後會改讀組織的值。
- 切換是手動改變數，不會自動溢出到 GitHub-hosted。改變數不會讓已經排隊的 job 重新選 runner：已經排隊的 run 要取消，在正確的 commit 上重新觸發。rerun 保留原事件的 SHA 與 ref；rerun 仍帶舊的 scale set 標籤時改用新觸發。
- `runner-selftest.yml` 的 `runs-on` 不看開關，回退期間不要觸發它。

### 移除共用池

| 要做什麼 | 怎麼做 | 系統行為 |
|---|---|---|
| 拿掉一個 repo | 從 repo 清單拿掉，跑 `make deploy-runner` | listener 的設定少了那個 repo，listener 重建後不再連它的兩個 scale set。GitHub 上的兩個 scale set 不會自動刪 |
| 全部移除 | `make remove-runner ENV=<環境>`（`deploy_runner.yml -e github_runner_state=absent`） | 刪掉整個 `ci-runners` namespace（listener、對帳、runner Pod、Secret、ConfigMap 都在裡面，最多等 300 秒），再刪 PriorityClass `ci-runner-low`、ValidatingAdmissionPolicy 與 Binding `ci-runner-pod-template`、`ci-listener-secrets`、ClusterRole 與 ClusterRoleBinding `ci-listener-node-stats`。主機上有舊版留下的 AppArmor 設定檔 `/etc/apparmor.d/ci-runner` 時把它刪掉（核心有 AppArmor 而且載入過就先卸載，沒有就跳過）。`/etc/apparmor.d/gh-self-runner-runner` 也一樣：有載入就先用 `apparmor_parser --remove` 卸載，再刪掉。印出要到 GitHub 手動刪除的 scale set。最後清 Grafana 裡 CI 的內容：先刪八條告警規則，加上 `deleteRules` 列的兩個舊 uid（`ci-runner-probe-failing`、`ci-runner-probe-cycle-missing`），並確認 Grafana 已經沒有，才刪告警與 dashboard 的 ConfigMap，等 dashboard 消失後刪掉空的 `CI` 資料夾（細節見 [CI 內容怎麼部署與移除](observability.zh-TW.md#ci-內容的部署與移除)；Grafana 不存在時只警告，Grafana 還是沒有 sidecar 的舊版時停下並要求先跑 `make deploy-observability`）。不要 PAT，也不讀 PAT 加密檔、不問 vault 密碼，所以加密檔弄丟或忘了 vault 密碼時仍然能移除 |

GitHub 上的 scale set 只能用有 Administration 寫入權限的 token 刪。移除時 playbook 不碰 GitHub，由 repo admin 照[全部移除](../operations/runner-pool.zh-TW.md#全部移除)在網頁上刪。沒刪的 scale set 在沒有 listener 時不會收 job，只是留在 repo 的 Runners 頁面上。

**repo 要改成 public 之前，必須（MUST）先從共用池拿掉那個 repo。** public repo 的 fork PR 可以在 runner Pod 裡執行程式碼，而改成 public 這個動作本身不會有任何警告。部署時的 private 檢查只在跑 `make deploy-runner` 那一刻有效，之後才改成 public 的 repo 不會被擋。

## 設定

決定共用池行為的值在 `group_vars/all/github_runner.yml`（預設值）與 `group_vars/all/versions.yml`（runner 版本），各環境在 `inventories/<環境>/group_vars/<環境>.yml` 覆寫，repo 清單則設在不進版控的 `inventories/<環境>/host_vars/<主機>.yml`。每個變數與預設值列在 [`../configuration/runner-pool.zh-TW.md`](../configuration/runner-pool.zh-TW.md)。主要的幾個：

| 變數 | 預設值 | 管什麼 |
|---|---|---|
| `github_runner_repos` | `[]` | 被服務的 repo（`name`、`url`）；空的時候部署停下 |
| `github_runner_max_runners` | `20` | 硬上限（`hardMax`） |
| `github_runner_listener_settings` | 見[共用一池與 listener](#共用一池與-listener) | `capacityMin` 2、`memAvailableMinPercent` 15、`cpuMaxPercent` 80、`capacityStep` 1、`demandInterval` 15s、`usageInterval` 30s、`maxWait` 15m、`perRepoMax` 3、`repoMax` `{}`、`scaleSetPrefix` `""` |
| `github_runner_quota_*` | 見[資源上限](#資源上限) | `ci-runners` 的 ResourceQuota 總額 |
| `github_runner_pod_resources` | requests 500m、1024Mi、2048Mi；limits 2000m、2048Mi、25600Mi | 算總額用的 runner requests 與 limits（要跟 `pod.go` 一致） |
| `github_runner_nameservers` | `1.1.1.1`、`8.8.8.8` | runner Pod 的 DNS |
| `github_runner_denied_networks` | 私有、loopback、link-local 與 CGNAT 網段 | runner 的 egress 扣掉哪些 |
| `github_runner_reconcile_resources` | requests 50m、64Mi、16Mi；limits 300m、256Mi、64Mi | 對帳 Pod 的 requests 與 limits（[資源上限](#資源上限)） |
| `github_runner_version` | `2.338.2` | runner 版本（要跟 `images/ci-runner/Dockerfile` 的 `FROM` 一致） |

`github_runner_probe_timeout_minutes`、`github_runner_probe_skip_window_minutes`、`github_runner_probe_refs` 與 `github_runner_probe_default_ref` 在 v0.4.0 拿掉了，inventory 裡還有設定也會被忽略。`github_runner_probe_pat` 不改名。

## 合約

### 前提

| 項目 | 狀態 |
|---|---|
| repo 是 private、不能 fork、fork PR 不觸發 workflow | 每個被服務的 repo 都要成立；部署時只自動檢查 private |
| repo 與 environment 層級都沒有分給這些 repo 的 Actions secret | 每個被服務的 repo 都要成立，部署不檢查 |
| 改 repo variable、刪 scale set | repo admin |
| 在 Mac 上跑 `deploy_runner.yml` | 能經 SSH 登入主機、有 sudo 的管理者，加密檔與 vault 密碼在這台 Mac 上 |
| k3s 已裝好、`bundle/` 有 runner 與工具映像 | `deploy_k3s.yml` 與 `make deploy-bundle` 跑過。共用池也可以只跑 `deploy_runner.yml`，部署到已經裝好 k3s（並有 Grafana 與兩個 sidecar）的既有叢集；部署目錄由它自己建立 |
| 叢集裡可以放能管理 repo runner 的憑證 | 已接受，理由見 [`../adr/`](../adr/README.zh-TW.md) 的 ADR-0003 |
| listener 的 fine-grained PAT 被 `actions/scaleset` 接受 | 已在 `local` 驗證（見[在 `local` 實際驗證過的](#在-local-實際驗證過的)） |

fine-grained PAT 若不被 `actions/scaleset` 接受，退路是不用 scale set：每個 job 的 `runs-on` 帶一個由寫死的 job key、`github.run_id`、`github.run_attempt` 與所有 matrix 值組成的專屬標籤（**不能用 `github.job`：它在 `runs-on` 求值時是 null，同一個 run 的所有 job 會拿到同一個標籤**），listener 輪詢排隊中的 job，用 `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` 建只帶那個標籤的 runner。不改用 ARC。

### 叢集裡的物件

namespace `ci-runners` 裡的物件都帶 `gh-self-runner/managed-by: gh-self-runner`（見 [label](k3s-host.zh-TW.md#label)）：

| 物件 | 種類 | 誰負責 | 內容 |
|---|---|---|---|
| `ci-runners` | Namespace | `github_runner` role | Pod Security enforce、warn、audit 都是 `restricted` |
| `ci-runners` | ResourceQuota | `github_runner` role | 見[資源上限](#資源上限) |
| `ci-runner`、`ci-listener`、`ci-reconcile` | ServiceAccount | `github_runner` role | `ci-runner` 與 `ci-reconcile` 不掛 token |
| `ci-listener` | Role、RoleBinding | `github_runner` role | 見[權限分開](#權限分開) |
| `ci-runner-public-egress-only`、`ci-listener-egress`、`ci-reconcile-egress` | NetworkPolicy | `github_runner` role | 見 [runner Pod 的網路](#runner-pod-的網路) |
| `ci-listener-config` | ConfigMap | `github_runner` role | listener 的 `config.json` |
| `ci-listener-pat`、`ci-reconcile-pat` | Secret | `github_runner` role | 鍵 `token`；只以檔案掛給各自的 Pod |
| `jit-<runner Pod 名稱>` | Secret | listener | 鍵 `jitconfig`；ownerReference 指向那個 runner Pod，跟著 Pod 一起被回收 |
| `ci-listener` | Deployment | `github_runner` role | 1 個副本、`Recreate`，映像是工具映像，`imagePullPolicy: Never` |
| `ci-reconcile` | CronJob | `github_runner` role | label `app.kubernetes.io/component: reconcile`；見[排隊時間的對帳](#排隊時間的對帳) |
| runner，每個 job 一個 | Pod | listener | label `app.kubernetes.io/name: ci-runner`、`app.kubernetes.io/component: runner`、`gh-self-runner/managed-by`、`gh-self-runner/scale-set: <scale set 名稱>`、`gh-self-runner/job-repo`、`gh-self-runner/job-ref`（listener 沒有傳，值是空的）、`gh-self-runner/job-event`（`push` 或 `pr`），以及同名的 annotation；環境變數 `GH_SELF_RUNNER_IMAGE`（runner 映像的名稱加 tag）、`GH_SELF_RUNNER_JOB_REPO`、`GH_SELF_RUNNER_JOB_REF`、`GH_SELF_RUNNER_JOB_EVENT`；映像是 runner 映像，`imagePullPolicy: Never` |

部署會刪掉舊版的探測物件（`cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe`、`networkpolicy/ci-probe-egress`），見[部署與註冊](#部署與註冊)。

`monitoring` namespace 裡有兩份 `github_runner` 放的 ConfigMap：`grafana-dashboard-ci-runner`（CI dashboard）與 `grafana-alert-ci-runner`（八條告警規則，加上 `deleteRules` 列的 `ci-runner-probe-failing` 與 `ci-runner-probe-cycle-missing`），帶 `gh-self-runner/managed-by`，由 Grafana 的 sidecar 載入（見 [CI 內容怎麼部署與移除](observability.zh-TW.md#ci-內容的部署與移除)）。部署前會先確認 Grafana 有載入它們的 sidecar，沒有就停下。

cluster 層級的物件：PriorityClass `ci-runner-low`；ClusterRole 與 ClusterRoleBinding `ci-listener-node-stats`；ValidatingAdmissionPolicy 與 ValidatingAdmissionPolicyBinding `ci-runner-pod-template`、`ci-listener-secrets`。共用池在主機上不放任何檔案，只有在有 AppArmor 的主機上會放一個：`/etc/apparmor.d/gh-self-runner-runner`（root、`0644`），並載入核心。

GitHub 上的物件：每個 repo 兩個 repo 層級的 scale set（`<repo>-push`、`<repo>-pr`）。runner 只在跑 job 的那段時間出現在 repo 的 Runners 清單，閒置時 `gh api repos/<owner>/<repo>/actions/runners` 的 `total_count` 是 0。

**被服務的 repo 會讀 scale set 名稱與 runner Pod 的環境變數**：改了 `<repo>-push`、`<repo>-pr` 的命名規則、`scaleSetPrefix` 或 `GH_SELF_RUNNER_*` 的名稱，被服務 repo 的 `runs-on` 與快取 key 要一起改。`runs-on` 對不上時 job 永遠排隊；快取 key 讀不到變數時只是 miss，不會報錯。

### stdout 事件

listener 與對帳每一行印一個 JSON 物件，都有 `event` 與 `ts`（RFC 3339，UTC）。Grafana 的告警與 dashboard 查的事件名稱與欄位由 `tests/ci_events.py` 鎖住：對帳的所有事件；listener 的 `capacity_limit`、`slot_repo_capped`、`repo_slots`、`pod_unschedulable`、`pod_unschedulable_released`、`listener_start`、`poll_ok`、`job_start_overdue`、`pod_retries_exhausted`、`demand_read_failed`、`pod_create_failed`、`pod_failed_reclaimed` 與 `pod_pending_reclaimed`；以及還沒有程式會印的 `job_stuck`。改了事件名稱或欄位，`roles/github_runner/templates/ci-runner-alerts.yaml.j2` 與 `roles/github_runner/files/ci-runner-dashboard.json` 要一起改，否則告警會因為查不到資料而一直 Firing，或查錯欄位而一直正常。

| 事件 | 誰印 | 欄位 | 意思 |
|---|---|---|---|
| `listener_start`、`listener_stop` | listener | `repos`、`namespace`（只有 start） | 啟動與結束 |
| `reconciled` | listener | `scale_set`、`pods`、`assigned`、`running`、`available`、`acquired`、`registered_runners`、`busy_runners`、`idle_runners` | 啟動對帳完成，每個 scale set 一筆，帶 session 的初始統計 |
| `session_conflict_retry` | listener | `scale_set`、`attempt`、`retry_in`、`error` | 開 session 遇到 409，退避後重試 |
| `session_open_failed`、`session_open_giving_up` | listener | `scale_set`、`attempt` 或 `attempts`、`error` | 開 session 失敗；同一個 scale set 失敗 3 次後放棄並結束程序 |
| `session_close_failed` | listener | `scale_set`、`error` | 結束時關 session 失敗 |
| `poll_failed` | listener | `scale_set`、`error`、`fatal` | long-poll 失敗；`fatal: true` 代表連續 6 次、程序結束 |
| `demand_read_failed`、`demand_rate_limited`、`demand_snapshot_expired` | listener | `repo`、`error`（expired 是 `age_seconds`） | 用 REST 讀排隊失敗、被 rate limit 暫停、上一次的排隊清單超過 5 分鐘而作廢 |
| `capacity_limit` | listener | `from`、`to`、`usage_ok` | 名額上限改變 |
| `capacity_sent` | listener | `scale_set`、`from`、`to` | 這個 scale set 的 long-poll 帶的 capacity 跟上一次不同；`to` 是送給 GitHub 的值（[job 的狀態與名額](#job-的狀態與名額)） |
| `jobs_available` | listener | `scale_set`、`available` | GitHub 回報這個 scale set 有可用的 job，實測時 repo 層級的 scale set 不會這樣回報 |
| `slot_granted` | listener | `repo`、`scale_set`、`job_id`、`priority`、`queue_seconds` | 分出一個名額 |
| `slot_repo_capped`、`repo_slots` | listener | `repo`、`held`、`cap`（`repo_slots` 另有 `limit`） | repo 用滿上限而沒分到名額；每個 repo 的佔用、上限與名額上限（[每個 repo 的上限](#每個-repo-的上限)） |
| `pod_created`、`pod_create_blocked`、`pod_create_failed` | listener | `scale_set`、`pod`（blocked 另有 `reason`、`pods`；failed 另有 `quota_rejected`、`error`） | 建 runner Pod 成功、到硬上限不再建、建失敗 |
| `pod_failed_reclaimed`、`pod_pending_reclaimed`、`pod_retries_exhausted` | listener | `scale_set`，加上 `pod`（回收）或 `failures` 與 `hint`（停建） | 回收 Failed 或卡在 Pending 的 Pod；連續失敗 3 次後停建 |
| `pod_unschedulable`、`pod_unschedulable_released` | listener | `scale_set`、`pod`（另有 `pending_seconds`） | 節點放不下的 Pod 等滿 30 分鐘，之後每 30 分鐘一筆；放不下的 Pod 因為 job 已被取消而刪掉 |
| `pod_delete_failed` | listener | `pod`、`error` | 刪 Pod 失敗 |
| `pod_list_failed` | listener | `error` | 列 Pod 失敗 |
| `job_started`、`job_completed` | listener | `scale_set`、`runner`、`job_id`（結束時另有 `result`） | GitHub 通知 job 開始與結束 |
| `job_queue_time`、`job_cancelled_before_start`、`reconcile_gap` | 對帳 | 見 `tests/ci_events.py` | 見[排隊時間的對帳](#排隊時間的對帳) |
| `poll_ok` | listener | `scale_set`、`assigned`、`running`、`available`、`acquired`、`registered_runners`、`busy_runners`、`idle_runners` | long-poll 沒出錯地回來；啟動後第一次印，之後每個 scale set 最多每 5 分鐘印一次 |
| `job_start_overdue` | listener | `scale_set`、`job_id`、`waited_seconds` | 指派給這個 scale set 的 job 在 10 分鐘內沒有 `JobStarted` 也沒有 `JobCompleted`；還在等就每 10 分鐘再印一次 |
| `reconcile_cycle` | 對帳 | `repos`、`gaps` | 一次對帳跑完；被中斷的那次不印 |

JIT 設定與 PAT 不會出現在任何事件裡：listener 不把它們放進事件欄位，錯誤訊息裡的 JIT 設定換成 `[redacted]`；對帳的事件裡含有 token 的字串整個換成 `[redacted]`。

## 驗證到哪裡

共用池在 `local`（Mac 上 OrbStack 的 arm64 機器，映像是 amd64、靠 Rosetta 執行）從零完整部署過一次（2026-12-18），2026-12-21 升級到 v0.4.0（`make deploy-runner ENV=local`，`main` 的 952fb6f，工具映像 `gh-self-runner-tools:3e09895c3a53`），探測換成對帳；同一天再升級到 `main` 的 b2ecd87（工具映像 `gh-self-runner-tools:22055b1a569d`），job 開始改用 job ID 對回指派。驗證用的 repo 是一個 private repo，也只服務它一個。2026-12-22 在一台原生 amd64 主機上部署過一次 `v0.4.1`，跑隔離的自我檢查，當天又移除（見[在原生 amd64 主機上驗證到的](#在原生-amd64-主機上驗證到的)）；目前還沒有主機服務其他 repo。下面提到探測的紀錄都是升級前做的。

### 測試鎖住的部分

- `ci-scheduler` 的 Go 測試鎖住 listener 的挑選、名額、repo 上限、Pending 的處理、對帳、事件與 runner Pod 的範本（含一個 property test：隨機事件下，交出去的 capacity 不超過 repo 的上限與硬上限，超過上限的 job 只來自 GitHub 自己超出 capacity 的指派，job 結束與下一個指派在同一則訊息、刪掉的 Pod 停在 Terminating 時也一樣；以及 `runner-pod.golden.json`），以及對帳（窗口對齊、去重、共用池 label 的篩選、`reconcile_gap`、`reconcile_cycle`）。
- `tests/` 用 jinja2 render 模板、求值條件式，鎖住 quota 與 `validate.yml` 的加總（`tests/test_github_runner.py`）、admission 規則的 CEL（`tests/test_runner_admission.py`、`tests/test_listener_secret_admission.py`）、listener 與對帳的模板、PAT 的讀法與 `make ci-pat-store`（`tests/test_ci_pat_vault.py`）、workflow 的護欄（`tests/test_ci_workflow.py`）。
- `ci-scheduler/` 的非測試檔出現 `/dispatches`、`/cancel`、`/force-cancel` 或 `/rerun`，或 `internal/ghrest` 用了 `GET` 以外的 method，有一個 Go 測試（`ci-scheduler/internal/ghrest/readonly_guard_test.go`）會失敗；對帳在 HTTP 測試伺服器上完整跑過 2 個 repo，期間收到任何非 `GET` 請求就失敗；同一個測試確認其中一個 repo 失敗的那次會印出帶 `repos` 與 `gaps` 的 `reconcile_cycle`，設定測試確認 `RECONCILE_REPOS` 帶 `@ref` 會被拒絕（`ci-scheduler/cmd/reconcile/main_test.go`）；controller 測試鎖住 `poll_ok` 與 `job_start_overdue`（`ci-scheduler/internal/controller/health_test.go`）；模板測試鎖住 CronJob `ci-reconcile`、舊探測物件的刪除，以及 `ci-reconcile-pat` 的值來自 `github_runner_probe_pat`（`tests/test_ci_reconcile.py`、`tests/test_ci_pool_wiring.py`）。
- `make ansible-check` 對每個環境（`local` 與 `server`）的範例 inventory 跑 syntax-check 與 ansible-lint（production profile）。

### 在 `local` 實際驗證過的

- `make deploy-site ENV=local` 從乾淨的機器跑完 `failed=0`，第二次只有兩個 PAT 的 Secret 是 changed。
- fine-grained PAT 被 `actions/scaleset` 接受，listener Running，驗證 repo 的兩個 scale set 都有 `reconciled`。
- listener 用自己的身分讀得到節點使用率：`capacity_limit` 從 1 加到 2，`usage_ok` 是 `true`。
- `CI_SELF_HOSTED` 是 `true` 時，push 的 `lint` 在 `<repo>-push-*` 的 runner 上跑完並成功，`setup-python`、`setup-terraform` 在 runner 映像裡都能用；PR 的 `lint` 被派到 `<repo>-pr-*` 的 runner（沒等它跑完）。改成 `false` 之後，push 的 job 全部在 `ubuntu-latest`。
- 探測（v0.4.0 升級前）：有真實 job 時是 `covered`；沒有時 `probe_sample` 是 `success`、接著出現 `probe_run_deleted`，到 GitHub 上查那個 run 回 404。每一輪開頭的殘留 run 掃描用探測的 PAT 列得到 run，三輪都沒有 `probe_stale_sweep_failed`。
- 排隊時間的對帳（2026-12-18）：同一個 push 的 `smoke`（`ubuntu-latest`，14:41:14 開始）沒有被報告，`lint`（`<repo>-push`，14:41:33 開始）由 14:45 那一輪報告（窗口 `[14:40, 14:45)`），14:50 那一輪沒有重複報 `lint`，只報 14:48:19 開始的 `ci-ok`。真實 API 回的 job `labels` 就是 scale set 名稱。
- `runner-selftest.yml` 16 項全部通過（非 root、NoNewPrivs、沒有 ServiceAccount token、連不上 docker.sock、kill 得了子程序、連不上叢集與主機、DNS 只用公網 nameserver）。
- v0.4.0 升級前，Grafana 的 `CI` 資料夾有 dashboard「CI runner」與 5 條告警規則，規則的 health 都是 `ok`；dashboard 的 12 個查詢都不報錯。排隊時間、探測、名額這幾類有資料，失敗、取消、被 repo 上限擋下這三類在當時沒有事件，計數是 0。
- `make remove-runner ENV=local` 刪掉 `ci-runners`、PriorityClass `ci-runner-low`、兩條 admission 規則與 binding、ClusterRole 與 ClusterRoleBinding `ci-listener-node-stats`，也清掉 Grafana 裡 CI 當時版本的五條告警規則、dashboard 與兩份 ConfigMap（Grafana 這段在 `local` 驗到哪裡見[觀測元件的驗證](observability.zh-TW.md#驗證到哪裡)）。
- v0.4.0 升級（2026-12-21）：升級後 `cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe` 與 `networkpolicy/ci-probe-egress` 都是 NotFound，CronJob 與 ServiceAccount `ci-reconcile`、Secret `ci-reconcile-pat`、NetworkPolicy `ci-reconcile-egress` 都在。
- 對帳 Job `ci-reconcile-29963835` 花 5 秒跑完（05:15:00Z 開始、05:15:05Z 結束），`activeDeadlineSeconds` 是 240 秒，印出 `{"event":"reconcile_cycle","gaps":0,"repos":1}`。探測的 PAT 在升級前已經在 GitHub 上縮減成只有 Actions: Read-only 與 Metadata: Read-only，所以這次用的是縮減後的 token。用 `ci-reconcile-pat` 裡的 token 讀 run 回 200，取消驗證 repo 一個已經結束的 run 回 403（`Resource not accessible by personal access token`）。
- listener 在 05:11:08Z 與 05:16:10Z（相隔 5 分鐘）替驗證 repo 的兩個 scale set 都印了 `poll_ok`，`assigned` 是 0、`running` 是 0。
- 升級後驗證 repo 沒有新的 `workflow_dispatch` run；最後一個（01:45:03Z）是升級前探測觸發的。
- 升級後 Grafana 的 provisioning API 列出八條 CI 告警規則，狀態都是 inactive、health 都是 `ok`；`ci-runner-probe-failing` 與 `ci-runner-probe-cycle-missing` 回 404（細節見[觀測元件的驗證](observability.zh-TW.md#驗證到哪裡)）。
- 升級後對帳從 05:15 到 08:10 每 5 分鐘印一次 `reconcile_cycle`（36 輪，沒有缺），`gaps` 都是 0；05:25 到 05:35 之間替驗證 repo 的五個真實 job 印了 `job_queue_time`，`queue_seconds` 從 17 到 39。
- 沒有探測的 PAT 時部署（`-e github_runner_probe_pat=`，提示直接按 Enter），叢集上有 08:28 建的四個探測物件替身：部署後四個都是 NotFound，`ci-reconcile` 與 `ci-reconcile-pat` 沒變（05:10 建立、映像相同，08:30 那輪照常排程）。
- listener 縮到 0 個時的「Listener is not polling」：10 分鐘（08:13:54 到 08:24:04）一直是 Normal；25 分鐘（08:36:15 到 09:01:15）在 08:56:00 對兩個 scale set 都響了，也就是最後一筆 `poll_ok`（08:35:05）之後 20 分鐘，09:03:00（第一筆 `poll_ok` 09:02:16 之後一分鐘） 回到 Normal。
- 升級到 b2ecd87 後，一個在 `<repo>-push` 上 sleep 12 分鐘的 job（07:41 開始、07:53 結束），`job_started` 與 `job_completed` 帶的是同一個 `job_id`（GUID）；07:51:11 已經指派超過 10 分鐘，`poll_ok` 顯示 `assigned` 1、`running` 1，沒有印 `job_start_overdue`。八條 CI 告警規則都維持 inactive、health `ok`。修正前每一筆 `job_started` 與 `job_completed` 的 runner request ID 都是 0。

### 在原生 amd64 主機上驗證到的

2026-12-22，`v0.4.1`，原生 amd64 主機：Ubuntu 26.04.1、kernel `7.0.0-43-generic`、LSM `lockdown,capability,landlock,yama,apparmor,bpf,ima,evm`、`kernel.apparmor_restrict_unprivileged_userns=1`、k3s `v1.37.3+k3s1`。叢集與 Grafana 由別的 repo 安裝，只跑了 `deploy_runner.yml`；只服務驗證用的 repo。

- `make deploy-runner` 第一次停在匯入映像，因為 `/var/lib/gh-self-runner/airgap` 不存在（這些目錄由 `deploy_k3s.yml` 建立，[#93](https://github.com/libterty/GH-Self-Runner/issues/93)）；手動建好同樣的目錄（root、`0700`）後跑到 `failed=0`。listener 對兩個 scale set 都印出 `reconciled` 與 `poll_ok`，沒有 `session_conflict_retry`；Grafana 多了 `gh-self-runner-ci` folder，裡面有 dashboard 與八條規則，另一份 provisioning 檔在別的 folder 留下的同 uid 規則也搬了進來。
- seccomp `RuntimeDefault` 擋得住呼叫：runner Pod 裡 `/proc/self/status` 是 `Seccomp: 2`，`keyctl(KEYCTL_GET_KEYRING_ID, KEY_SPEC_SESSION_KEYRING, 0)` 回傳 `-1 EPERM`（keyctl 不需要 capability，AppArmor 也不管它）。
- 隔離的自我檢查：16 項有 1 項失敗，跑了兩次都一樣：「Can kill its own child process」。runner 容器的 AppArmor 標籤是 `cri-containerd.apparmor.d//&unconfined (enforce)`，也就是 containerd 的預設設定檔。其他項目全部通過。
- `make remove-runner` 刪掉了共用池，以及那個 Grafana 裡的 CI folder、規則與 dashboard。

同一天、同一台主機，`main` 在 `0f3e4ba`（containerd `v2.3.7-k3s1`），[runner Pod 的 AppArmor 設定檔](#runner-pod-的-apparmor-設定檔)與部署目錄的修正（[#93](https://github.com/libterty/GH-Self-Runner/issues/93)）合併之後（[#50 的留言](https://github.com/libterty/GH-Self-Runner/issues/50#issuecomment-7941378078)）：

- `make deploy-runner` 偵測到 AppArmor，裝上 `/etc/apparmor.d/gh-self-runner-runner`（root、`0644`）並載入（`/sys/kernel/security/apparmor/profiles` 裡有 `gh-self-runner-runner (enforce)`）。listener 設定是 `appArmorProfile: gh-self-runner-runner`；runner Pod 在 Pod 層有 `appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}`，容器上沒有。
- 隔離的自我檢查：`Checked 16 items, 0 failed`，包括「Can kill its own child process」。runner 容器的標籤是 `gh-self-runner-runner//&unconfined (enforce)`。seccomp 照樣以 `EPERM` 擋下 `keyctl`。
- 在真的 apiserver 上試 admission（`kubectl create --dry-run=server --as=system:serviceaccount:ci-runners:ci-listener`）：合法的 Pod 通過；沒寫設定檔、`RuntimeDefault`、別的 `Localhost` 設定檔、容器層的設定檔、帶 `container.apparmor.security.beta.kubernetes.io/` annotation，各自被 `ci-runner-pod-template` 擋下，訊息是該條規則的訊息。
- 第二次 `make deploy-runner`：安裝的 task 是 `ok`，載入的 task 跳過；只有兩個 PAT 的 Secret 是 changed。
- `make remove-runner`：設定檔用 `apparmor_parser --remove` 卸載、檔案刪掉；namespace 與 admission 規則都不在了。
- `local`（沒有 AppArmor）：沒有裝設定檔，listener 設定是 `appArmorProfile: ""`，runner Pod 沒有 `appArmorProfile`，自我檢查 `0 failed`。

### 還沒驗證的

- Ubuntu 26.04 以外有 AppArmor 的版本（例如 Ubuntu 24.04）：還沒試過。
- 有 AppArmor 卻沒有 `apparmor_parser` 的主機在任何改動前停下：只靠讀程式碼推論（`tests/test_runner_apparmor.py`），沒有在真的主機上跑過。
- `apparmor_parser` 載入設定檔失敗時在 admission 規則之前停下：只靠讀程式碼推論（`tests/test_runner_apparmor.py`），沒有在真的主機上跑過。
- 失敗、取消、被 repo 上限擋下這三類事件發生時，dashboard 的計數畫得對不對。
- 拿掉 Actions 讀取時 listener 的 log 出現 `demand_read_failed`。
- 用 runner、listener、對帳各自的身分試越權（讀別人的 Secret、exec、attach、`nodes/proxy`、跨 namespace、建立範本以外的 Pod、取消一般 CI run）都被拒絕。`runner-selftest.yml` 只從 runner 裡面檢查，不涵蓋 listener 與對帳的身分。
- 移除後刪 GitHub 上的 scale set：是手動步驟，沒有實測。
- 在分出名額之後、GitHub 指派之後、Pod 建立被 quota 擋下、Pod 停在 Pending、runner 起來前被取消這幾個位置讓 listener crash：重啟後不重複建 runner、不重複佔名額，job 不會無聲遺失，名額不會永久洩漏。
- 同一個 scale set 同時有多個 job 排隊、capacity 一次加 1 時，GitHub 先指派最舊的 job。
- 一個 job 寫超過 ephemeral-storage 的 limit 時被逐出，節點沒有進入 DiskPressure。
- 排隊時間與 Rosetta 下的執行效能：`local` 只驗能不能動。
- 告警「Runner cannot pick up jobs」（`job_start_overdue`）、「Runner Pods keep failing」（`pod_retries_exhausted`）、「Listener cannot read the queue」與「Reconcile is not running」真的響：`local` 上沒有製造故障。事件由 controller 與對帳的測試涵蓋，規則由 `tests/test_ci_runner_alerts.py` 涵蓋（[觀測元件的驗證](observability.zh-TW.md#驗證到哪裡)）。
- GitHub 的 dispatch、rerun、delete 端點是否都拒絕只有 Actions 讀取的 PAT；cancel 已經驗過（待確認，見[權限分開](#權限分開)）。
