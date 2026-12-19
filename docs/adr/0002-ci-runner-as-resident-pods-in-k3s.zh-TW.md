---
status: "superseded by ADR-0003"
date: 2026-12-10
outcome: "self-hosted runner 改成 k3s 裡 ci-runners namespace 的常駐 Pod，每個 repo 一組 StatefulSet，以一次性的註冊 token 註冊、註冊資訊存在各自的 PVC；不裝 ARC，叢集裡不放 PAT 或 GitHub App 私鑰；runner 映像以官方 actions-runner 映像（依 digest）為底自己建、進 bundle；每天重啟的 CronJob 用獨立、依 digest 釘住的 kubectl 映像；只跑 CI、不放 secret、repo 層級、repo 改成 public 前先移除、公網 DNS、關掉自動更新由版本升級，沿用 ADR-0001。"
notes: "repo admin 仍能讓自己改過的 workflow 在 runner Pod 裡執行，同一個 Pod 的 job 共用快取到每天重啟為止；並行數與資源上限是設定值，要手動調；NetworkPolicy 由 k3s 內建的 kube-router 執行，擋不擋得住私有網段與主機 IP 要在主機上用自我檢查實測。"
---
[English](./0002-ci-runner-as-resident-pods-in-k3s.md) | **繁體中文**

# self-hosted runner 改成 k3s 裡的常駐 Pod，不用 ARC，映像自己建進 bundle

> 出處：這份 ADR 搬自另一個 private repo，原始情境是那個 repo（一台同時跑著其他正式服務的主機），不是這個 repo。決策與理由照原文保留，只把公司、主機與 repo 名稱換成中性的說法，ADR 編號換成這個 repo 的編號。內文提到的 PRD、issue、報告、檔案路徑與沒有搬過來的 ADR 都在原 repo，這裡不一定存在。這個 repo 的現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Context and Problem Statement

[ADR-0001](0001-self-hosted-ci-runner-on-a-shared-host.zh-TW.md) 把 runner 做成 正式主機 上的 systemd 服務。2026-12-10 裝上主機、隔離自我檢查全過之後，提出者確認部署形式不對：要的是跑在 k3s 裡、k9s 看得到，之後其他 repo 也能照同一套規則加進來（原 repo 的 PRD `2026-12-10-k3s-ci-runner`）。主機上的 runner 已經移除並向 GitHub 註銷。

要決定的是：runner 在叢集裡用什麼方式跑、誰持有能向 GitHub 註冊 runner 的憑證、映像從哪裡來，以及 ADR-0001 的哪些決定沿用。

## Decision Drivers

* runner 要在叢集裡、跟其他工作負載一樣用 k9s 與 kubectl 看得到、重啟得了，不再是主機上的另一套服務。
* runner 執行的是 PR 裡的 workflow，repo 層級的 runner 無法限制哪一支 workflow 能用它。叢集裡任何能管理 repo 的憑證，等於交給每一位 repo admin。
* 主機不連 registry：叢集裡的映像一律由 `bundle.yml` 打包、`imagePullPolicy: Never`（原 repo 的 airgap 打包決策（依 digest 釘住，沒有搬過來））。
* job 需要 `git`、`make`、`shellcheck`、`python3`、`perl`，官方映像沒有其中幾個。
* CI 跟 vLLM、LGTM 共用一台主機，資源要有上限。
* 之後要能加其他 repo：加一個 repo 只改設定清單、產生那個 repo 的 token、跑一次 `make deploy-runner`。

## Considered Options

runner 在叢集裡怎麼跑：

* 每個 repo 一組常駐的 StatefulSet，Pod 第一次啟動時用一次性的註冊 token 註冊，註冊資訊存在 PVC
* Actions Runner Controller（ARC），每個 job 一個新 Pod
* 留在主機上當 systemd 服務（ADR-0001）

映像從哪裡來：

* 以官方 `ghcr.io/actions/actions-runner` 依 digest 為底，加上 job 需要的工具，由 `bundle.yml` 建置並打包
* 直接用官方映像，工具由 job 自己裝

## Decision Outcome

選擇「每個 repo 一組常駐的 StatefulSet」與「以官方映像為底自己建、進 bundle」。

* **不用 ARC**：ARC 要在叢集裡放 PAT 或 GitHub App 的私鑰，才能替每個 job 註冊新的 runner。那份憑證能管理整個 repo 的 runner，外洩的影響遠大於一台 runner 自己的憑證，而叢集裡跑的正是 repo admin 能改的 workflow。常駐 Pod 只在第一次註冊時用一次註冊 token（約一小時失效），playbook 放進暫時的 Secret，所有 Pod 註冊完就刪掉；之後叢集裡只剩每台 runner 自己的憑證。
* **StatefulSet 加 PVC**：Pod 名稱固定（`<repo>-0`、`<repo>-1`），就是 GitHub 上的 runner 名稱；註冊資訊存在各自的 PVC，Pod 重啟或被重建都不用再拿 token。並行數就是 Pod 數，調整時照 runbook 補註冊或註銷。註冊在 initContainer 做，只有 initContainer 掛暫時的 token Secret，執行 job 的主容器讀不到 token。
* **token 需要時才問**：playbook 先看叢集現況，有 Pod 要註冊或註銷才提示（或讀環境變數 `GITHUB_RUNNER_TOKEN`），設定沒變時不問、`changed=0`。
* **不留在主機上**：systemd 版的隔離（帳號、沙箱、`IPAddressDeny`）在主機上驗過可行，但它不在叢集裡，看不到、也沒辦法用叢集的方式管理。改到 Pod 之後，隔離改由 Pod Security `restricted`、不掛 ServiceAccount token、NetworkPolicy 與 `dnsPolicy: None` 負責。
* **映像自己建、進 bundle**：官方映像以非 root 的 `runner`（uid 1001）執行，加上 job 要的工具，並拿掉 `sudo` 與 `runner` 在 `sudo`、`docker` 群組的身分。底層映像依 linux/amd64 manifest 的 digest 釘住；建好的映像跟轉發層一樣由 bundle 打包成 tarball，tag 是 runner 版本加 Dockerfile 與進入點腳本內容的雜湊，比照 `bundle/gateway-image` 寫進 `bundle/ci-runner-image`，`deploy_runner.yml` 只從 `bundle/` 匯入。
* **每天重啟用獨立的 kubectl 映像**：CronJob 要跑 `kubectl rollout restart`，用 `registry.k8s.io/kubectl`（tag 對齊 k3s 的 Kubernetes 版本，依 linux/amd64 manifest 的 digest 釘在 `images.yml`），跟其他第三方映像一樣進 bundle 與 airgap 匯入。不把 kubectl 裝進 runner 映像：job 用不到它，少一個工具就少一條試探叢集的路。`rancher/kubectl` 沒有 v1.37 的 tag，所以用上游的映像。

沿用 ADR-0001 的決定：

* **只跑 CI，不跑 CD**，runner 上不放任何 secret，job 生效的 `permissions` 不能有 `write`；`tests/test_ci_workflow.py` 照舊擋。
* **repo 層級**，不做組織層級的 runner group。
* **repo 改成 public 之前一定要先移除那個 repo 的 runner**。`deploy_runner.yml` 部署前會以不帶憑證的方式查 GitHub API，查得到（也就是 public）就停。
* **DNS 用公網 nameserver**（`1.1.1.1`、`8.8.8.8`），不走叢集的 CoreDNS，也不放行任何私有位址。
* **關掉 runner 的自動更新**（`--disableupdate`），升版是改 `versions.yml` 的版本與底層映像的 digest，重新打包再部署。

不再成立的 ADR-0001 決定：runner 執行檔與 apt 套件不再由 playbook 在主機上連外下載，改由 bundle 建置；「playbook 只讀 `bundle/`」對 runner 的映像重新成立。

### Consequences

* 好處：runner 在叢集裡，`k3s kubectl get pods -n ci-runners` 與 k9s 看得到；重啟、調並行數、移除都是叢集的操作。
* 好處：叢集裡沒有能管理 repo 的憑證，註冊 token 只在註冊那幾分鐘存在。
* 好處：每天 04:00 由 CronJob 依序重啟每個 StatefulSet，`_work` 與快取放在 emptyDir，重啟就清空。
* 代價：同一個 Pod 的 job 共用工作目錄、快取與 runner 憑證，到下一次重啟為止。一支 PR 的 job 能影響同一個 Pod 之後的 job，也能偷 runner 的憑證冒充 runner 收那個 repo 的 job（提出者 2026-12-10 接受，沿用 ADR-0001）。
* 代價：並行數與資源上限是設定值，沒有自動擴縮。`ci-runners` 的 ResourceQuota 把所有 Pod 的 limits 合計限在 4 核、6Gi；每個 runner Pod 起始 1 核、1536Mi，加上 CronJob 的 Pod，runner Pod 最多 3 個。
* 代價：加 Pod 要新的註冊 token，減 Pod 或移除要 removal token；拿不到 removal token 時要到 GitHub 手動刪。
* 代價：每天重啟要一個能重啟 StatefulSet 的 ServiceAccount，RBAC 只給 `ci-runners` 裡列名的 StatefulSet 的 `get` 與 `patch`。
* 代價：映像裡的 apt 套件在建置當下從 Ubuntu 的來源裝，沒有逐一釘版本；底層映像有釘 digest，但同一個 Dockerfile 不同天建出來的映像不保證位元相同。
* 代價：NetworkPolicy 由 k3s 內建的 kube-router 執行。`ipBlock` 加 `except` 是否擋住所有私有網段、連主機自己的 IP 會不會被擋、擋下時的失敗樣子，都要在主機上用自我檢查實測。叢集只有 IPv4，NetworkPolicy 不列 IPv6。
* 代價：多一個第三方映像（kubectl）要跟著 k3s 的版本升級。

### Confirmation

* `tests/test_github_runner.py` render 每份 manifest 並解析：namespace 的 Pod Security、StatefulSet 的 securityContext 與資源上限、`automountServiceAccountToken: false`、`dnsPolicy: None`、NetworkPolicy 擋掉的網段、CronJob 的 RBAC 範圍、token 一律 `no_log`。
* `tests/test_ci_workflow.py` 照舊擋可能跑在 self-hosted 的 job 帶 secret、`write`、`sudo` 或部署。
* 部署之後手動觸發 `.github/workflows/runner-selftest.yml`，在 runner Pod 裡確認不是 root、沒有 ServiceAccount token、連不到叢集 API、CoreDNS、Loki、Mimir、主機 IP 與內網、沒有 GPU、DNS 只有公網 nameserver。規格見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Pros and Cons of the Options

### 每個 repo 一組常駐的 StatefulSet

* 好處：叢集裡不放能管理 repo 的憑證，註冊 token 用完就刪。
* 好處：只用叢集內建的物件（StatefulSet、NetworkPolicy、CronJob），不多裝一個 controller 與它的 CRD。
* 壞處：job 之間不隔離，同一個 Pod 的快取與工作目錄到每天重啟才清空。
* 壞處：並行數要手動調，調整時要準備 token。

### Actions Runner Controller

* 好處：每個 job 一個新 Pod，job 之間互不影響；可以依排隊的 job 自動擴縮。
* 壞處：叢集裡要常駐 PAT 或 GitHub App 私鑰，持有者能管理 repo 的 runner；而叢集裡跑的就是 repo admin 能改的 workflow。
* 壞處：多一個 controller、它的 CRD 與映像要打包、升版、監控。

### 留在主機上當 systemd 服務

* 好處：已經裝過、自我檢查全過，隔離方式在主機上驗證過。
* 壞處：不在叢集裡，k9s 看不到，管理方式跟其他工作負載不同；提出者確認這不是要的部署形式。

### 以官方映像為底自己建、進 bundle

* 好處：job 需要的工具在映像裡，job 不用每次安裝；可以拿掉 `sudo`。
* 好處：符合「主機不連 registry、Pod 只用匯入過的映像」。
* 壞處：多一個要打包與升版的映像，apt 套件版本沒有逐一釘住。

### 直接用官方映像

* 好處：不用維護 Dockerfile。
* 壞處：官方映像沒有 `make`、`shellcheck`、`python3`，job 要自己裝，而 job 不是 root、沒有 sudo 裝不了；要主機從 registry 拉映像，違反原 repo 的 airgap 打包決策。

## More Information

* 被取代的決策：[ADR-0001](0001-self-hosted-ci-runner-on-a-shared-host.zh-TW.md)
* PRD：原 repo 的 `2026-12-10-k3s-ci-runner`（沒有搬過來）
* 規格：[`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
* 打包與「主機不連 registry」：原 repo 的 airgap 打包決策（依 digest 釘住，沒有搬過來）
