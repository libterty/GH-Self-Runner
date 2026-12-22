[English](./deploy.md) | **繁體中文**

# 部署與主機維運

適用對象：要從 Mac 部署、更新或移除 GH-Self-Runner 的管理者。會用終端機、SSH、sudo 與 kubectl，Mac 上有這個 repo 的 clone。

這份文件涵蓋合併後重新部署、只重跑其中一段、確認部署已生效、kubelet 的 Memory QoS、移除，以及加一個環境。第一次部署新主機（工具、OrbStack 的機器、inventory、存 PAT）見[快速上手](../getting-started/quick-start.zh-TW.md)。共用池的日常操作（PAT、並行數、回退）見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)，症狀與修法見 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md)。系統怎麼運作見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md)、[`../spec/observability.zh-TW.md`](../spec/observability.zh-TW.md)、[`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

**repo 內建的環境裡，目前只部署過 `local`（Mac 上 OrbStack 的 arm64 機器），下面的指令都用它。** 2026-12-18 在乾淨的機器上跑 `make deploy-site ENV=local` 到 `failed=0`，第二次只有兩個 PAT 的 Secret 是 changed（見[主機與 k3s 的驗證狀態](../spec/k3s-host.zh-TW.md#驗證到哪裡)）。原生 amd64 主機上目前只部署過共用池：2026-12-22 在 Ubuntu 26.04 上對既有的 k3s 叢集跑 `make deploy-runner`（見[共用池的驗證狀態](../spec/ci-runner.zh-TW.md#在原生-amd64-主機上驗證到的)）。還沒驗證的：在原生 amd64 主機上跑 `make deploy-site`。repo 也內建這類主機的範例環境 `server`，還沒部署過；替自己的主機加環境見[加一個環境](#加一個環境)。

## 開始之前

打包與部署都在 Mac 上跑：Ansible 經 SSH 連主機，把 `bundle/` 裡的檔案複製過去匯入 k3s。主機不連外部 registry，也不放這個 repo。

```text
Mac（repo 的 clone）                                       主機（local：OrbStack 的機器）
--------------------------------------------------------   ------------------------------
make deploy-bundle（打包到 bundle/）
make deploy-site-check ENV=local（dry-run）           --SSH-->  唯讀比對
make deploy-site ENV=local                             --SSH-->  k3s → 觀測元件 → 共用池
                                                                確認已生效
```

| 規則 | 原因 |
| --- | --- |
| `make deploy-bundle` 不帶 `ENV=` | 它只在 Mac 本機跑，不讀 inventory |
| 其他的 `make deploy-*` 與 `make remove-runner` 一定要帶 `ENV=local` | 不帶 `ENV` 時 make 印出 `Specify an environment: …` 與可用的環境，不跑 Ansible |
| 主機的 sudo 要密碼時加 `ANSIBLE_ARGS=-K` | `ssh gh-self-runner-arm64@orb 'sudo -n true && echo sudo-ok'` 印出 `sudo-ok` 就是不用 |
| 進主機用 `ssh gh-self-runner-arm64@orb` | 機器名稱是 `inventories/local/hosts.yml` 的 `ansible_user` |

## 合併後重新部署

在 Mac 上 repo 的根目錄跑。存 PAT 這步可以跳過：每次部署都會讀 `inventories/local/ci-runner.vault` 裡存好的 PAT（要存或換 PAT 見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#換-pat)）。環境從 v0.4.0 以前的版本升上來時，先照[升級到 v0.4.0](runner-pool.zh-TW.md#升級到-v040) 做：探測的 PAT 要縮減權限，也有幾個變數拿掉了。

### 第 1 步：打包

切到要部署的 commit（一般是已經合併的 `main`）再打包：

```bash
git switch main && git pull --ff-only
make deploy-bundle
cat bundle/ci-runner-image bundle/ci-tools-image
```

最後的 `PLAY RECAP` 是 `failed=0`，最後兩行是 `gh-self-runner-runner:<runner 版本>-<12 碼>` 與 `gh-self-runner-tools:<12 碼>`。

- bundle 裡有 k3s 與 helm、Loki、Grafana、Alloy 的 chart 與映像（skopeo 照 digest 存）、runner 與工具映像（docker buildx 從 `images/` 建），以及一份 `SHA256SUMS`。
- k3s 與 helm 的 amd64、arm64 兩份都打包（`bundle/k3s/<架構>/`、`bundle/helm/<版本>/linux-<架構>/`），部署時依 inventory 的 `host_arch` 取用。runner、工具與觀測元件的映像一律是 amd64（`image_arch`）。
- 不要用 `--check` 打包：`--check` 會跳過所有指令，等於沒打包。
- Docker Desktop 要開著（`docker buildx` 要用）。已經下載過的不重抓；第一次打包要多久還沒量過。

### 第 2 步：dry-run

```bash
make deploy-site-check ENV=local
```

結尾 `failed=0`。dry-run 不讀 PAT 的加密檔、不問 PAT、不建 Secret。相信結果之前先看下一節。

### 第 3 步：部署

```bash
make deploy-site ENV=local
```

- `inventories/local/ci-runner.vault` 存在時，make 會加 `--ask-vault-pass`，playbook 一開始就問 `Vault password:`，不會等到 k3s 與觀測元件裝完才問。
- 沒有加密檔時，共用池那一段讀 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 或提示輸入。沒有 listener 的 PAT 就停在那裡，前面裝好的 k3s 與觀測元件不受影響，補上 PAT 後跑 `make deploy-runner ENV=local`。
- 順序是 preflight → `deploy_k3s.yml` → `deploy_observability.yml` → `deploy_runner.yml`。preflight 只做檢查：inventory 不是[合法的環境](#加一個環境)、主機不在環境的 group、`host_arch` 跟主機實際的架構不符、`lgtm_min_free_gb` 不是數字、資料磁碟剩不到 `lgtm_min_free_gb` 時，在動主機之前就停。單獨跑 `make deploy-k3s` 沒有 preflight，不會核對架構，所以第一次部署一律用 `make deploy-site`。

結尾 `failed=0`。

### 第 4 步：再跑一次

```bash
make deploy-site ENV=local
```

**第二次除了兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外要是 `changed=0`。** 有其他 changed 就停下來，找出是哪個 task 改了東西（見[主機與 k3s](troubleshooting.zh-TW.md#主機與-k3s)）。接著照[確認已生效](#確認已生效)檢查結果。

### dry-run 驗得到什麼

**dry-run 通過不代表每一步都驗過了。** 能驗到多少取決於主機的狀態：

| 主機的狀態 | dry-run 驗得到什麼 |
| --- | --- |
| 還沒裝 k3s | preflight（環境、主機在不在環境的 group、`host_arch` 跟主機實際的架構、`lgtm_min_free_gb`、資料磁碟）與 k3s 的檔案比對。需要叢集的部分都跳過，每一項印一行 `[WARNING] --check: …`：manifest 跟叢集的差異、containerd 裡的映像、helm release 的降版檢查、Grafana 的 admin 密碼在不在 |
| 已經部署過 | 每份 manifest 會跟叢集比對；設定沒變時 `changed=0`。Loki、Grafana、Alloy 的 release 要安裝或升級時，印 `--check: helm release <名稱> will install`（或 `will upgrade`）並算 changed |
| 任何狀態 | helm 的安裝或升級本身是 command，`--check` 會跳過。新的 values 能不能用，正式跑才看得到 |

k3s 裝了但 API 沒回應時，dry-run 當成沒有叢集，只印警告，所以 dry-run 通過不代表叢集是好的。細節見[主機與 k3s](../spec/k3s-host.zh-TW.md#dry-run-能驗到什麼)與[觀測元件](../spec/observability.zh-TW.md#dry-run-能驗到什麼)。

## 只重跑其中一段

每支都要 `ENV=`，都有對應的 `-check` 做 dry-run：

| 指令 | 做什麼 | 前提 |
| --- | --- | --- |
| `make deploy-k3s ENV=local` | 裝或升 k3s 與這個 repo 的 helm | 打包過 |
| `make deploy-observability ENV=local` | 裝或升 Loki、Grafana、Alloy | `deploy-k3s` 跑過：它先唯讀確認 k3s Ready、helm 與部署目錄都在，不在就停 |
| `make deploy-runner ENV=local` | 部署或升級共用池，並把 CI 的 dashboard 與告警規則放進 Grafana | k3s 連得上，且 Grafana 帶有 dashboard 與告警的 sidecar（例如跑過 `deploy-observability`；沒有就在改任何東西之前停下）。部署目錄由它自己建立，不一定要先跑 `deploy-k3s`；PAT 的讀法同[第 3 步：部署](#第-3-步部署) |

有 AppArmor 的主機上，`make deploy-k3s` 裝或升級 k3s 之後，也要做[主機的 k3s 變更之後](runner-pool.zh-TW.md#主機的-k3s-變更之後)的步驟。共用叢集由別人升級 k3s 時，也要做同樣的步驟。

## 確認已生效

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
| `get pods -A` | `kube-system`、`monitoring`、`ci-runners` 的 Pod 都是 `Running`（`helm-install-*` 是 `Completed`）。在 `local` 上，Grafana 的 Pod 冷啟動約 5 分鐘才 Ready |
| `helm list -A` | `loki`、`grafana`、`alloy` 都是 `deployed` |
| `get configmap -l …` | dashboard 那行是 `grafana-dashboard-ci-runner` 一份，告警那行是 `grafana-alert-ci-runner` 一份（`deploy-runner` 跑過才有） |
| `ci-runners` | `ci-listener` 是 `1/1`；`ci-reconcile` 的 CronJob 在（沒給探測的 PAT 時沒有）；沒有 `ci-probe` 的 CronJob |

共用池更細的檢查見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#確認健康)。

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

| 看哪裡 | 正常 |
| --- | --- |
| **Dashboards → CI** | 一份「CI runner」，標 provisioned |
| **Alerting → Alert rules** 的 `CI` 資料夾 | 「Listener is not polling」「Runner Pods keep failing」「Runner cannot pick up jobs」「Listener cannot read the queue」「Reconcile is not running」「Runner Pod cannot be scheduled」是 Normal；「Job may be stuck (not implemented)」「Queue time exceeds SLO」是 Paused |
| **Explore** 選 Loki，查 `{namespace="ci-runners"}` | 列得出 listener 與對帳的 JSON 事件 |

Grafana 的 admin 密碼由 playbook 第一次部署時在叢集裡產生，不經過 Mac、不進 repo。Secret 被刪掉時，下次部署會產生一個新的。

## 開關 kubelet 的 Memory QoS

`k3s_memory_qos_enabled`（`group_vars/all/k3s.yml`，預設 `true`）讓 `roles/k3s` 寫出 `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`，部署時 k3s 會重啟。打開之後：

- 每個 Burstable 的 Pod 都會被設 `memory.high = request + 0.9 x (limit - request)`（沒有 limit 時以節點可配置記憶體代入）。用量貼近它會被拖慢，但超過 `memory.max` 仍會被 OOM kill。runner Pod（requests 1Gi、limits 2Gi）約在 1.9Gi 開始被拖慢。
- Guaranteed 的 Pod（Loki、Grafana、Alloy、listener）不受影響。
- 前提是主機用 cgroup v2。

部署後確認：

1. kubelet 吃到設定。在主機上跑 `sudo k3s kubectl get --raw /api/v1/nodes/$(hostname)/proxy/configz`，`memoryThrottlingFactor` 是 0.9。
2. 找一個**重啟後新建**的 Burstable Pod，確認它容器的 cgroup 有 `memory.high`，而且小於 `memory.max`。`memory.high` 設在容器的 cgroup，不在 Pod 的 cgroup；Pod 那一層仍是 `memory.high=max`。runner Pod 只活到它的 job 結束；每 5 分鐘建一次的對帳 Pod 也可以拿來看，套的是同一條公式。重啟前就在跑的容器不會被設。

kubelet 起不來、節點一直 NotReady 時，照下面關掉。**關掉之前不部署其他東西。**

1. 在 `inventories/local/host_vars/gh-self-runner-local.yml` 加 `k3s_memory_qos_enabled: false`。
2. 跑 `make deploy-k3s ENV=local`。它會把 `20-memory-qos.conf` 備份成 `20-memory-qos.conf.bak-<時間>`（副檔名不是 `.conf`，kubelet 不會讀）、刪掉原檔並重啟 k3s。
3. 在主機上確認 kubelet 起來了：

   ```bash
   sudo systemctl is-active k3s
   sudo k3s kubectl get nodes
   ls /var/lib/rancher/k3s/agent/etc/kubelet.conf.d/
   ```

   `is-active` 印 `active`、node 是 `Ready`、目錄裡沒有 `20-memory-qos.conf`，才算完成。

Ansible 本身跑不動（例如 k3s 起不來，`Wait until the node is Ready` 逾時）時，在主機上手動刪掉那個檔，再 `sudo systemctl restart k3s`。之後仍要照上面把變數設成 `false` 重跑，否則下次部署會寫回來。

## 移除

依要拿掉多少選一種。

### 只拿掉共用池

照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#全部移除) 做。核心是：

```bash
make remove-runner ENV=local
```

k3s 與觀測元件不受影響。

### 拿掉觀測元件

沒有 playbook，在主機上手動做（未實測）。先拿掉共用池：`make remove-runner` 會一併清掉 Grafana 裡 CI 的 dashboard、告警規則與 `CI` 資料夾，要在 Grafana 還在的時候做，否則那些告警與 dashboard 會失去對象。

```bash
for release in alloy grafana loki; do
  sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml uninstall "$release" -n monitoring
done
sudo k3s kubectl delete namespace monitoring --wait --timeout 300s
sudo rm -rf /var/lib/gh-self-runner-lgtm
```

每個 `uninstall` 印 `release "<名稱>" uninstalled`，之後 `sudo k3s kubectl get namespace monitoring` 回 `NotFound`。Loki 與 Grafana 的資料在 PVC 裡，會跟著 namespace 一起刪掉。下次 `make deploy-observability ENV=local` 會從頭裝，Grafana 的 admin 密碼會換新。

### 整台拿掉

`local` 最簡單的做法是直接刪掉 OrbStack 的機器，裡面的 k3s、資料與 PAT 的 Secret 一起消失：

```bash
orb delete gh-self-runner-arm64
```

刪之前先做[拿掉共用池](runner-pool.zh-TW.md#全部移除)的 GitHub 那幾步（把每個被服務 repo 的 `CI_SELF_HOSTED` 改成 `false`、刪 scale set），否則 GitHub 上的 scale set 會留著。Mac 上的 `bundle/`、`inventories/local/hosts.yml`、`host_vars` 與 `ci-runner.vault` 不受影響，重建機器時可以直接用。

不能刪機器的主機（例如之後的正式主機），用 k3s 安裝時留下的 `/usr/local/bin/k3s-uninstall.sh`，前後照下面的步驟做。未實測：這些步驟是讀 `group_vars/all/versions.yml` 釘住的 k3s `install.sh`（v1.37.3+k3s1）整理出來的，沒有在這個 repo 實際跑過。

這支腳本會停掉 k3s，刪掉 k3s 執行檔、它的 systemd unit、`/etc/rancher/k3s`、`/var/lib/rancher/k3s`、`/var/lib/kubelet` 與 `/run/k3s`。有兩點跟你預期的可能不一樣：

- `/usr/local/bin/kubectl`、`crictl`、`ctr` 只要是 symlink 就會被刪，不管指向哪裡。安裝時只在指令原本不存在時才建這些連結，所以如果機器上的 `kubectl` 原本就是指向別的工具（例如 Docker Desktop）的 symlink，解除安裝會把那個工具弄壞。安裝時設 `INSTALL_K3S_SYMLINK=skip` 也沒用：它只讓安裝不建連結，解除安裝照樣刪掉這些路徑上的 symlink。
- 會留下 `/etc/rancher/node`（k3s 的節點密碼）與兩個空目錄 `/etc/rancher`、`/var/lib/rancher`。

1. 先照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#全部移除) 拿掉共用池，包括 `make remove-runner ENV=<環境>` 與 GitHub 那幾步。`make remove-runner` 除了提醒 scale set 還在，也會卸載並刪掉 AppArmor 設定檔 `/etc/apparmor.d/gh-self-runner-runner`，以及舊版留在主機上的 `/etc/apparmor.d/ci-runner`。k3s 的解除安裝兩者都不動。
2. 在主機上看這三個指令指向哪裡：

   ```bash
   for cmd in kubectl crictl ctr; do printf '%s -> %s\n' "/usr/local/bin/$cmd" "$(readlink "/usr/local/bin/$cmd")"; done
   ```

   k3s 安裝建的連結會印 `-> k3s`。`->` 後面是空的，代表那個路徑不是 symlink（是一般檔案或不存在），解除安裝不會動它。
3. 把沒有指向 `k3s` 的 symlink 先移開。先確認沒有 `.keep` 檔擋路：

   ```bash
   for f in /usr/local/bin/kubectl.keep /usr/local/bin/crictl.keep /usr/local/bin/ctr.keep; do
     if [ -e "$f" ] || [ -L "$f" ]; then echo "stop: $f already exists"; fi
   done
   ```

   只要印出任何一行 `stop:`，代表那裡已經有先前留下或別的工具放的 `.keep` 檔，直接移開會蓋掉它。不要繼續：先用 `ls -la` 看它是什麼，放回原本的名稱或搬到別處，再跑一次檢查，直到什麼都不印。接著移開連結；第二段會把移開的路徑寫進 `/var/tmp/k3s-moved-links`：

   ```bash
   : > /var/tmp/k3s-moved-links
   for cmd in kubectl crictl ctr; do
     f="/usr/local/bin/$cmd"
     if [ -L "$f" ] && [ "$(readlink "$f")" != k3s ]; then sudo mv "$f" "$f.keep" && echo "$f" >> /var/tmp/k3s-moved-links && echo "moved $f"; fi
   done
   ```

   每移開一個連結就印一行 `moved <路徑>`；三個都是 k3s 的就什麼都不印（清單檔是空的）。
4. 跑解除安裝：

   ```bash
   sudo /usr/local/bin/k3s-uninstall.sh
   ```

   它會印出每一個執行的指令，結束碼是 0；之後 `ls /usr/local/bin/k3s /usr/local/bin/k3s-uninstall.sh` 兩個都回 `No such file or directory`。如果印出 `Additional k3s services installed, skipping uninstall of k3s`，代表主機上還有另一個 k3s 服務，先停下來查清楚是什麼再繼續。
5. 照第 3 步寫的清單，只放回那一步移開的連結：

   ```bash
   while read -r f; do sudo mv "$f.keep" "$f" && echo "restored $f"; done < /var/tmp/k3s-moved-links
   rm /var/tmp/k3s-moved-links
   ```

   清單裡每放回一個就印一行 `restored <路徑>`（清單是空的就什麼都不印），`ls -la /usr/local/bin/kubectl` 又會指向原本的位置。
6. 刪掉解除安裝留下的東西，以及部署自己的目錄：

   ```bash
   sudo rm -rf /etc/rancher/node /var/lib/gh-self-runner /var/lib/gh-self-runner-lgtm
   sudo rmdir /etc/rancher /var/lib/rancher
   ```

   兩個目錄都是空的，`rmdir` 就什麼都不印。如果回 `Directory not empty`，代表 k3s 以外還有別的東西在用那個目錄，留著不要刪。

## 加一個環境

環境就是這個 repo 的一個目錄 `inventories/<環境>/`，不需要加進任何清單。目錄名稱符合 `^[a-z][a-z0-9_]*$`、`inventories/<環境>/group_vars/<環境>.yml` 存在、主機在 `<環境>` 這個 group 裡，`make deploy-site` 的 preflight 與 `make deploy-runner` 一開始的檢查就會接受它（見[怎樣算合法的環境](../spec/k3s-host.zh-TW.md#怎樣算合法的環境)）。加環境不會改到 `inventories/<環境>/` 以外任何進版控的檔案。

repo 內建兩個環境：

| 環境 | 機器 | 部署過 |
| --- | --- | --- |
| `local` | Mac 上 OrbStack 的 arm64 機器，2 個 runner | 有，也是唯一在真實機器上驗證過的環境 |
| `server` | 原生 amd64 主機的範例：8 vCPU、16 GiB 記憶體、100 GB 磁碟，4 個 runner | 沒有，還沒部署到任何主機 |

Linux 主機從 `server` 開始複製。下面的步驟用 `NEW_ENV` 代表新環境的名稱，先設好，例如 `NEW_ENV=build1`。名稱開頭是小寫字母，後面只能是小寫字母、數字或 `_`，不能有連字號。

注意：部署到正式主機前要先取得維護者同意，規則等那台主機到了再定。自己的測試機不需要。

### Step 1 — 複製範例環境

```bash
cp -R inventories/server "inventories/$NEW_ENV"
mv "inventories/$NEW_ENV/group_vars/server.yml" "inventories/$NEW_ENV/group_vars/$NEW_ENV.yml"
ls -R "inventories/$NEW_ENV"
```

列出來有 `hosts.example.yml`、`group_vars/<環境>.yml` 與 `host_vars/gh-self-runner-server.example.yml`。如果你自己的 `inventories/server/` 有 `hosts.yml`、`host_vars/*.yml` 或 `ci-runner.vault`，也會一起被複製過來；從新目錄刪掉它們，只留範例檔與 `group_vars/<環境>.yml`。

### Step 2 — 填主機資料

1. 把 `inventories/<環境>/hosts.example.yml` 裡 `children:` 底下的 group `server:` 改成 `<環境>:`。如果把主機 `gh-self-runner-server` 改名，`host_vars/` 的範例檔也要跟著改名。
2. 把範例複製成 Ansible 讀的檔案（兩個都不進版控）。下面的指令沿用主機名稱 `gh-self-runner-server`；主機改過名的話，兩個 `host_vars/` 檔名都換成新名稱：

   ```bash
   cp "inventories/$NEW_ENV/hosts.example.yml" "inventories/$NEW_ENV/hosts.yml"
   cp "inventories/$NEW_ENV/host_vars/gh-self-runner-server.example.yml" "inventories/$NEW_ENV/host_vars/gh-self-runner-server.yml"
   ```

3. 在 `hosts.yml` 把 `ansible_host` 換成主機名稱或 IP，`ansible_user` 換成有 sudo 的管理帳號。主機要有固定的 IPv4 位址（設靜態位址或在 DHCP 保留）：部署會把節點的 IPv4 位址寫進 listener 的 NetworkPolicy 與 `kubeletUrl`，位址一換就得重跑 `make deploy-runner ENV="$NEW_ENV"`。見[主機要先有的東西](../spec/k3s-host.zh-TW.md#主機要先有的東西)。
4. 在 `host_vars/<主機>.yml` 的 `github_runner_repos` 列出共用池要服務的 repo（見 [repo 清單](../configuration/inventory.zh-TW.md#repo-清單)）。

### Step 3 — 依機器大小設定共用池

從 `server` 複製來的 `group_vars/<環境>.yml` 是照 8 vCPU、16 GiB、100 GB 算的。機器大小不同時，先決定 runner 數 `N`，再重算下表每個值。每個 runner 的 limits 是 2 CPU、2048 MiB。

| `group_vars/<環境>.yml` 的值 | 公式 | `server`（N = 4） |
| --- | --- | --- |
| `github_runner_max_runners` | N | 4 |
| `github_runner_quota_cpu_millicores` | N x 2000 + 200 + 300 | 8500 |
| `github_runner_quota_memory_mib` | N x 2048 + 256 + 256 | 8704 |
| `github_runner_quota_pods` | N + 2 | 6 |
| `github_runner_quota_ephemeral_storage_requests_mib` | N x 2048 + 64 + 16 | 8272 |
| `github_runner_quota_ephemeral_storage_limits_mib` | N x 25600 + 128 + 64 | 102592 |

- 記憶體：系統與 k3s 約 1536 MiB，加上預設值下觀測元件的 2432 MiB、listener 與對帳的 512 MiB、N x 2048 MiB，總和要放得進主機的記憶體，還要留一些餘裕。`server` 合計約 12672 MiB，主機有 16384。
- `perRepoMax`（預設 3）不能大於 N。N 比較小時，把 `group_vars/all/github_runner.yml` 的整個 `github_runner_listener_settings` 複製到 `group_vars/<環境>.yml`，在那裡調低 `perRepoMax`（Ansible 不會合併 dict；`inventories/local/group_vars/local.yml` 就是這樣做）。
- arm64 主機要設 `host_arch: arm64`；預設是 amd64。
- 檔案開頭說明機器大小的註解，也改成這台機器的數字。

`validate.yml` 在動任何東西之前會用同樣的公式檢查，放不下時停在 `Stop when the pool does not fit in the quota`、`Stop when the pool exceeds the Pod count of the quota` 或 `Check the per-repo slot caps`。

### Step 4 — 存 PAT

```bash
make ci-pat-store FOR=both ENV="$NEW_ENV"
```

它會不回顯地問每把 PAT 與 vault 密碼，寫進 `inventories/<環境>/ci-runner.vault`。這個檔案不進版控，要另外備份。每把 PAT 要的權限見[兩把 PAT 的權限](runner-pool.zh-TW.md#兩把-pat-的權限)。

### Step 5 — 先 dry run，再部署

```bash
make deploy-site-check ENV="$NEW_ENV"
make deploy-site ENV="$NEW_ENV"
```

兩個都以 `failed=0` 結尾。preflight 停在環境的檢查時，訊息最後是 `Valid environments here:` 加上它找到的環境，修法見 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#preflight)。接著照[確認已生效](#確認已生效)檢查。

### Step 6 — 決定要不要 commit

`hosts.yml`、`host_vars/<主機>.yml` 與 `ci-runner.vault` 一律不 commit。`group_vars/<環境>.yml` 與範例檔要不要 commit 由你決定。`make check` 裡跟環境有關的測試只看進版控的環境，所以沒進版控的環境不會被拿來檢查尺寸，也不會跟 `EXPECTED_ENVIRONMENTS` 比對。不過 `make check` 仍會解析 `inventories/` 底下每個 YAML 檔，`ansible-check` 也會對找得到的每個 `hosts.example.yml` 跑，所以沒進版控的環境裡有壞掉的檔案時，`make check` 還是會失敗。要 commit 的話，也要在 `tests/test_inventories.py` 的 `EXPECTED_ENVIRONMENTS` 加上名稱、在 `MACHINES` 加上機器規格；之後測試會檢查它的 quota 加總、Pod 數、`perRepoMax`、記憶體與磁碟，兩者沒加齊之前測試會失敗。

## 指令速查

細節在上面各節。全部在 Mac 上 repo 的根目錄跑，除非註明「主機」。

```bash
setopt interactive_comments 2>/dev/null || true
# 打包（合併後重新部署）
make deploy-bundle
# dry-run
make deploy-site-check ENV=local
# 部署，加密檔存在時會問 vault 密碼
make deploy-site ENV=local
# 只重跑其中一段
make deploy-k3s ENV=local
make deploy-observability ENV=local
make deploy-runner ENV=local
# 進主機
ssh gh-self-runner-arm64@orb
# 主機：看所有 Pod（確認已生效）
sudo k3s kubectl get pods -A
# 主機：Grafana 的 port-forward，Mac 另開一個終端機接 ssh -N -L 3000:127.0.0.1:3000 gh-self-runner-arm64@orb
sudo k3s kubectl -n monitoring port-forward svc/grafana 3000:80
# 移除共用池（移除）
make remove-runner ENV=local
# 整台拿掉 local（移除）
orb delete gh-self-runner-arm64
```
