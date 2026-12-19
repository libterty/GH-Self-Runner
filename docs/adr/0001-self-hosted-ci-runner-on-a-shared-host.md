---
status: "superseded by ADR-0002"
date: 2026-12-10
outcome: "在正式主機 上裝一個 repo 層級的 self-hosted runner，只跑 ci.yml 的七個靜態檢查 job，不跑任何部署、不引用任何 secret；runner 的自動更新關掉，由 Ansible 依 versions.yml 升版；runner 執行檔與 apt 套件由 playbook 直接連外下載，不經 bundle；repo 改成 public 之前一定要先移除 runner。"
notes: "repo 的每一位 admin 都能讓自己改過的 workflow 在主機上以 gh-runner 身分執行程式，job 之間不互相隔離，runner 上的綠燈不能當安全審核；runner 要在新版發布後約 30 天內手動升版，沒升會離線；隔離設定在主機上實測之前都只是靜態查核。"
---
**English** | [繁體中文](./0001-self-hosted-ci-runner-on-a-shared-host.zh-TW.md)

# self-hosted runner 放在正式主機，只跑 CI、不放 secret、由 Ansible 升版

> 出處：這份 ADR 搬自另一個 private repo，原始情境是那個 repo（一台同時跑著其他正式服務的主機），不是這個 repo。決策與理由照原文保留，只把公司、主機與 repo 名稱換成中性的說法，ADR 編號換成這個 repo 的編號。內文提到的 PRD、issue、報告、檔案路徑與沒有搬過來的 ADR 都在原 repo，這裡不一定存在。這個 repo 的現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Context and Problem Statement

組織的 GitHub Actions 花費太高，這個 repo 被挑來試行降低成本。2026-12-08 到 12-09 兩天約 1116 分鐘計費（推測值），其中約 826 分鐘來自 `test` 以外的七個靜態檢查 job，它們只跑幾秒到 40 秒，計費幾乎都是「每個 job 最少算一分鐘」造成的（原 repo 的 PRD `2026-12-10-self-hosted-ci-runner`）。

要把這七個 job 搬到 self-hosted runner，就要決定幾件之後很難改的事：runner 放在哪一台、它能做什麼、憑什麼安全，以及它怎麼裝、怎麼升版。手上只有一台自己管的主機 正式主機，它同時是跑 vLLM、LGTM 與 k3s 的正式環境。

## Decision Drivers

* runner 會執行 PR 裡的 workflow。repo 層級的 runner 無法限制哪一支 workflow 能用它，repo admin 改過的 `ci.yml` 就能在主機上跑任意程式。
* 主機上有 k3s 的 kubeconfig、`/etc/<repo>/secrets` 的密碼與 access key、0666 的 `/dev/nvidia*`、rootful 的 docker，任何一樣被 job 拿到都等於拿到整個正式環境。
* 搬過去的 job 只需要讀 repo、跑靜態檢查，不需要寫入權限、不需要 secret、不需要 root。
* 主機上的東西由這個 repo 的 Ansible 管：要能重跑、能移除、版本釘在 `group_vars/all/versions.yml`。
* 目前沒有第二台可以專門跑 CI 的主機，也沒有預算另租。

## Considered Options

runner 放在哪、能做什麼：

* 正式主機 上的 repo 層級 runner，只跑 CI，不跑 CD，不放 secret，以沒有 sudo 的系統帳號在 systemd 沙箱裡跑
* 同一台主機，連 CD（`deploy_*.yml`）也交給 runner 跑
* 組織層級的 runner group，限定 repo 與 workflow
* 每個 job 重新註冊一次的 ephemeral runner
* 不搬 runner，把七個 job 合併成一個 job 來省「最少一分鐘」

升版：

* 註冊時帶 `--disableupdate`，由 Ansible 依 `versions.yml` 的版本與 sha256 升版
* 開著 runner 的自動更新

下載：

* playbook 在主機上直接從 GitHub 與 apt 來源下載，不經 `bundle/`
* 跟其他元件一樣先由 `bundle.yml` 打包，playbook 只讀 `bundle/`

## Decision Outcome

選擇「正式主機 上的 repo 層級 runner，只跑 CI」。這是唯一不用新主機、又不把部署權限交給 PR 的做法。

* **只跑 CI，不跑 CD**：runner 跟它要部署的服務在同一台主機上，部署要 root，給了 runner 就等於給每一位 repo admin 主機的 root；部署也可能重啟 runner 自己。
* **不放 secret**：同一個 repo 的分支 PR 拿得到 repo 的 secret，放了等於交給所有 repo admin 與之後的每一個 job。runner 上的 job 生效的 `permissions` 也不能有 `write`。
* **repo 層級**：組織層級的 runner group 可以限定 workflow，但要組織擁有者設定與維護，試行階段先不做；日後要跑 CD 時再另開 PRD 評估。
* **接受的殘餘風險**（提出者 2026-12-10 確認）：repo 的任何一位 admin都能讓自己改過的 workflow 在主機上以 `gh-runner` 身分執行程式。隔離做到位的話，拿不到 root、k3s、機密檔與 GPU，但能連外、在資源上限內佔用 CPU 與記憶體、改掉 `gh-runner` 家目錄裡的快取影響之後的 job，也能偷 runner 的憑證去冒充 runner 收 job。
* **repo 改成 public 之前一定要先移除 runner**：public repo 的 fork PR 可以在主機上執行程式碼，而改成 public 這個動作本身不會有任何警告。

升版選擇「關掉自動更新，由 Ansible 升版」。自動更新要寫入安裝目錄，而安裝目錄的執行檔必須是 root 擁有，job 才改不了 runner 本身；兩者不能同時成立。

下載選擇「playbook 直接連外下載」，作為「playbook 只讀 `bundle/`」的例外。runner 本來就要連外到 GitHub 才能收 job，主機不連外這個前提對它不成立；繞道 bundle 只是多一道手續，不多任何保護。runner 的 tarball 仍然用 `versions.yml` 釘的 sha256 驗證，不符就停。

runner 的 DNS 用專用的公網 nameserver（`1.1.1.1`、`8.8.8.8`），不放行主機的 DNS stub `127.0.0.53`。`IPAddressAllow` 只能按位址放行、不能限 port，放行 stub 等於讓 job 連到本機的 k3s API、kubelet、443 與 NodePort（2026-12-10 在 正式主機 實測連得上）。代價是 job 查不到內網的主機名稱、DNS 查詢繞過內網 DNS；提出者 2026-12-10 確認可以接受。

### Consequences

* 好處：七個 job 不再計費（private repo 在 self-hosted runner 上跑的分鐘數不計費），每個 job 最少一分鐘的浪費消失。
* 好處：runner 由 `deploy_runner.yml` 安裝與移除，可以重跑，版本釘在 `versions.yml`；切回 GitHub-hosted 只要把 repo variable `CI_SELF_HOSTED` 改成 `false`，不用開 PR。
* 代價：job 之間不互相隔離。所有 job 共用 `gh-runner` 帳號與家目錄，一支 PR 的 job 可以影響之後其他 PR 與 `dev` 的 CI 結果，包括 `ci-ok`。runner 上的綠燈只代表「在這台 runner 上跑過」，不能當成安全審核的依據。
* 代價：GitHub 會拒絕太舊的 runner（新版發布後約 30 天內要升，未對照官方文件驗證）。關掉自動更新之後，升版要有人定期改 `versions.yml` 並跑 `make deploy-runner`，沒升會讓 runner 離線、CI 一直排隊。
* 代價：主機多了一份 GitHub 憑證（runner 的 `.credentials` 與私鑰），也多了一條連外的路徑，「主機上沒有 GitHub 的憑證」「playbook 只讀 `bundle/`」兩句敘述在 runner 上線後不再成立。
* 代價：CI 跟 vLLM、LGTM 搶同一台主機的資源，靠 systemd 的資源上限擋；上限是起始值，要在試行時依實測調整。
* 代價：`test` 要用 docker，主機的 docker 是 rootful 而且接了 GPU，所以 `test` 留在 GitHub-hosted，這次省不到它的分鐘數。

### Confirmation

* `tests/test_ci_workflow.py` 擋下可能跑在 self-hosted 的 job 帶 `write` 權限、引用 secret、呼叫 reusable workflow、`run` 裡有 `sudo`、`deploy-` 或不帶 `--syntax-check` 的 `ansible-playbook`；也擋下任何 workflow 用 `pull_request_target` 或 `workflow_run` 觸發。這是防手誤的護欄，不是隔離邊界。
* `tests/test_github_runner.py` 鎖住 systemd 單元的隔離設定、`--disableupdate`、註冊 token 的 `no_log`、只裝在正式主機。
* 安裝之後在主機上手動觸發 `.github/workflows/runner-selftest.yml`，以 `gh-runner` 身分確認拿不到 root、k3s、機密檔、GPU 與叢集網路。規格見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Pros and Cons of the Options

### 正式主機 上的 repo 層級 runner，只跑 CI

* 好處：不用新主機，安裝與移除都由這個 repo 的 Ansible 管。
* 好處：job 只拿到 `contents: read` 的 `GITHUB_TOKEN`，主機上沒有任何 secret 可偷。
* 壞處：repo admin 能在正式主機上以 `gh-runner` 身分執行程式，安全性全靠 systemd 的沙箱設定與帳號權限。
* 壞處：job 之間共用帳號與家目錄，結果可以被前一個 job 影響。

### 連 CD 也交給 runner

* 好處：部署不用人登入主機。
* 壞處：部署要 root 與 kubeconfig，交給 runner 就等於交給所有 repo admin 與每一支 PR；部署也可能重啟 runner 自己，中斷正在跑的部署。

### 組織層級的 runner group

* 好處：可以限定只有特定 repo 與特定 workflow 能用這台 runner。
* 壞處：要組織擁有者設定與維護，試行階段不值得；要跑 CD 時再評估。

### ephemeral runner

* 好處：每個 job 用一個全新的 runner，job 之間不互相影響。
* 壞處：主機上要常駐一份能發註冊 token 的憑證（PAT 或 GitHub App 的私鑰），外洩的影響比 runner 自己的憑證大得多。

### 把七個 job 合併成一個

* 好處：不動主機，也省得到一部分「最少一分鐘」的分鐘數。
* 壞處：不是這次要試點的 self-hosted，而且合併後一個檢查失敗就看不到其他檢查的結果。

### 開著自動更新

* 好處：不用人追版本，不會因為版本太舊而離線。
* 壞處：自動更新要寫入安裝目錄，執行檔就不能是 root 擁有，job 可以改掉 runner 本身，下一個 job 跑的就是被改過的 runner。

### 經 bundle 打包

* 好處：維持「playbook 只讀 `bundle/`」這條規則沒有例外。
* 壞處：runner 本來就要連外，打包不多任何保護，只多一個步驟；apt 套件也要另外處理離線安裝。

## More Information

* PRD：原 repo 的 `2026-12-10-self-hosted-ci-runner`（沒有搬過來）
* 規格：[`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)
* 打包與「主機不連 registry」的決定：原 repo 的 airgap 打包決策（依 digest 釘住，沒有搬過來）
* 「主機上沒有 GitHub 的憑證」的出處：原 repo 的服務 repo 以 submodule 納入的決策（沒有搬過來）
