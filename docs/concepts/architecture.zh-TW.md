[English](./architecture.md) | **繁體中文**

# CI runner 共用池的架構

給要改被服務 repo 的 workflow、要加 repo，或 CI 卡住時想知道發生什麼事的工程師。讀完能回答：job 跑在哪、名額怎麼分、為什麼會排隊、出事時去哪看。現況以 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md) 為準，這份跟 spec 不一致時照 spec。

## 全景

![全景：job 跑在主機上的 k3s，跟 GitHub 的連線都由叢集往外發起](../images/ci-runner-architecture/ci-runner-overview.svg)

圖：listener、runner Pod、對帳各自往外連 GitHub。兩把 PAT 以檔案掛給 listener 與對帳，`jit-` Secret 以環境變數交給 runner。JSON 事件經 Alloy 進 Loki，Grafana 只查 Loki。

- **listener、runner、對帳都是自己往外連 GitHub，GitHub 不會連進叢集。** 沒有 webhook，網路只放行往外連。
- 每個 repo 兩個 scale set，名稱同時是 `runs-on` 唯一的標籤。push 與 `workflow_dispatch` 進 `<repo>-push`，其他事件進 `<repo>-pr`。這個對應寫在被服務 repo 的 workflow 裡（範本在 [`examples/consumer-workflows/`](../../examples/consumer-workflows/)）。寫錯時 listener 檢查不到，job 照樣跑，只是進到另一級。
- 目前服務幾個 private repo（清單在不進版控的 host_vars，見 [repo 清單](../configuration/inventory.zh-TW.md#repo-清單)），整套部署過的環境只有 `local`（Mac 上 OrbStack 的 arm64 機器）。原生 amd64 主機上只把共用池部署到既有的 k3s 叢集過（[驗證紀錄](../spec/ci-runner.zh-TW.md#在原生-amd64-主機上驗證到的)），這種主機的範例環境 `server` 還沒部署過。叢集是單節點，所以 spec 與 NetworkPolicy 裡的「節點 IP」就是這台主機的 IP。共用池由 `deploy_runner.yml` 部署，`site.yml` 最後也會跑它。
- listener 與對帳各用一把 GitHub PAT；對帳那把仍以 `probe` 的名字存放。`make ci-pat-store` 把兩把加密存在管理者 Mac 上的 `inventories/<環境>/ci-runner.vault`（不進 repo）。部署時在 Mac 上解密，經 Ansible 的 SSH 連線送到主機，分別放進 Secret `ci-listener-pat` 與 `ci-reconcile-pat`。見 [`../configuration/secrets.zh-TW.md`](../configuration/secrets.zh-TW.md)。
- listener 與對帳把每個動作印成一行 JSON，Alloy 收進 Loki；dashboard `ci-runner` 與告警都只查 Loki。告警不寄信也不送 Slack，只在 Grafana 的告警頁看得到。dashboard 與告警規則跟共用池一起由 `deploy_runner.yml` 放進 Grafana（`monitoring` 裡帶 label 的 ConfigMap，由 Grafana 的 sidecar 收進去），`make remove-runner` 會把它們連同 `CI` 資料夾一起清掉。

細節見[共用一池與 listener](../spec/ci-runner.zh-TW.md#共用一池與-listener)與 [`../spec/observability.zh-TW.md`](../spec/observability.zh-TW.md#ci-的告警與-dashboard)。

## 一個 job 的一生

![一個 job 的一生：從排隊到 runner Pod 被刪掉](../images/ci-runner-architecture/ci-runner-job-lifecycle.svg)

圖：每一格放在做這件事的一方底下。狀態依序是 queued、granted、assigned、provisioning、running、terminal；Pod 從 API server 消失後才釋放名額。

- listener 只決定名額加給哪個 scale set，同一個 scale set 裡先跑哪個 job 由 GitHub 決定。capacity 是 0 時 GitHub 什麼都不送，job 就留在 GitHub 排隊。
- runner Pod 的名稱就是 GitHub 上看到的 runner 名稱（例如 `example-repo-push-d5703`）。runner 只在跑 job 時出現在 repo 的 Runners 清單，閒置時清單是空的。
- `runs-on` 寫了不存在的 scale set 名稱時，沒有 listener 連著它，推論 job 會一直排隊到 GitHub 的排隊逾時（未實測）。
- 名額在 Pod 從 API server 消失之後才釋放。卡在 Terminating 的 Pod 目前不會被強制刪除，會一直佔著名額。

細節見[共用一池與 listener](../spec/ci-runner.zh-TW.md#共用一池與-listener)。

## 名額怎麼分

![名額怎麼分：整池最多 20 個，每個 repo 最多 3 個](../images/ci-runner-architecture/ci-runner-slots.svg)

圖：左邊是名額上限每 30 秒怎麼依節點使用率調整，右邊是每空出一個名額時怎麼挑下一個 job。數字是預設值，`local` 環境把硬上限、`capacityMin` 與 `perRepoMax` 覆寫成 2、1、2（`inventories/local/group_vars/local.yml`）。

- **20 是整池的硬上限（`github_runner_max_runners`），所有 repo 合計。** 每個 repo 另有自己的上限 `perRepoMax`（預設 3，可以用 `repoMax` 逐 repo 覆寫）。用滿的 repo 就算池裡還有空名額也不會再拿到。目前只服務一個 repo，所以同時最多 3 個 runner。
- 實際能用的是名額上限，listener 依節點的使用率在 `capacityMin`（2）到 20 之間調，剛啟動時是 2。每 30 秒讀一次使用率：可用記憶體低於 15% 直接降到 2，CPU 使用率高於 80% 減 1，都沒超過就加 1。讀不到使用率時降到 2。用量來自 kubelet 的 `/stats/summary`，分母是 Node 物件的容量。
- 會排隊的常見原因：名額都被佔走、repo 用滿自己的上限、節點使用率把上限壓低、push 一直進來讓 PR 等，或 Terminating 的 Pod 還佔著名額。PR 的 job 排隊超過 `maxWait`（15 分鐘）之後，下一個空出的名額先給它；沒有名額空出來時仍會繼續等。
- 降上限只停止分新的名額，不刪正在跑的 runner。
- 門檻、步距、`perRepoMax` 與 `maxWait` 都是暫定值，設在 `group_vars/all/github_runner.yml` 的 `github_runner_listener_settings`。每個值列在 [`../configuration/runner-pool.zh-TW.md`](../configuration/runner-pool.zh-TW.md#listener-的設定)。

細節見[共用一池與 listener](../spec/ci-runner.zh-TW.md#共用一池與-listener)、[每個 repo 的上限](../spec/ci-runner.zh-TW.md#每個-repo-的上限)與[資源上限](../spec/ci-runner.zh-TW.md#資源上限)。

## 權限與隔離

![權限與隔離：三個身分各能做什麼，誰在擋](../images/ci-runner-architecture/ci-runner-permissions.svg)

圖：上半是 listener、runner、對帳三個身分能做與不能做的事，下半是擋住它們的 admission 規則、Pod 設定與 NetworkPolicy。

- 可能跑在共用池的 job **不得**部署、執行 `sudo`、引用 secret，生效的 `permissions` 也不能有 `write`。這個 repo 的 `tests/test_ci_workflow.py` 用這套規則檢查 [`examples/consumer-workflows/`](../../examples/consumer-workflows/) 的範本。被服務的 repo 要自己守住這些規則；它們是防手誤的護欄，不是隔離邊界。
- listener 能建 Pod，就等於能讓 Pod 掛載同 namespace 的任何 Secret，所以 `ci-runner-pod-template` 把它建的 Pod 鎖在固定範本。Pod Security `restricted` 不檢查 `automountServiceAccountToken` 與資源上限，漏了的 Pod 照樣跑得起來，這個缺口靠 admission 規則、`tests/` 的範本測試與隔離自我檢查（`runner-selftest.yml`）補上。
- 核心有 AppArmor 的主機上，runner Pod 用本 repo 提供、部署時載入的設定檔 `gh-self-runner-runner`。這份設定檔是 containerd 的預設設定檔，只放寬了 signal 規則，讓 job 能對自己的子程序送信號。沒有 AppArmor 的主機（不是每個核心都有，OrbStack 就沒有），runner Pod 不設 AppArmor 設定檔。兩種情況下，系統呼叫都由 seccomp `RuntimeDefault` 限制，admission 只准這個值。細節，以及 k3s 升級後要做什麼，見 [runner Pod 的 AppArmor 設定檔](../spec/ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)。新主機要跑自我檢查，確認 kill 得了子程序。
- 被服務 repo 的任何 repo admin 都能透過 PR 讓自己改過的 workflow 跑在這池 runner 上。repo 改成 public 之前，必須先從共用池拿掉；部署時也會不帶憑證查 GitHub API，repo 是 public 就停。
- 對帳的 PAT 只有 Actions: Read-only 與 Metadata: Read-only，拿它觸發、取消、重跑或刪除 workflow run，GitHub 都會拒絕。部署不檢查這件事：還留著 Actions 寫入的 PAT 照樣能用，所以縮減權限要靠管理者自己做（[換 PAT](../operations/runner-pool.zh-TW.md#換掉-pat)）。

### 網路：誰能連到哪裡

三個 NetworkPolicy 決定 Pod 能連到哪裡。三種 Pod 都**不接受任何連入**，DNS 都只用公網的 `1.1.1.1`、`8.8.8.8`，不走叢集的 CoreDNS。

listener（`ci-listener-egress`）只能連四個地方：

| 目的地 | port | 用來做什麼 |
|---|---|---|
| 主機 IP 上的 k3s API | 6443 | 建立與刪除 runner Pod 與 `jit-` Secret、看 Pod 的狀態、讀 Node 的容量。k3s 的 API server 是主機上的程式，不是 Pod，所以目的地是主機的 IP |
| 主機 IP 上的 kubelet | 10250 | 讀 `/stats/summary` 裡節點的記憶體與 CPU 用量，決定名額上限 |
| 公網 | 443 | 連 GitHub：建 scale set、開 session、要 JIT 設定、用 REST 查排隊中的 job |
| `1.1.1.1`、`8.8.8.8` | 53 | 查 GitHub 的網域名稱 |

主機的 IP 是部署時讀的。主機換了 IP 要重新部署，不然 listener 連不到 k3s API 與 kubelet。

對帳（`ci-reconcile-egress`）只能連公網的 443（讀 run 與 job）與兩個 DNS 的 53。

runner（`ci-runner-public-egress-only`）只能連公網，不限 port；job 實際用到的是 443（GitHub、套件來源、setup action 的下載點）與 53（DNS）。「公網」是全部 IPv4 扣掉下面 6 個網段（`group_vars/all/github_runner.yml` 的 `github_runner_denied_networks`）：

| 擋掉的網段 | 裡面有什麼 |
|---|---|
| `10.0.0.0/8` | 叢集內部：Pod 網段 `10.42.0.0/16` 與 Service 網段 `10.43.0.0/16`，包括 CoreDNS、k3s API 的 ClusterIP、Loki、Grafana |
| `172.16.0.0/12` | 私有網段，主機自己的 IP 常在這裡 |
| `192.168.0.0/16` | 私有網段，家用與辦公室的區網常在這裡 |
| `169.254.0.0/16` | link-local，包括雲端主機常用的 metadata 位址 |
| `127.0.0.0/8` | 本機迴路 |
| `100.64.0.0/10` | CGNAT（電信業者共用位址） |

為什麼要擋：runner 跑的是 PR 裡的程式碼，被服務 repo 的任何 repo admin 都能讓自己改過的 workflow 在 runner 裡執行。擋掉這些網段之後，job 連不到同一台主機上的 Loki、Grafana 與其他服務，也連不到區網；DNS 用公網，job 也查不到叢集的 Service 名稱與區網的主機名稱。叢集只有 IPv4，Pod 沒有 IPv6 位址，所以不用擋 IPv6。實際擋不擋得住由 `runner-selftest.yml` 在 runner Pod 裡檢查，步驟見[跑隔離的自我檢查](../operations/runner-pool.zh-TW.md#跑隔離的自我檢查)。

細節見[權限分開](../spec/ci-runner.zh-TW.md#權限分開)、[runner Pod 的隔離](../spec/ci-runner.zh-TW.md#runner-pod-的隔離)與 [runner Pod 的網路](../spec/ci-runner.zh-TW.md#runner-pod-的網路)。

## 切換開關

- 被服務 repo 的 repo variable `CI_SELF_HOSTED` 是 `true` 時，那個 repo 裡寫了切換運算式的 job 跑在共用池；其他值或沒設時全部跑在 `ubuntu-latest`。寫法見 [`examples/consumer-workflows/README.zh-TW.md`](../../examples/consumer-workflows/README.zh-TW.md)。
- 共用池出問題時，repo admin 把 `CI_SELF_HOSTED` 改成 `false`（不要刪掉），之後觸發的 run 就回到 GitHub-hosted，不用開 PR，也不用動叢集。已經排隊的 run 不會重新選 runner，要取消後重新觸發。
- 要用 `docker run` 的 job 永遠留在 `ubuntu-latest`：runner Pod 裡沒有 docker。`runner-selftest.yml` 則相反，不看開關，固定跑在那個 repo 的 `<repo>-push`。
- 這個 repo（GH-Self-Runner）自己的 CI 一律跑在 `ubuntu-latest`，不上共用池：repo 會公開，fork 來的 PR 不能碰到共用池；共用池壞掉時，這個 repo 的 CI 也還能跑。

細節見[回退到 GitHub-hosted](../spec/ci-runner.zh-TW.md#回退到-github-hosted)與 [workflow 的測試擋住什麼](../spec/ci-runner.zh-TW.md#workflow-的測試擋住什麼)。

## 常見問題

| 症狀 | 原因 | 去哪看 |
|---|---|---|
| job 一直 Queued，Runners 清單上有 runner 在跑 | 名額被佔滿、repo 用滿 `perRepoMax`、節點使用率把上限壓低，或 Terminating 的 Pod 還佔著名額 | Grafana 的 Explore 選 Loki、namespace `ci-runners`，看 listener 的 `capacity_limit`、`slot_granted`；dashboard `ci-runner` 的排隊時間 |
| job 一直 Queued，Runners 清單是空的 | listener 起不來、session 開不了、runner Pod 建不起來；PAT 權限不夠；`runs-on` 的標籤寫錯 | listener 的 `session_open_giving_up`、`demand_read_failed`、`pod_create_failed`；告警頁的「Runner cannot pick up jobs」；[runner Pod 建不起來或卡住](../operations/troubleshooting.zh-TW.md#runner-pod-建不起來或卡住) |
| listener 重啟後一分多鐘內新 job 都不動 | listener 沒關 session 就結束（OOM kill、主機重開）時，GitHub 約 75 秒內拒絕同一個 scale set 開新的 session（實測一次）；listener 退避重試，間隔最長 30 秒 | listener 的 `session_conflict_retry`；[共用一池與 listener](../spec/ci-runner.zh-TW.md#共用一池與-listener) |
| job 在 `ubuntu-latest` 綠，在 runner 上找不到指令或 `sudo` 失敗 | runner 映像只裝了少數工具，而且沒有 sudo | [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) |
| 共用池壞了，要先讓 CI 跑完 | 切換是手動改變數，不會自動溢出到 GitHub-hosted | 把 `CI_SELF_HOSTED` 改成 `false`，步驟見[回退到 GitHub-hosted](../operations/runner-pool.zh-TW.md#回退到-github-hosted) |

## 改這些圖

圖的原始檔是 [`ci-runner-architecture/`](../images/ci-runner-architecture/) 底下的 `.excalidraw`，這份文件引用同名的 `.svg`。兩種語言共用同一批圖，圖裡的文字是英文。改圖時在 [excalidraw.com](https://excalidraw.com) 打開 `.excalidraw`，改完存回原檔，再用 Export image 匯出 SVG（勾 Background、關 Dark mode）覆蓋同名檔，兩個檔一起 commit。README 的架構圖在 `docs/images/`，改法相同。README 的 dashboard 截圖 `docs/images/dashboard.png` 不是畫的，是在 `local` 上用 Grafana 淺色主題截下 `CI runner` dashboard 的四個面板（job 排隊時間 p95、每個 repo 的名額、Scale sets polling、Pool faults），截圖前先在頁面上把 repo 名稱換掉，再裁掉時間選擇器。檔案要小於 300 KB，這幾個面板改了就重截一次。圖裡的名稱與數字以 spec 為準，spec 改了要一起改圖。

## 延伸閱讀

- [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)：共用池的現況規格
- [`../spec/observability.zh-TW.md`](../spec/observability.zh-TW.md#ci-的告警與-dashboard)：告警規則與 dashboard
- [`../configuration/runner-pool.zh-TW.md`](../configuration/runner-pool.zh-TW.md)：共用池的每個變數與預設值
- [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)：部署、日常檢查、回退、常見故障
- [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)：把一個 repo 加進共用池或拿掉
- [`docs/adr/`](../adr/)：為什麼自己寫 listener、每個 repo 兩個 scale set、runner 是 k3s 裡的 Pod
