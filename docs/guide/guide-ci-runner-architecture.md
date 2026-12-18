# CI runner 共用池的架構

給要改被服務 repo 的 workflow、加 repo，或 CI 卡住時想知道發生什麼事的工程師。讀完能回答：job 跑在哪、名額怎麼分、為什麼會排隊、出事時去哪看。現況以 [`docs/spec/ci-runner.md`](../spec/ci-runner.md) 為準，這份與 spec 不一致時照 spec。

## 全景

```mermaid
flowchart TB
  subgraph GH ["GitHub：private repo libterty/floci-bedrock-cli-demo-ci"]
    SSPush["scale set<br>floci-bedrock-cli-demo-ci-push<br>(push、workflow_dispatch)"]
    SSPr["scale set<br>floci-bedrock-cli-demo-ci-pr<br>(pull_request、schedule)"]
  end
  subgraph Host ["部署的主機上的 k3s"]
    subgraph NS ["namespace ci-runners (Pod Security restricted)"]
      Listener["listener<br>Deployment ci-listener (1 個副本)<br>分名額、建立與刪除 runner Pod"]
      Runner["runner Pod<br>只接一個 job 的 JIT runner"]
      Probe["探測<br>CronJob ci-probe (每 5 分鐘)"]
      ListenerPat["Secret ci-listener-pat"]
      JitSecret["Secret jit- 加 Pod 名稱<br>一次性登入設定"]
      ProbePat["Secret ci-probe-pat"]
    end
    Kubelet["kubelet /stats/summary"]
    subgraph Mon ["namespace monitoring"]
      Alloy["Alloy<br>收 ci-runners 的 Pod log"]
      Loki[Loki]
      Grafana["Grafana<br>dashboard ci-runner、告警規則群組 ci-runner"]
    end
  end
  Listener -->|"往外連：建 scale set、等派 job、要 JIT 設定、每 15 秒查排隊的 job"| GH
  Runner -->|"往外連：接 job、回報結果"| GH
  Probe -->|"往外連：觸發 ci-probe.yml、查 run 與 job"| GH
  Listener -->|建立、刪除| Runner
  Listener -->|"每 30 秒讀 PSI"| Kubelet
  ListenerPat -->|以檔案掛載| Listener
  JitSecret -->|以環境變數交給 runner| Runner
  ProbePat -->|以檔案掛載| Probe
  NS -->|"listener 與探測把 JSON 事件印到 stdout"| Alloy
  Alloy -->|送 log| Loki
  Grafana -->|查詢| Loki
```

- **listener、runner、探測都是自己往外連 GitHub，GitHub 不會連進叢集**：沒有 webhook，網路只放行往外連。
- 每個 repo 兩個 scale set，名稱同時是 `runs-on` 唯一的標籤。push 與 `workflow_dispatch` 進 `<repo>-push`，其他事件進 `<repo>-pr`；這個對應寫在被服務 repo 的 workflow 裡（範本在 [`examples/consumer-workflows/`](../../examples/consumer-workflows/)），寫錯時 listener 檢查不到，job 照樣跑，只是進到另一級。
- 目前服務的 repo 只有 `libterty/floci-bedrock-cli-demo-ci`，部署的環境只有 `local`（Mac 上 OrbStack 的 arm64 機器）。叢集是單節點，spec 與 NetworkPolicy 裡的「節點 IP」就是這台主機的 IP。共用池由 `deploy_runner.yml` 部署，`site.yml` 最後也會跑它。
- listener 與探測各用一把 GitHub PAT。兩把 PAT 用 `make ci-pat-store` 加密在管理者 Mac 上的 `inventories/<環境>/ci-runner.vault`（不進 repo），部署時在 Mac 上解密、經 Ansible 的 SSH 連線送到主機，分別放進 Secret `ci-listener-pat` 與 `ci-probe-pat`。
- listener 與探測把每個動作印成一行 JSON 事件，Alloy 收進 Loki；dashboard `ci-runner` 與告警都只查 Loki。告警不寄信也不送 Slack，只在 Grafana 的告警頁看得到。

細節見 spec〈共用一池與 listener〉與 [`observability.md`](../spec/observability.md)〈CI 的告警與 dashboard〉。

## 一個 job 的一生

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant L as listener (ci-listener)
  participant R as runner Pod
  GH->>GH: 1. push、PR 等事件觸發 workflow run，runs-on 選出 scale set，job 狀態 queued
  L->>GH: 2. 每 15 秒用 REST 查排隊中的 job，依標籤對到 scale set
  L->>L: 3. 有空名額、輪到它：那個 scale set 的 capacity 加 1，狀態 granted
  GH->>L: 4. GitHub 從那個 scale set 挑一個排隊的 job 指派過來，狀態 assigned
  L->>GH: 5. 要 JIT 設定（一次性登入設定）
  L->>R: 5. 建 runner Pod 與 jit- 開頭的 Secret，狀態 provisioning
  R->>GH: 6. 用 JIT 設定連上 GitHub，只跑這一個 job，狀態 running
  R->>GH: 7. job 結束，runner 自動向 GitHub 註銷，狀態 terminal
  L->>R: 8. 刪掉 runner Pod，Pod 從 API server 消失後才釋放名額
  Note over GH,L: capacity 是 0 時 GitHub 什麼都不送，job 留在 GitHub 排隊
  Note over L,R: Terminating 的 Pod 仍算佔用名額，目前不會強制刪除
```

- listener 只決定名額加給哪個 scale set，同一個 scale set 裡先跑哪個 job 由 GitHub 決定。capacity 是 0 時 GitHub 什麼都不送，job 就留在 GitHub 排隊。
- runner Pod 的名稱就是 GitHub 上看到的 runner 名稱（例如 `floci-bedrock-cli-demo-ci-push-d5703`）。runner 只在跑 job 時出現在 repo 的 Runners 清單，閒置時清單是空的。
- `runs-on` 寫了不存在的 scale set 名稱時，沒有 listener 連著它，推論 job 會一直排隊到 GitHub 的排隊逾時（未實測）。
- 名額在 Pod 從 API server 消失之後才釋放。卡在 Terminating 的 Pod 目前不會被強制刪除，會一直佔著名額。

細節見 spec〈共用一池與 listener〉。

## 名額怎麼分

```mermaid
flowchart TB
  subgraph Limit ["名額上限：每 30 秒依主機壓力 (PSI) 調整"]
    Start["listener 啟動時上限是 psiMin (2)"]
    Mem{"記憶體 PSI 最近 10 秒平均<br>超過 10%？"}
    Cpu{"CPU PSI 最近 10 秒平均<br>超過 60%？"}
    Down["直接降到 psiMin (2)"]
    Minus[減 1]
    Plus["加 1，最多到 hardMax (20)"]
    Stale["讀不到 PSI，或最後一次成功讀值超過 90 秒<br>降到 psiMin (2)"]
    Start --> Mem
    Mem -->|是| Down
    Mem -->|否| Cpu
    Cpu -->|是| Minus
    Cpu -->|否| Plus
  end
  subgraph Pick ["每空出一個名額，挑一個排隊中的 job"]
    Free["空名額 = 名額上限 − 已佔用的名額"]
    RepoCap{"這個 repo 已經用滿<br>perRepoMax (3)？"}
    Skip["跳過這個 repo 的 job"]
    Wait{"有 PR 的 job 排隊<br>超過 maxWait (15 分鐘)？"}
    Pr["先給這個 PR 的 job"]
    Prio["挑最高的優先級：push 先，PR 後<br>同一級 repo 之間依名稱輪流，同一個 repo 先來先跑"]
    Grant["名額加到那個 job 的 scale set (capacity 加 1)"]
    Free --> RepoCap
    RepoCap -->|是| Skip
    RepoCap -->|否| Wait
    Wait -->|是| Pr
    Wait -->|否| Prio
    Pr --> Grant
    Prio --> Grant
  end
  Limit --> Free
```

- **20 是整池的硬上限（`github_runner_max_runners`），所有 repo 合計。** 每個 repo 另有自己的上限 `perRepoMax`（預設 3，`repoMax` 可以逐 repo 覆寫）；用滿的 repo 就算池裡還有空名額也不會再拿到。目前只服務一個 repo，所以實際同時最多 3 個 runner。
- 實際能用的是名額上限，listener 依主機的 PSI 在 `psiMin`（2）到 20 之間調；listener 剛啟動時是 2。PSI（Pressure Stall Information）是 Linux 回報的資源壓力：最近 10 秒裡，有程式在等 CPU 或記憶體的時間佔多少比例。listener 經 kubelet 的 `/stats/summary` 讀這個值。計畫改成看節點的記憶體與 CPU 使用率，因為 OrbStack 的核心沒有 PSI。
- 會排隊的常見原因：名額都被佔走、repo 用滿自己的上限、PSI 把上限壓低、push 一直進來讓 PR 等，或 Terminating 的 Pod 還佔著名額。PR 的 job 排隊超過 `maxWait`（15 分鐘）之後，下一個空出的名額先給它；名額沒空出來時仍會繼續等。
- 降上限只停止分新的名額，不刪正在跑的 runner。
- 門檻、步距、`perRepoMax` 與 `maxWait` 都是暫定值，在 `group_vars/all/github_runner.yml` 的 `github_runner_listener_settings`。

細節見 spec〈共用一池與 listener〉、〈每個 repo 的上限〉與〈資源上限〉。

## 權限與隔離

```mermaid
flowchart TB
  subgraph LSide ["listener：ServiceAccount ci-listener，有 token，能呼叫 kube API"]
    LCan["能做：用 PAT 建 scale set、開 session、要 JIT 設定、讀 Actions 的 run 與 job<br>在 ci-runners 裡建立與刪除 Pod<br>只建立與刪除 jit- 開頭的 Secret<br>讀主機的壓力 (nodes/stats)"]
    LCannot["不能做：讀任何 Secret (包括兩把 PAT)<br>exec、attach、讀 Pod 的 log<br>經 kubelet 在主機上下指令 (nodes/proxy)<br>碰 ci-runners 以外的 namespace、建範本以外的 Pod"]
  end
  subgraph RSide ["runner：ServiceAccount ci-runner，沒有 token"]
    RCan["能做：執行一個 job、連公網"]
    RCannot["不能做：讀 Secret、呼叫 kube API<br>連叢集內的服務、主機與區網<br>用 docker、sudo"]
  end
  subgraph PSide ["探測：ServiceAccount ci-probe，沒有 token"]
    PCan["能做：讀自己的 PAT (以檔案掛載)<br>觸發 ci-probe.yml、讀 run 與 job<br>取消與刪除自己建立的探測 run"]
    PCannot["不能做：呼叫 kube API、讀 listener 的 PAT"]
  end
  subgraph Guards ["誰在擋"]
    PodTemplate["admission 規則 ci-runner-pod-template<br>listener 建的 Pod 只能照固定範本：只用 emptyDir、<br>不掛 Secret 與主機目錄、不掛 token、只用當次的 runner 映像、不 privileged"]
    SecretRule["admission 規則 ci-listener-secrets<br>listener 只能動 jit- 開頭、Opaque 的 Secret"]
    PodSpec["Pod 設定：非 root (uid 1001)、不能提權、沒有 sudo<br>AppArmor 設定檔 ci-runner、工作目錄是 emptyDir、每個 job 一個新 Pod"]
    NetRunner["NetworkPolicy ci-runner-public-egress-only<br>沒有人能連進來，只能連公網，DNS 用 1.1.1.1、8.8.8.8"]
    NetListener["NetworkPolicy ci-listener-egress<br>只連 k3s API (6443)、kubelet (10250)、公網 443、DNS"]
    NetProbe["NetworkPolicy ci-probe-egress<br>只連公網 443、DNS"]
  end
  PodTemplate --> LSide
  SecretRule --> LSide
  NetListener --> LSide
  PodSpec --> RSide
  NetRunner --> RSide
  NetProbe --> PSide
```

- 可能跑在共用池的 job **不得**部署、執行 `sudo`、引用 secret，生效的 `permissions` 也不能有 `write`。這個 repo 的 `tests/test_ci_workflow.py` 用這套規則檢查 [`examples/consumer-workflows/`](../../examples/consumer-workflows/) 的範本；被服務的 repo 要自己守住，那是防手誤的護欄，不是隔離邊界。
- listener 能建 Pod，就等於能讓 Pod 掛載同 namespace 的任何 Secret，所以 `ci-runner-pod-template` 把它建的 Pod 鎖在固定範本。Pod Security `restricted` 不檢查 `automountServiceAccountToken` 與資源上限，漏了 Pod 照樣跑起來，靠 admission 規則、`tests/` 的範本測試與自我檢查（`runner-selftest.yml`）把關。
- runner Pod 目前用 AppArmor 設定檔 `ci-runner`，計畫改成自訂的 seccomp 設定檔，因為 OrbStack 的核心沒有 AppArmor。
- 被服務 repo 的任何 repo admin 都能透過 PR 讓自己改過的 workflow 跑在這池 runner 上。repo 要改成 public 之前，必須先從共用池拿掉那個 repo；部署時也會不帶憑證查 GitHub API，repo 是 public 就停。
- 探測的 PAT 本身做得到觸發、取消與刪除那個 repo 的任何 workflow run；只碰 `ci-probe.yml` 與自己的探測 run 是探測程式自己的檢查，不是權限邊界。

### 網路：誰能連到哪裡

三個 NetworkPolicy 決定 Pod 能連到哪裡。三種 Pod 都**不接受任何連入**，DNS 都只用公網的 `1.1.1.1`、`8.8.8.8`，不走叢集的 CoreDNS。

listener（`ci-listener-egress`）只能連四個地方：

| 目的地 | port | 用來做什麼 |
|---|---|---|
| 主機 IP 上的 k3s API | 6443 | 建立與刪除 runner Pod 與 `jit-` Secret、看 Pod 的狀態。k3s 的 API server 是主機上的程式，不是 Pod，所以目的地是主機的 IP |
| 主機 IP 上的 kubelet | 10250 | 讀 `/stats/summary` 裡的 PSI，決定名額上限 |
| 公網 | 443 | 連 GitHub：建 scale set、開 session、要 JIT 設定、用 REST 查排隊中的 job |
| `1.1.1.1`、`8.8.8.8` | 53 | 查 GitHub 的網域名稱 |

主機的 IP 是部署時讀的；主機換了 IP 要重新部署，不然 listener 連不到 k3s API 與 kubelet。

探測（`ci-probe-egress`）只能連公網的 443（觸發 `ci-probe.yml`、讀 run 與 job）與兩個 DNS 的 53。

runner（`ci-runner-public-egress-only`）只能連公網，不限 port；job 實際用到的是 443（GitHub、套件來源、setup action 的下載點）與 53（DNS）。「公網」是全部 IPv4 扣掉下面 6 個網段（`group_vars/all/github_runner.yml` 的 `github_runner_denied_networks`）：

| 擋掉的網段 | 裡面有什麼 |
|---|---|
| `10.0.0.0/8` | 叢集內部：Pod 網段 `10.42.0.0/16` 與 Service 網段 `10.43.0.0/16`，包括 CoreDNS、k3s API 的 ClusterIP、Loki、Grafana |
| `172.16.0.0/12` | 私有網段，主機自己的 IP 常在這裡 |
| `192.168.0.0/16` | 私有網段，家用與辦公室的區網常在這裡 |
| `169.254.0.0/16` | link-local，包括雲端主機常用的 metadata 位址 |
| `127.0.0.0/8` | 本機迴路 |
| `100.64.0.0/10` | CGNAT（電信業者共用位址） |

為什麼要擋：runner 跑的是 PR 裡的程式碼，被服務 repo 的任何 repo admin 都能讓自己改過的 workflow 在 runner 裡執行。擋掉這些網段之後，job 連不到同一台主機上的 Loki、Grafana 與其他服務，也連不到區網；DNS 用公網，job 也查不到叢集的 Service 名稱與區網的主機名稱。叢集只有 IPv4，Pod 沒有 IPv6 位址，所以不用擋 IPv6。實際擋不擋得住由 `runner-selftest.yml` 在 runner Pod 裡檢查，步驟見 [`runbook-ci-runner.md`](../runbook/runbook-ci-runner.md)〈跑隔離的自我檢查〉。

細節見 spec〈權限分開〉、〈runner Pod 的隔離〉與〈runner Pod 的網路〉。

## 切換開關

- 被服務 repo 的 repo variable `CI_SELF_HOSTED` 是 `true` 時，那個 repo 寫了切換運算式的 job 跑在共用池；其他值或沒設時全部跑在 `ubuntu-latest`。寫法見 [`examples/consumer-workflows/README.md`](../../examples/consumer-workflows/README.md)。
- 共用池出問題時，repo admin 把 `CI_SELF_HOSTED` 改成 `false`（不要刪掉），之後觸發的 run 就回到 GitHub-hosted，不用開 PR，也不用動叢集。已經排隊的 run 不會重新選 runner，要取消後重新觸發。
- 要用 `docker run` 的 job 永遠留在 `ubuntu-latest`：runner Pod 裡沒有 docker。`runner-selftest.yml` 則相反，不看開關，固定跑在那個 repo 的 `<repo>-push`。
- 這個 repo（GH-Self-Runner）自己的 CI 一律跑在 `ubuntu-latest`，不上共用池：repo 會公開，fork 來的 PR 不能碰到共用池；共用池壞掉時，這個 repo 的 CI 也還能跑。

細節見 spec〈回退到 GitHub-hosted〉與〈workflow 的測試擋住什麼〉。

## 常見問題

| 症狀 | 原因 | 去哪看 |
|---|---|---|
| job 一直 Queued，Runners 清單上有 runner 在跑 | 名額被佔滿、repo 用滿 `perRepoMax`、PSI 把上限壓低，或 Terminating 的 Pod 還佔著名額 | Grafana 的 Explore 選 Loki、namespace `ci-runners`，看 listener 的 `capacity_limit`、`slot_granted`；dashboard `ci-runner` 的排隊時間 |
| job 一直 Queued，Runners 清單是空的 | listener 起不來、session 開不了、runner Pod 建不起來；PAT 權限不夠；`runs-on` 的標籤寫錯 | listener 的 `session_open_giving_up`、`demand_read_failed`、`pod_create_failed`；告警頁的「runner 不能接 job」；[`runbook-ci-runner.md`](../runbook/runbook-ci-runner.md)〈runner Pod 建不起來或卡住〉 |
| listener 重啟後一分多鐘內新 job 都不動 | listener 沒關 session 就結束（OOM kill、主機重開）時，GitHub 約 75 秒內拒絕同一個 scale set 開新的 session（實測一次）；listener 退避重試，間隔最長 30 秒 | listener 的 `session_conflict_retry`；spec〈共用一池與 listener〉 |
| job 在 `ubuntu-latest` 綠，在 runner 上找不到指令或 `sudo` 失敗 | runner 映像只裝了少數工具，而且沒有 sudo | [`runbook-ci-runner-add-repo.md`](../runbook/runbook-ci-runner-add-repo.md) |
| 共用池壞了，要先讓 CI 跑完 | 切換是手動改變數，不會自動溢出到 GitHub-hosted | 把 `CI_SELF_HOSTED` 改成 `false`，步驟見 [`runbook-ci-runner.md`](../runbook/runbook-ci-runner.md)〈回退到 GitHub-hosted〉 |

## 延伸閱讀

- [`docs/spec/ci-runner.md`](../spec/ci-runner.md)：共用池的現況規格
- [`docs/spec/observability.md`](../spec/observability.md)〈CI 的告警與 dashboard〉：告警規則與 dashboard
- [`docs/runbook/runbook-ci-runner.md`](../runbook/runbook-ci-runner.md)：部署、日常檢查、回退、常見故障
- [`docs/runbook/runbook-ci-runner-add-repo.md`](../runbook/runbook-ci-runner-add-repo.md)：把一個 repo 加進共用池或拿掉
- [`docs/adr/`](../adr/)：為什麼自己寫 listener、每個 repo 兩個 scale set、runner 是 k3s 裡的 Pod
