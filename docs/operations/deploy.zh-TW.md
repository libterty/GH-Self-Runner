# 部署操作手冊

適用對象：要從 Mac 部署、更新或移除 GH-Self-Runner 的管理者。會用終端機、SSH、sudo 與 kubectl，Mac 上有這個 repo 的 clone。

這份文件說明怎麼在 Mac 上打包、把 k3s、觀測元件（Loki、Grafana、Alloy）與 CI runner 共用池部署到一台 Linux 主機，怎麼確認生效，以及怎麼移除。共用池本身的日常操作（PAT、並行數、回退、故障）見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)；系統怎麼運作見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md)、[`../spec/observability.zh-TW.md`](../spec/observability.zh-TW.md)、[`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

**目前只有 `local` 環境（Mac 上 OrbStack 的 arm64 機器），而且這份手冊還沒在 `local` 上從頭跑通過。** 程式與設定已經照 OrbStack 的機器改過（arm64 的 k3s 與 helm、amd64 的映像、不用 AppArmor 與 PSI、2 個 runner 的資源與 quota），但還沒有真的部署過，下面寫的輸出是預期值。下面這些只有部署才驗得到：

- amd64 的 runner、工具與觀測元件映像在 arm64 的 k3s 上經 Rosetta 跑得起來（Phase 0 只驗過一般的 amd64 映像）。
- listener 用自己的身分讀得到 kubelet 的 summary 與 Node 物件，`capacity_limit` 從 1 加到 2。
- 觀測元件的記憶體縮到 Loki 512Mi、Alloy 512Mi 之後不會被 OOM kill；2 個 runner 同時跑時 8 GiB 放得下。
- Memory QoS 讓 runner Pod 的 cgroup 有 `memory.high`；第二次部署除了兩個 PAT 的 Secret 之外 `changed=0`。

跑通之後把實測的輸出與時間補進這份手冊。正式主機還沒到，到了再補它的環境。

---

## 先看這裡

### 你要做什麼、照哪幾節

| 你要做什麼 | 照這幾節做 |
| --- | --- |
| 第一次部署一台主機 | 1 → 2 → 3 → 4 → 5 → 6 |
| 合併之後把新版部署上去 | 2 → 4 → 5 → 6（PAT 已經存過就跳過 3） |
| 只更新其中一段（k3s、觀測元件或共用池） | 5〈只重跑其中一段〉 |
| 打開或回退 kubelet 的 Memory QoS | 7 |
| 把東西拿掉 | 8〈移除〉 |
| 換成正式主機 | 9 |
| 部署失敗或結果不對 | 10〈常見故障〉；碰到第 11 節列的情況先停下來 |

### 整體流程

```text
Mac（repo 的 clone）                                       主機（local：OrbStack 的機器）
--------------------------------------------------------   ------------------------------
make doctor（第 1 節）
make deploy-bundle（第 2 節，打包到 bundle/）
make ci-pat-store FOR=both（第 3 節，存一次就好）
make deploy-site-check ENV=local（第 4 節，dry-run）  --SSH-->  唯讀比對
make deploy-site ENV=local（第 5 節）                  --SSH-->  k3s → 觀測元件 → 共用池
                                                               確認已生效（第 6 節）
```

打包與部署都在 Mac 上跑：Ansible 經 SSH 連主機，把 `bundle/` 裡的檔案複製過去匯入 k3s。主機不連外部 registry，也不放這個 repo。

---

## 1. 準備 Mac 與主機（第一次）

1. 檢查 Mac 上的工具：

   ```bash
   make doctor
   ```

   最後一行是 `All required tools are installed.`。缺的工具照它印的 `Install:` 指令裝。部署用的 `skopeo`、`python3`、`orb` 缺了不會讓結束碼變成 1，但打包與部署需要它們。
2. 安裝依賴並啟用 pre-commit：

   ```bash
   make install
   ```

3. 建 OrbStack 的 arm64 機器（名稱用 `inventories/local/hosts.example.yml` 的 `ansible_user`）：

   ```bash
   orb create --arch arm64 ubuntu:noble gh-self-runner-arm64
   ssh gh-self-runner-arm64@orb 'uname -m && sudo -n true && echo sudo-ok'
   ```

   印出 `aarch64` 與 `sudo-ok`。`sudo-ok` 沒出現代表 sudo 要密碼，之後的 `make deploy-*` 都要加 `ANSIBLE_ARGS=-K`。
4. 從範例複製 inventory（實際的檔案不進 git）：

   ```bash
   cp inventories/local/hosts.example.yml inventories/local/hosts.yml
   cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
   ```

   機器名稱不是 `gh-self-runner-arm64` 時，改 `hosts.yml` 的 `ansible_user`。主機要留在 `all.children.local.hosts` 底下：`local` 共用的設定（主機架構 arm64）在會進版控的 `inventories/local/group_vars/local.yml`，只對 `local` 這個 group 的主機生效，主機不在 group 裡時 preflight 會停。只屬於這台主機、不想進版控的覆寫寫在 `host_vars/gh-self-runner-local.yml`。**不要寫在 `hosts.yml` 的 `all.vars`，也不要寫在 `inventories/local/group_vars/all.yml`**：兩者的優先序都比 repo 根目錄的 `group_vars/all/` 低，會被預設值蓋掉。
5. 確認 Ansible 連得進去：

   ```bash
   uvx --from ansible-core==2.22.1 ansible -i inventories/local/hosts.yml all -m ping
   ```

   印出 `"ping": "pong"`。

---

## 2. 打包

在 Mac 上 repo 的根目錄，切到要部署的 commit（一般是已經合併的 `main`）：

```bash
git switch main && git pull --ff-only
make deploy-bundle
```

最後的 `PLAY RECAP` 是 `failed=0`。產出在 `bundle/`：k3s 與 helm、Loki、Grafana、Alloy 的 chart 與映像（skopeo 照 digest 存）、runner 與工具映像（docker buildx 從 `images/` 建），最後寫 `SHA256SUMS`。

```bash
cat bundle/ci-runner-image bundle/ci-tools-image
```

印出 `gh-self-runner-runner:<runner 版本>-<12 碼>` 與 `gh-self-runner-tools:<12 碼>`。

- `make deploy-bundle` **不帶 `ENV=`，也不用指定架構**：它只在 Mac 本機跑，不讀 inventory，所以 k3s 與 helm 的 amd64、arm64 兩份都打包（`bundle/k3s/<架構>/`、`bundle/helm/<版本>/linux-<架構>/`），部署時依 inventory 的 `host_arch` 取用。runner、工具與觀測元件的映像一律是 amd64（`image_arch`）。
- 不能用 `--check` 跑打包：`--check` 會跳過所有指令，等於沒打包。
- 第一次打包要下載 k3s、chart 與映像，需要多久還沒量過；已經下載過的不重抓。
- Docker Desktop 要開著（`docker buildx` 要用）。

---

## 3. 存 PAT（第一次或換 PAT 時）

共用池的 listener 與探測各要一把 GitHub fine-grained PAT，權限見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)〈準備 GitHub token〉。存一次就好，之後每次部署都從加密檔讀：

```bash
make ci-pat-store FOR=both
```

先問 PAT（不回顯），再問 vault 密碼；第一次建檔會再問一次確認，密碼至少 20 個字元。成功時印 `Stored the listener, probe PAT in inventories/local/ci-runner.vault. …`。

**這個檔案不進 git（`.gitignore` 擋住），要另外備份到 repo 以外的地方。** vault 密碼也只在你這裡，忘了就只能重建 PAT。

不想存加密檔時，可以在部署前設環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT`，或什麼都不設、等部署到共用池那一段時照提示輸入。

---

## 4. dry-run

```bash
make deploy-site-check ENV=local
```

sudo 要密碼時加 `ANSIBLE_ARGS=-K`。結尾 `failed=0`。dry-run 不讀加密檔、不問 PAT、不建 Secret。

**dry-run 通過不代表每一步都驗過了。** 能驗到多少取決於主機的狀態：

| 主機的狀態 | dry-run 驗得到什麼 |
| --- | --- |
| 還沒裝 k3s | preflight（環境、主機在不在環境的 group、`host_arch` 跟主機實際的架構、`lgtm_min_free_gb`、資料磁碟）與 k3s 的檔案比對。需要叢集的部分都跳過，每一項印一行 `[WARNING] --check: …`：manifest 跟叢集的差異、containerd 裡的映像、helm release 的降版檢查、Grafana 的 admin 密碼在不在 |
| 已經部署過 | 每份 manifest 會跟叢集比對；設定沒變時 `changed=0` |
| 任何狀態 | helm 的 install／upgrade 是 command，`--check` 一律跳過，不算 changed。改了 Loki、Grafana、Alloy 的 values 時，dry-run 看不出 release 要升級，正式跑才會升 |

k3s 裝了但 API 沒回應時，dry-run 當成沒有叢集，只印警告、不失敗。所以 dry-run 通過不代表叢集是好的。

---

## 5. 部署

```bash
make deploy-site ENV=local
```

- `inventories/local/ci-runner.vault` 存在時，make 會加 `--ask-vault-pass`，playbook 一開始就問 `Vault password:`，不會等到 k3s 與觀測元件裝完才問。
- 沒有加密檔時，到共用池那一段才讀 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 或提示輸入。沒有 listener 的 PAT 就停在那裡，前面裝好的 k3s 與觀測元件不受影響，補上 PAT 後重跑 `make deploy-runner ENV=local` 即可。
- 順序是 preflight → `deploy_k3s.yml` → `deploy_observability.yml` → `deploy_runner.yml`。preflight 只做檢查：inventory 不在 `github_runner_environments`、主機不在環境的 group、`host_arch` 跟主機實際的架構不符、`lgtm_min_free_gb` 不是數字、資料磁碟剩不到 `lgtm_min_free_gb` 時，在動主機之前就停。單獨跑 `make deploy-k3s` 沒有 preflight，不會核對架構，第一次部署一律用 `make deploy-site`。

結尾 `failed=0`。接著馬上再跑一次：

```bash
make deploy-site ENV=local
```

**第二次除了兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外要是 `changed=0`**，不是的話停下來看是哪個 task 改了東西（見〈常見故障〉）。

### 只重跑其中一段

每支都要 `ENV=`，都有對應的 `-check` 做 dry-run：

| 指令 | 做什麼 | 前提 |
| --- | --- | --- |
| `make deploy-k3s ENV=local` | 裝或升 k3s 與這個 repo 的 helm | 打包過 |
| `make deploy-observability ENV=local` | 裝或升 Loki、Grafana、Alloy | `deploy-k3s` 跑過：它先唯讀確認 k3s Ready、helm 與部署目錄都在，不在就停 |
| `make deploy-runner ENV=local` | 部署或升級共用池，並把 CI 的 dashboard 與告警規則放進 Grafana | `deploy-observability` 跑過（Grafana 要帶 dashboard 與告警的 sidecar，沒有就在改任何東西之前停下）；PAT 的讀法同第 5 節 |

---

## 6. 確認已生效

### 叢集裡的物件

在主機上（`ssh gh-self-runner-arm64@orb`）：

```bash
sudo k3s kubectl get nodes -o wide
sudo k3s kubectl get pods -A
sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -A
sudo k3s kubectl -n monitoring get configmap -l 'gh-self-runner/grafana-dashboard=true'
sudo k3s kubectl -n monitoring get configmap -l 'gh-self-runner/grafana-alert=true'
sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
```

| 指令 | 正常 |
| --- | --- |
| `get nodes` | 一個 node，`Ready`，版本是 `group_vars/all/versions.yml` 的 `k3s_version` |
| `get pods -A` | `kube-system`、`monitoring`、`ci-runners` 的 Pod 都是 `Running`（`helm-install-*` 是 `Completed`） |
| `helm list -A` | `loki`、`grafana`、`alloy` 都是 `deployed` |
| `get configmap -l …` | dashboard 那行是 `grafana-dashboard-ci-runner` 一份，告警那行是 `grafana-alert-ci-runner` 一份（`deploy-runner` 跑過才有） |
| `ci-runners` | `ci-listener` 是 `1/1`；`ci-probe` 的 CronJob 在（沒給探測的 PAT 時沒有） |

共用池更細的檢查照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)〈確認健康〉。

### Grafana

Grafana 不開 ingress，要從 Mac 經 SSH 轉過來。先在主機上開 port-forward：

```bash
sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
```

另一個 Mac 的終端機：

```bash
ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
```

瀏覽器開 `http://127.0.0.1:3000`，帳號 `admin`。密碼在 `monitoring` 的 Secret `grafana-admin`，在主機上查：

```bash
sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
```

| 看什麼 | 正常 |
| --- | --- |
| **Dashboards → CI** | 一份「CI runner」，標 provisioned |
| **Alerting → Alert rules** 的 `CI` 資料夾 | 「Runner cannot pick up jobs」「Probe is not running」「Runner Pod cannot be scheduled」是 Normal；「Job may be stuck (not implemented)」「Queue time exceeds SLO」是 Paused |
| **Explore** 選 Loki，查 `{namespace="ci-runners"}` | 列得出 listener 與探測的 JSON 事件 |

Grafana 的 admin 密碼由 playbook 第一次部署時在叢集裡產生，不經過 Mac、不進 repo。Secret 被刪掉時下次部署會產生一個新的。

---

## 7. kubelet 的 Memory QoS

`k3s_memory_qos_enabled`（`group_vars/all/k3s.yml`，預設 `true`）讓 `roles/k3s` 寫出 `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`，部署時 k3s 會重啟。打開之後：

- 每個 Burstable 的 Pod 都會被設 `memory.high = request + 0.9 x (limit - request)`（沒有 limit 時以節點可配置記憶體代入），用量貼近它會被拖慢，但超過 `memory.max` 仍會被 OOM kill。runner Pod（requests 1Gi、limits 2Gi）約在 1.9Gi 開始被拖慢。
- Guaranteed 的 Pod（Loki、Grafana、Alloy、listener）不受影響。
- 前提是主機用 cgroup v2。

部署後確認：

1. kubelet 吃到設定（在主機上）：`sudo k3s kubectl get --raw /api/v1/nodes/$(hostname)/proxy/configz`，`memoryThrottlingFactor` 是 0.9。
2. 找一個**重啟後新建**的 runner Pod，確認它的 cgroup 有 `memory.high` 而且小於 `memory.max`（重啟前就在跑的容器不會被設）。

kubelet 起不來、節點一直 NotReady 時，照下面回退。**回退完成之前不部署其他東西。**

1. 在 `inventories/local/host_vars/gh-self-runner-local.yml` 加 `k3s_memory_qos_enabled: false`。
2. 重跑 `make deploy-k3s ENV=local`。這會把 `20-memory-qos.conf` 備份成 `20-memory-qos.conf.bak-<時間>`（副檔名不是 `.conf`，kubelet 不會讀）、刪掉原檔並重啟 k3s。
3. 在主機上確認 kubelet 起來：

   ```bash
   sudo systemctl is-active k3s
   sudo k3s kubectl get nodes
   ls /var/lib/rancher/k3s/agent/etc/kubelet.conf.d/
   ```

   `is-active` 是 `active`、node 是 `Ready`、目錄裡沒有 `20-memory-qos.conf`，才算回退完成。

Ansible 本身跑不動（例如 k3s 起不來導致 `Wait until the node is Ready` 逾時）時，在主機上手動刪掉那個檔再 `sudo systemctl restart k3s`。之後仍要照上面把變數設成 `false` 重跑，否則下次部署會寫回來。

---

## 8. 移除

依要拿掉多少選一種。

### 只拿掉共用池

照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)〈全部移除〉。核心是：

```bash
make remove-runner ENV=local
```

k3s 與觀測元件不受影響。

### 拿掉觀測元件

沒有 playbook，在主機上手動做（未實測）。先拿掉共用池（`make remove-runner` 會一併清掉 Grafana 裡 CI 的 dashboard、告警規則與 `CI` 資料夾，要在 Grafana 還在的時候做），否則它的告警與 dashboard 會失去對象：

```bash
for release in alloy grafana loki; do
  sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml uninstall "$release" -n monitoring
done
sudo k3s kubectl delete namespace monitoring --wait --timeout 300s
sudo rm -rf /var/lib/gh-self-runner-lgtm
```

每個 `uninstall` 印 `release "<名稱>" uninstalled`，最後 `get namespace monitoring` 是 `NotFound`。Loki 與 Grafana 的資料在 PVC 裡，刪掉 namespace 會一起刪掉。下次 `make deploy-observability ENV=local` 會從頭裝，Grafana 的 admin 密碼會換新。

### 整台拿掉

`local` 最簡單的做法是直接刪掉 OrbStack 的機器，裡面的 k3s、資料與 PAT 的 Secret 一起消失：

```bash
orb delete gh-self-runner-arm64
```

刪之前先照〈只拿掉共用池〉的 GitHub 那幾步（把被服務 repo 的 `CI_SELF_HOSTED` 改成 `false`、刪 scale set），否則 GitHub 上的 scale set 會留著。Mac 上的 `bundle/`、`inventories/local/hosts.yml`、`host_vars` 與 `ci-runner.vault` 不受影響，要重建機器時可以直接用。

不能刪機器的主機（例如之後的正式主機），k3s 安裝時留了 `/usr/local/bin/k3s-uninstall.sh`，跑它會停掉 k3s 並刪掉 `/var/lib/rancher/k3s`（未在這個 repo 實測）；之後再刪 `/var/lib/gh-self-runner` 與 `/var/lib/gh-self-runner-lgtm`。

---

## 9. 換環境要換什麼

正式主機還沒到。到了之後要加的東西：

| 值 | `local` | 正式主機 |
| --- | --- | --- |
| `ENV=` | `local` | 新的環境名稱（`inventories/<環境>/` 的目錄名稱） |
| inventory | `inventories/local/hosts.yml`，`ansible_host: orb` | 新目錄，從 `local` 的範例複製，`ansible_host` 換成主機名稱或 IP |
| 允許部署的環境 | `group_vars/all/github_runner.yml` 的 `github_runner_environments` 有 `local` | 把新環境加進去，不然 preflight 與 `deploy_runner.yml` 都會停 |
| 主機架構 | `inventories/local/group_vars/local.yml` 的 `host_arch: arm64`（Rosetta 跑 amd64 映像） | 預期 amd64，就是預設值；不是的話在新環境的 `group_vars/<環境>.yml` 覆寫 |
| 資源與 quota | `inventories/local/group_vars/local.yml`：2 個 runner、quota 照 2 個重算、觀測元件的記憶體與 PVC 縮小、`lgtm_min_free_gb: 10` | 依主機的 CPU 與記憶體重算 `github_runner_max_runners` 與 `github_runner_quota_*`，寫在新環境的 `group_vars/<環境>.yml` |
| PAT 加密檔 | `inventories/local/ci-runner.vault` | `make ci-pat-store FOR=both ENV=<環境>` 另存一份 |
| 部署前同意 | 不用 | 規則等主機到了再定 |

---

## 10. 常見故障

依停下來的階段找。碰到第 11 節列的情況，先停下來。

### preflight

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 停在 `Check that this inventory is an environment GH-Self-Runner deploys to` | `ENV` 指的目錄名稱不在 `github_runner_environments` | 確認 `ENV=` 打對。新環境要先加進清單，開 PR 合併 |
| 停在 `Check that the host is in the group named after its environment` | `hosts.yml` 的主機直接放在 `all.hosts`，或放在別的 group。這時 `group_vars/<環境>.yml` 不會載入 | 照 `hosts.example.yml` 把主機移到 `all.children.<環境>.hosts` 底下 |
| 停在 `Check the values every host must set` | `host_arch` 不是 `bundle_host_archs` 裡的值、`image_arch` 不是 `amd64` 或 `arm64`，或 `lgtm_min_free_gb` 不是數字 | 看 `group_vars/<環境>.yml`、`host_vars` 與 `-e` 傳的值 |
| 停在 `Check that the host has the CPU architecture host_arch says` | 主機實際的架構跟 `host_arch` 不符：`group_vars/<環境>.yml` 寫錯，或連到了別台主機 | 在主機上 `uname -m`（`aarch64` 是 arm64、`x86_64` 是 amd64），跟訊息裡的 `host_arch` 比 |
| 停在 `Stop when there is not enough free disk space for the observability stack` | local-path 目錄 `/var/lib/rancher/k3s/storage` 所在的檔案系統剩不到 `lgtm_min_free_gb`（預設 25 GB）。這時什麼都還沒改 | 在主機上 `df -h /var/lib/rancher/k3s`。清出空間，或確認空間夠之後在 `group_vars/<環境>.yml` 調低 `lgtm_min_free_gb`（`local` 是 10） |

### 打包與匯入映像

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| `make deploy-bundle` 停在 `Check that the tools the bundle needs are installed` | Mac 上少了 skopeo、docker（含 buildx）或 helm | `make doctor`，照它印的指令裝 |
| 匯入停在「`<bundle_dir>` or the SHA256SUMS in it does not exist, or is writable by group or other」 | 沒打包，或有人改過 `bundle/` 的權限，或打包中途失敗 | 確認沒有別人動過 `bundle/`，`chmod -R go-w bundle` 後重跑 `make deploy-bundle` |
| 停在「`<映像>` 在 containerd 裡的 digest 是…，images.yml 釘的是…」 | containerd 裡的映像不是釘的那一個。訊息說已經把它刪掉了 | 重跑同一支 playbook 會重新匯入。還是不符就是 `images.yml` 的 digest 釘成多平台 index，要改成 amd64 的 manifest |
| Pod 停在 `ErrImageNeverPull` | 映像沒匯入（例如改了版本卻沒重新打包），或 containerd 少了 `repository@digest` 這筆名稱 | `sudo k3s crictl images --digests` 看有沒有那個映像、DIGEST 欄是不是 `<none>`。重跑 `make deploy-bundle` 與對應的 `make deploy-*` |

### 主機與 k3s

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| `deploy-k3s` 裝完 k3s 卻起不來，或系統 Pod 停在 `CreateContainerError`，訊息有 `seccomp is not supported` | 裝到的是 amd64 的 k3s，在 arm64 的機器上被 Rosetta 轉譯執行。通常是單獨跑了 `make deploy-k3s`（沒有 preflight），而主機不在 `local` 這個 group，`host_arch` 停在預設的 `amd64` | 在主機上 `file /usr/local/bin/k3s`，是 x86-64 就是這個原因。照 `hosts.example.yml` 把主機放進 `local` 的 group，再跑 `make deploy-site ENV=local`，preflight 會先核對架構 |
| 停在 `Check the installed k3s version before changing anything` | 主機上的 k3s 比 `k3s_version` 新：k3s 只升不降 | 確認 `versions.yml` 的版本。真的要降版就先照〈移除〉拿掉 k3s |
| `deploy-observability` 停在「k3s is not Ready yet, or … is missing」 | `deploy-k3s` 還沒跑過或沒跑完 | 先 `make deploy-k3s ENV=local`，或用 `make deploy-site ENV=local` 照順序跑 |
| 第二次 `deploy-site` 的 `changed` 除了兩個 PAT 的 Secret 之外不是 0 | 某個 task 每次都改東西，或主機上有人手動改過 | 看哪些 task 是 `changed`。`kube` 套用的 manifest 會先 `kubectl diff`，有差才 apply；有 changed 代表叢集裡的物件真的跟 render 出來的不同 |

### 觀測元件

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 停在「The existing `<release>` is …, which is newer than the target …; no downgrade」 | 叢集裡的 chart 比 `versions.yml` 的 `lgtm_charts` 新 | 確認 `versions.yml`。不降版：要嘛把版本改回新的，要嘛照〈移除〉拿掉觀測元件再裝 |
| 停在「Cannot read the version of the existing chart for `<release>`」 | `helm list` 回報的 chart 名稱不是 `<名稱>-<x.y.z>`，可能是別人裝的同名 release | 在主機上 `sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -n monitoring`，確認是誰裝的 |
| Grafana 的 CI dashboard 全部 No data | listener 與探測的 log 沒進 Loki：Alloy 沒在跑，或共用池還沒部署 | `sudo k3s kubectl -n monitoring get pods`；Explore 選 Loki 查 `{namespace="ci-runners"}` |

---

## 11. 遇到這些情況請停止操作

- 要部署到 `github_runner_environments` 以外的主機，或有人要求跳過 preflight。
- `inventories/*/ci-runner.vault`、`hosts.yml`、`host_vars/<主機>.yml` 出現在 `git status` 的待 commit 清單。
- 第二次 `make deploy-site` 有預期以外的 `changed`，而且看不出是誰改的。
- 要手動拿掉 namespace 的 finalizer、手動改 admission 規則，或為了讓部署過而刪掉叢集裡的 Secret。
- k3s 起不來、節點一直 NotReady，而且〈kubelet 的 Memory QoS〉的回退也救不回來。

停下來後把指令、完整輸出與 `git log --oneline -1` 留下來，開一個 Bug issue。

---

## 12. 指令速查

細節在各節。全部在 Mac 上 repo 的根目錄跑，除非註明「主機」。

```bash
setopt interactive_comments 2>/dev/null || true
# 檢查工具（第 1 節）
make doctor
# 打包（第 2 節）
make deploy-bundle
# 存 PAT，存一次就好（第 3 節）
make ci-pat-store FOR=both
# dry-run（第 4 節）
make deploy-site-check ENV=local
# 部署，加密檔存在時會問 vault 密碼（第 5 節）
make deploy-site ENV=local
# 只重跑其中一段（第 5 節）
make deploy-k3s ENV=local
make deploy-observability ENV=local
make deploy-runner ENV=local
# 進主機
ssh gh-self-runner-arm64@orb
# 主機：看所有 Pod（第 6 節）
sudo k3s kubectl get pods -A
# 主機：Grafana 的 port-forward（第 6 節），Mac 另開一個終端機接 ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
# 移除共用池（第 8 節）
make remove-runner ENV=local
# 整台拿掉 local（第 8 節）
orb delete gh-self-runner-arm64
```
