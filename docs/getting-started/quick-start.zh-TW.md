[English](./quick-start.md) | **繁體中文**

# 快速上手

從 Mac 把 k3s、觀測元件（Loki、Grafana、Alloy）與 runner 共用池部署到 `local` 環境，也就是 Mac 上 OrbStack 的 arm64 機器。除非步驟另外寫明，指令都在 Mac 上這個 repo 的根目錄跑。這套流程 2026-12-18 在一台全新的 `local` 機器上從頭跑通過（[驗證了什麼](../spec/ci-runner.zh-TW.md#在-local-實際驗證過的)）。只重跑其中一段、kubelet 的 Memory QoS、移除、換到別台主機，見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md)。

```text
Mac（這個 repo 的 clone）                               主機（local：OrbStack 的機器）
-----------------------------------------------------   ----------------------------------
make deploy-bundle             （步驟 2，打包到 bundle/）
make ci-pat-store FOR=both     （步驟 3，存一次就好）
make deploy-site-check ENV=local（步驟 4） --SSH-->  唯讀比對
make deploy-site ENV=local     （步驟 5）  --SSH-->  preflight -> k3s -> 觀測元件 -> 共用池
                                                        確認（步驟 6）
```

## 開始前

先備齊 [`requirements.zh-TW.md`](requirements.zh-TW.md) 列的東西，再做這兩件事：

1. 檢查工具、安裝依賴（同時啟用 pre-commit hook）：

   ```bash
   make doctor
   make install
   ```

   `make doctor` 最後一行是 `All required tools are installed.`。
2. 建 OrbStack 的機器，名稱要跟 `inventories/local/hosts.example.yml` 的 `ansible_user` 一樣：

   ```bash
   orb create --arch arm64 ubuntu:noble gh-self-runner-arm64
   ssh gh-self-runner-arm64@orb 'uname -m && sudo -n true && echo sudo-ok'
   ```

   印出 `aarch64` 與 `sudo-ok`。沒有 `sudo-ok` 代表 sudo 要密碼，下面每個 `make deploy-*` 都要加 `ANSIBLE_ARGS=-K`。

## 步驟 1 — 準備 inventory

1. 從範例複製，實際的檔案不進 git：

   ```bash
   cp inventories/local/hosts.example.yml inventories/local/hosts.yml
   cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
   ```

   把 `gh-self-runner-local.yml` 裡 `github_runner_repos` 的範例那一筆換成共用池要服務的 private repo，見 [repo 清單](../configuration/inventory.zh-TW.md#repo-清單)；清單是空的時候部署共用池會停下。機器名稱不是 `gh-self-runner-arm64` 時，改 `hosts.yml` 的 `ansible_user`。主機要留在 `all.children.local.hosts` 底下：`inventories/local/group_vars/local.yml` 的 `local` 設定只對這個 group 的主機生效，不在 group 裡 preflight 會停。**要覆寫的值寫在 `host_vars/gh-self-runner-local.yml`，不要寫在 `hosts.yml` 的 `all.vars` 或 `inventories/local/group_vars/all.yml`：兩者的優先序都比 `group_vars/all/` 的預設值低，會被蓋掉，而且不會有任何警告**（[inventory 的值放哪裡](../spec/k3s-host.zh-TW.md#inventory-的值放哪裡)）。
2. 確認 Ansible 連得進去：

   ```bash
   uvx --from ansible-core==2.22.1 ansible -i inventories/local/hosts.yml all -m ping
   ```

   印出 `"ping": "pong"`。

## 步驟 2 — 打包

切到要部署的 commit（一般是已經合併的 `main`）再打包。Docker Desktop 要開著。

```bash
git switch main && git pull --ff-only
make deploy-bundle
cat bundle/ci-runner-image bundle/ci-tools-image
```

`PLAY RECAP` 是 `failed=0`，最後兩行是 `gh-self-runner-runner:<runner 版本>-<12 碼>` 與 `gh-self-runner-tools:<12 碼>`。

- `make deploy-bundle` 不帶 `ENV=`：它只在 Mac 上跑，k3s 與 helm 的 amd64、arm64 兩份都打包，部署時依 `host_arch` 取用。runner、工具與觀測元件的映像一律是 amd64。
- 打包沒有 dry-run：`--check` 會跳過所有指令，等於沒打包。
- 第一次要下載 k3s、chart 與映像，要多久還沒量過；下載過的不會重抓。

`bundle/` 裡有什麼見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md#打包)。

## 步驟 3 — 存 PAT

listener 與對帳 job 各要一把 fine-grained PAT（[要哪些權限](requirements.zh-TW.md#github)）；對帳那把以 `probe` 的名字存放。存進加密檔一次，之後每次部署都從那裡讀：

```bash
make ci-pat-store FOR=both
```

先問 PAT（不回顯），再問 vault 密碼；第一次建檔會再問一次確認，密碼至少 20 個字元。成功時印 `Stored the listener, probe PAT in inventories/local/ci-runner.vault. …`。`FOR=both` 讓兩把存同一個值；兩把是不同的 PAT 時，依序跑 `FOR=listener` 與 `FOR=probe`。

確認檔案是密文，而且 git 不會追蹤：

```bash
head -1 inventories/local/ci-runner.vault
git check-ignore inventories/local/ci-runner.vault
```

第一行是 `$ANSIBLE_VAULT;1.1;AES256`，第二個指令印出路徑。**把這個檔案備份到 repo 以外的地方；vault 密碼也只有你知道，兩者少一樣就只能重建 PAT。**

也可以不存加密檔：部署前設好 `CI_LISTENER_PAT` 與 `CI_PROBE_PAT`，或等部署到共用池那一段再照提示輸入。細節見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#部署怎麼拿到-pat)。

## 步驟 4 — dry-run

```bash
make deploy-site-check ENV=local
```

結尾 `failed=0`。dry-run 不讀加密檔、不問 PAT、不建 Secret。

**dry-run 通過不代表每一步都驗過了。** 還沒裝 k3s 的機器只跑得到 preflight 與 k3s 的檔案比對，需要叢集的部分都跳過，各印一行 `[WARNING] --check: …`。helm 的 install 與 upgrade 一律被 `--check` 跳過。主機在什麼狀態下驗得到什麼，見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md#dry-run-能驗到什麼)。

## 步驟 5 — 部署

```bash
make deploy-site ENV=local
```

- `inventories/local/ci-runner.vault` 存在時，一開始就問 `Vault password:`。
- 順序是 preflight → `deploy_k3s.yml` → `deploy_observability.yml` → `deploy_runner.yml`。preflight 只做檢查：環境、主機的 group、主機實際的架構跟 `host_arch`、剩餘磁碟，不符就在動主機之前停下。第一次部署一律用 `make deploy-site`；單獨跑 `make deploy-k3s` 不會經過 preflight。
- 沒有 listener 的 PAT 時停在共用池那一段，已經裝好的 k3s 與觀測元件不受影響；補上 PAT 後跑 `make deploy-runner ENV=local`。

結尾 `failed=0`。接著馬上再跑一次：

```bash
make deploy-site ENV=local
```

**第二次除了兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外要是 `changed=0`。** 有其他東西變了，代表某個 task 不是冪等的：停下來找出是哪一個，見 [`../operations/troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#從症狀找章節)。

## 步驟 6 — 確認

1. 在主機上（`ssh gh-self-runner-arm64@orb`）：

   ```bash
   sudo k3s kubectl get nodes -o wide
   sudo k3s kubectl get pods -A
   sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -A
   sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   | 指令 | 正常 |
   |---|---|
   | `get nodes` | 一個 node，`Ready`，版本是 `group_vars/all/versions.yml` 的 `k3s_version` |
   | `get pods -A` | `kube-system`、`monitoring`、`ci-runners` 的 Pod 都是 `Running`（`helm-install-*` 是 `Completed`） |
   | `helm list -A` | `loki`、`grafana`、`alloy` 都是 `deployed` |
   | `ci-runners` | `ci-listener` 是 `1/1`；`ci-reconcile` 的 CronJob 在（沒給探測的 PAT 時沒有） |
   | `reconciled` | 每個 scale set 一行：`github_runner_repos` 每個 repo 各有 `<repo>-push` 與 `<repo>-pr` |

2. 開 Grafana。Grafana 沒有 ingress：先在主機上開 port-forward，再從 Mac 另一個終端機用 SSH 轉過來：

   ```bash
   sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
   ```

   ```bash
   ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
   ```

   瀏覽器開 `http://127.0.0.1:3000`，帳號 `admin`。密碼是第一次部署時在叢集裡產生的，在主機上查：

   ```bash
   sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
   ```

   | 看哪裡 | 正常 |
   |---|---|
   | **Dashboards → CI** | 一份「CI runner」，標 provisioned |
   | **Alerting → Alert rules** 的 `CI` 資料夾 | 「Listener is not polling」「Runner Pods keep failing」「Runner cannot pick up jobs」「Listener cannot read the queue」「Reconcile is not running」「Runner Pod cannot be scheduled」是 Normal；「Job may be stuck (not implemented)」「Queue time exceeds SLO」是 Paused |
   | **Explore** 選 Loki，查 `{namespace="ci-runners"}` | 列得出 listener 與對帳的 JSON 事件 |

共用池完整的健康檢查（事件、名額、對帳結果、quota）見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#確認健康)。

## 下一步

- [`onboard-a-repository.zh-TW.md`](onboard-a-repository.zh-TW.md)：讓一個 repo 的 CI 改跑在共用池。那個 repo 把 `CI_SELF_HOSTED` 設成 `true` 之前，它的 job 都還跑在 `ubuntu-latest`。
- [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md)：只重跑其中一段、kubelet 的 Memory QoS、移除、換到別台主機、部署失敗怎麼查。
- [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)：共用池的日常維運：調並行數、升版、換 PAT、回退到 GitHub-hosted。
- [`../concepts/architecture.zh-TW.md`](../concepts/architecture.zh-TW.md)：共用池怎麼運作。
