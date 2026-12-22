[English](./k3s-host.md) | **繁體中文**

# 主機與 k3s

這份文件負責主機這一層：部署的順序與每支 playbook 動手前的檢查、inventory 的必填值、在 Mac 上打包（bundle）與 airgap 匯入映像、k3s 本身的安裝與設定、kubelet 的 Memory QoS、套用 manifest 的方式，以及這個 repo 建的每個物件都帶的 label。

Loki、Grafana、Alloy 見 [`observability.zh-TW.md`](observability.zh-TW.md)；叢集裡的共用池（namespace `ci-runners`）見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)。操作步驟見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md) 與 [`../operations/troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md)，決策理由見 [`../adr/`](../adr/README.zh-TW.md)。

## 概觀

部署機（管理者的 Mac）先把主機需要的東西打包好：k3s、helm、觀測元件的 chart 與所有容器映像。接著 Ansible 經 SSH 把這份 bundle 複製到一台 Linux 主機，裝好單節點的 k3s，再把映像匯入 containerd。主機不從任何 registry 拉東西：所有 chart 與 manifest 都用 `imagePullPolicy: Never`。k3s 裝好之後，`deploy_observability.yml` 裝觀測元件，`deploy_runner.yml` 裝共用池。

## 名詞

其他文件也用到的詞，以及每個詞的英文名稱，見 [`../concepts/glossary.zh-TW.md`](../concepts/glossary.zh-TW.md)。

| 名詞 | 意思 |
|---|---|
| 主機（host） | 一台由 Ansible 管理的 Linux 機器，在 `inventories/<環境>/hosts.yml` 有一筆。`inventories/` 底下符合[合法條件](#怎樣算合法的環境)的目錄都是環境。repo 內建 `local`（Mac 上 OrbStack 的 arm64 機器，唯一部署過的環境）與範例環境 `server`。正式主機還沒有。 |
| 部署機（deploy machine） | 跑 `bundle.yml`、`deploy_*.yml` 與 `site.yml` 的那台，一律是管理者的 Mac。Ansible 從 Mac 經 SSH 連主機，不會把 repo 複製到主機上跑。 |
| 叢集（cluster） | 主機上的單節點 k3s，跑觀測元件與共用池。 |
| 打包（bundle） | `bundle.yml` 在 Mac 上下載或建好的東西：k3s、helm、chart 與映像，放在 repo 根目錄的 `bundle/`（不進版控）。`deploy_*.yml` 只從 `bundle/` 複製到主機。 |
| 映像清單（image list） | `group_vars/all/images.yml` 的 `lgtm_images`：Loki、Grafana、Alloy、Alloy chart 的 config reloader 與 Grafana chart 的 k8s-sidecar，共 5 個。每筆是 `ref`（含 tag）加 `digest`。共用池的 runner 映像與工具映像由這個 repo 自己建，不在清單裡，見[打包](#打包)。 |
| 部署目錄（`infra_deploy_dir`） | `/var/lib/gh-self-runner`，root 擁有、0700。放 `k3s-install.sh`、`manifests/`、`airgap/`、`charts/`、`bin/helm` 與設定檔的備份。`deploy_runner.yml` 會自己建立它需要的子目錄（`manifests/`、`airgap/`、`airgap/images/`），所以沒跑過 `deploy_k3s.yml` 的主機也能用。 |
| 這個 repo 的 helm（`infra_helm_path`） | `/var/lib/gh-self-runner/bin/helm`，裝 Loki、Grafana、Alloy 用。不在 PATH 上。 |
| 叢集讀得到（`kube_cluster_reachable`） | 一次執行只算一次的 fact。正式跑一律是 true；`--check` 時是探測 `k3s kubectl get --raw /readyz` 的結果，失敗就是 false。 |
| dry-run | `make deploy-*-check` 跑的 `ansible-playbook --check --diff`。 |
| 主機架構（`host_arch`） | 主機的 CPU 架構，決定裝哪一份 k3s、k3s 的 airgap 映像與 helm。預設 `amd64`（`group_vars/all/versions.yml`），`local` 在 `inventories/local/group_vars/local.yml` 覆寫成 `arm64`。 |
| 映像架構（`image_arch`） | runner 與工具映像建哪個平台，也是 `images.yml` 第三方映像 digest 釘的平台。所有環境都是 `amd64`：arm64 的主機靠 Rosetta 執行 amd64 映像。 |

## 運作方式

### 部署的順序

`site.yml` 依序跑四段，順序就是安裝順序，沒有 claim、沒有主機鎖。入口是在 Mac 上跑 `make deploy-site ENV=<環境>`：

| 順序 | 內容 | 動主機嗎 |
|---|---|---|
| 1 | preflight：`roles/preflight` 檢查 inventory（見[preflight 的檢查](#preflight-的檢查)），再以 root 跑 `observability_fs` 的 `disk.yml`，量資料磁碟的剩餘空間（見 [`observability.zh-TW.md`](observability.zh-TW.md#安裝前的磁碟檢查)） | 不動；量磁碟那一步要 root |
| 2 | `deploy_k3s.yml`：建 `infra_deploy_dir` 與子目錄，接著裝 k3s 與 helm | 動 |
| 3 | `deploy_observability.yml`：匯入 `lgtm_images`，裝 Loki、Grafana（帶 dashboard 與告警的 sidecar）、Alloy | 動 |
| 4 | `deploy_runner.yml`：共用池與 CI 的 dashboard、告警規則（ConfigMap），見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#部署與註冊) | 動 |

**preflight 會擋下錯的環境：inventory 不是[合法的環境](#怎樣算合法的環境)時，`site.yml` 在裝 k3s 之前就停下。** `deploy_runner.yml` 自己也會擋，但單獨跑 `deploy_k3s.yml` 或 `deploy_observability.yml` 時沒有這道檢查。

每支 `deploy_*.yml` 也能單獨跑（`make deploy-k3s`、`make deploy-observability`、`make deploy-runner`）。它在動手之前會先唯讀確認前一支跑過了，順序錯了就停下，不會裝到一半才失敗：

| playbook | 動手前確認 | 不齊時 |
|---|---|---|
| `deploy_observability.yml`（pre_tasks） | k3s 的 node Ready、`infra_helm_path` 是檔案、`infra_deploy_dir/manifests` 與 `charts` 是目錄 | 停，提示先跑 `deploy_k3s.yml`；`--check` 時只警告 |
| `deploy_runner.yml` | pre_tasks：inventory 是[合法的環境](#怎樣算合法的環境)，主機也在它的 group 裡。role 裡、第一個變更之前：Grafana 的 Deployment 有兩個 sidecar（見 [`observability.zh-TW.md`](observability.zh-TW.md#ci-內容的部署與移除)），`bundle/ci-runner-image` 與 `bundle/ci-tools-image` 的格式對 | inventory 不對：停。沒有 sidecar：停，提示先跑 `make deploy-observability`（`--check` 時只警告）。紀錄檔格式不對：停，提示重跑 `make deploy-bundle`。紀錄檔不存在時是 Ansible 的 lookup 錯誤，不是整理過的訊息。不另外確認 node Ready |

**同一支 playbook 跑第二次，除了共用池兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外，不應該有任何 changed。** 每個寫入的 task 都先比對現況（manifest 用 `kubectl diff`，helm release 比 chart 版本與 values，映像先列 containerd），有差異才動。

PAT 加密檔存在時，`make deploy-site` 會加 `--ask-vault-pass`，vault 密碼在 playbook 一開始就問，不會等 k3s 與觀測元件裝完才問。`make deploy-site-check` 不讀加密檔，也不問密碼。PAT 怎麼讀見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#pat-從哪裡來)。

### 打包

`make deploy-bundle` 在 Mac 本機（localhost）跑 `bundle.yml`，不需要 root，也不需要 `ENV`。產出放在 `bundle_dir`（repo 根目錄的 `bundle/`）。不能用 `--check` 跑：`--check` 會跳過所有 command，等於什麼都沒打包。依序：

1. 確認 skopeo、`docker buildx`、helm 都裝了。
2. 對 `bundle_host_archs` 的每個架構（`amd64`、`arm64`），下載 k3s 的 binary 與 airgap 映像到 `bundle/k3s/<架構>/`（對官方的 `sha256sum-<架構>.txt` 驗），把 helm 解到 `bundle/helm/<版本>/linux-<架構>/`（對官方的 `.sha256sum` 驗）。接著下載同一個 tag 的 `install.sh`（跟架構無關，對 `k3s_install_script_sha256` 驗）。`bundle.yml` 不讀 inventory，不知道目標主機是哪個架構，所以兩種都打包，放在不同路徑、不互相覆蓋，`deploy_k3s.yml` 再依 `host_arch` 取用。
3. 用 `helm pull` 下載 Loki、Grafana、Alloy 三個 chart，對 `lgtm_charts.*.sha256` 驗。
4. 用 `skopeo copy --preserve-digests` 把 `lgtm_images` 照 digest 存成 OCI archive。每個檔先寫成暫存檔，成功才改名，中途失敗不會留下看起來完整的檔案。
5. 用 `docker buildx build --platform linux/<image_arch>` 建 runner 映像與工具映像，存成 tarball，再把名稱與 tag 寫進紀錄檔。
6. 拿掉每個檔案的 group 與 other 權限，再在 umask 077 下寫 `SHA256SUMS`。內容沒變時不換檔，也不回報 changed。

共用池的兩個映像：

| 映像 | Dockerfile | tag | 紀錄檔 |
|---|---|---|---|
| runner 映像 `gh-self-runner-runner` | `images/ci-runner/`。官方的底層映像以 linux/amd64 manifest 的 digest 釘住（這是它唯一的外部錨） | runner 版本，加上 Dockerfile 與進入點腳本內容的 sha256 前 12 碼 | `bundle/ci-runner-image` |
| 工具映像 `gh-self-runner-tools`（listener 與對帳） | `images/ci-tools/`，build context 是 `ci-scheduler/`。golang 與 distroless 底層映像以 digest 釘住 | Dockerfile 加上 `ci-scheduler/` 所有檔案（不含 `*_test.go`）內容的 sha256 前 12 碼。映像裡的 binary 是 `/listener` 與 `/reconcile`。 | `bundle/ci-tools-image` |

已經下載過的檔案不重抓。版本全部釘在 `group_vars/all/versions.yml`：

| 元件 | 版本 |
|---|---|
| k3s | `v1.37.3+k3s1` |
| helm | `v4.3.2` |
| `host_arch`（預設） | `amd64`；`local` 是 `arm64` |
| `image_arch` | `amd64` |

`--preserve-digests` 不能拿掉。registry 上很多映像是 Docker v2 manifest，skopeo 寫 OCI archive 時預設會轉成 OCI manifest，digest 跟著變，匯入後的 digest 檢查就會失敗。

**`images.yml` 的 digest 必須（MUST）是 `linux/amd64` 的單一平台 manifest，不能是多平台 index：skopeo 不帶 `--all` 時，對 index 只存目前平台那一份，存出來的 digest 是平台 manifest 的、跟 index 對不上，匯入後的檢查會把映像刪掉並停下。**

主機架構與映像架構是兩個變數。`local` 的 OrbStack 機器是 arm64：k3s 與 helm 用 arm64，映像維持 amd64，在 arm64 節點上靠 Rosetta 執行。`ctr images import` 預設只匯入主機架構的映像，所以匯入時一律帶 `--platform linux/<image_arch>`。不帶的話，buildx 以 `type=docker` 存的單一平台 tarball（runner 與工具映像）會整份被濾掉，ctr 只回一句 `image might be filtered out`。runner 與工具映像的 tag 不含架構：**改了 `image_arch` 卻沒刪掉 `bundle/images/` 裡的舊 tarball，打包會一直沿用舊的那份。**

### 打包的信任邊界

`SHA256SUMS` 是同一份 bundle 自己產生的，只防複製途中損壞，不防有人改過 bundle。所以：

- 匯入映像前，`bundle/` 或 `SHA256SUMS` 只要 group 或 other 可寫，`airgap_images` 就停下。打包的最後一步已經拿掉這些權限，所以 Mac 的 umask 是 002 也沒關係。
- 第三方映像另外以 `images.yml` 的 digest 為錨，chart 以 `versions.yml` 的 sha256 為錨，複製到主機之後都再驗一次。
- runner 映像與工具映像只以 Dockerfile 釘住的底層映像 digest 為錨。Dockerfile 用 apt 裝的套件沒有釘版本，每次打包可能拿到不同的修補版。

### airgap 匯入映像

呼叫的 playbook 把 `airgap_images_list`（第三方映像）傳給 `roles/airgap_images`，沒給就停。共用池另外傳 `airgap_images_built_records`，也就是 `bundle/` 裡這個 repo 自己建的映像的紀錄檔。

1. 列出 containerd（namespace `k8s.io`）已經有的映像，清單上已經在的不重複匯入。
2. 缺的映像：把 tarball 複製到 `infra_deploy_dir/airgap/images/`，用 `SHA256SUMS` 裡它那一行跑 `sha256sum --check`，跑 `k3s ctr images import`，再刪掉 tarball。
3. 每次都核對 containerd 裡每個第三方映像的 digest，不論這次有沒有匯入。不符時先 `ctr images rm` 再停下，下一輪才會重新匯入。
4. digest 對了，而且 containerd 裡沒有 `<repository>@<digest>` 這個名稱時，用 `ctr images tag` 補上。

第 4 步不能少：`ctr images import` 只建 `name:tag`，Pod 寫的是 `name:tag@sha256:…`。CRI 要靠 `name@sha256` 這個名稱才找得到映像，少了它 Pod 就停在 `ErrImageNeverPull`。

所有 chart 與 manifest 都用 `imagePullPolicy: Never`，主機不從任何 registry 拉映像。映像沒匯入時 Pod 停在 `ErrImageNeverPull`，不會悄悄連外。

### k3s 的安裝與設定

`roles/k3s` 在 `deploy_k3s.yml` 裡無條件跑：

1. 讀 `/usr/local/bin/k3s --version`。已裝的版本比 `k3s_version` 新就停（不降版）；檔案在、卻讀不到版本也停。這一步在 `--check` 時照樣真的讀。
2. 複製 binary、k3s 的 airgap 映像與 `install.sh`（放到 `infra_deploy_dir/k3s-install.sh`）。
3. 要改寫 `/etc/rancher/k3s/config.yaml`、Traefik 的設定檔或 kubelet 的 Memory QoS drop-in 時，先把原檔備份成 `.bak-<時間>`，並印出差異；提到 token、secret、password、psk、key 的那幾行，值會被遮蔽。
4. 用 `INSTALL_K3S_SKIP_DOWNLOAD=true` 跑 `install.sh`（`/etc/systemd/system/k3s.service` 已經存在就跳過）。
5. 啟動 k3s、設成開機啟動，等 node Ready（最多 300 秒）。
   時間到還沒 Ready，就印出 kubectl wait 最後一次的訊息、k3s 服務的狀態（`ActiveState`、`SubState`、`NRestarts`），以及 `journalctl -u k3s` 最後 200 行裡帶 `level=fatal`、`level=error` 或 klog `E` 開頭的最後 20 行，名稱提到 token、secret、password、psk、key 的 `key=value` 或 `key: value` 整段換成 `<masked>`，然後停下。`--check` 時不等，所以這些都不會跑。

k3s 的設定：

| 設定 | 值 | 效果 |
|---|---|---|
| `write-kubeconfig-mode` | `0600` | `/etc/rancher/k3s/k3s.yaml` 只有 root 讀得到 |
| `cluster-cidr` | `10.42.0.0/16` | Pod 的位址。共用池的 egress 規則要它落在被擋的 `10.0.0.0/8` 裡 |
| `service-cidr` | `10.43.0.0/16` | 同上 |
| `secrets-encryption` | `true` | Secret 在 k3s 的資料庫裡加密。金鑰在同一顆磁碟上，擋不住拿走整顆磁碟的人 |

k3s 內建的 Traefik、ServiceLB、local-path-provisioner 都留著。共用池沒有對外的 HTTP 服務，所以只透過 `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` 的 HelmChartConfig 收緊 Traefik：80 不對外、access log 不記 URL 路徑與任何 header、關掉版本檢查與匿名使用統計。

ServiceLB 用 hostPort 把 Traefik 的 443 開在主機上。**主機上原本就有別的服務聽 443（連 127.0.0.1 也算）時，部署之後連到主機 443 的連線都會進 Traefik，那個服務不會報錯，只是再也收不到 443 的連線。**

### 資源保護

觀測元件與共用池在同一台主機上。主機資源吃緊時，先被拖慢、先被殺的要是 CI。

**觀測元件是 Guaranteed QoS**：每個 container（含 Alloy chart 注入的 config reloader）的 cpu 與 memory 都是 request 等於 limit，數值在 `group_vars/all/lgtm.yml` 的 `lgtm_resources`。共用池的 runner、listener、對帳刻意是 Burstable，用 PriorityClass `ci-runner-low`（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#資源上限)）。`tests/test_guaranteed_qos.py` render chart 實際產生的 Pod 逐一檢查，例外清單是空的。在主機上驗證時看 Pod 的 `.status.qosClass` 與 cgroup，不看設定檔。

**Memory QoS**：k3s 的 kubelet 設了 `memoryThrottlingFactor` 與 `memoryReservationPolicy`，Burstable Pod 的 cgroup 才會有 `memory.high`。`roles/k3s` 把這兩個設定寫成 kubelet 的 drop-in `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`，k3s 以 `--config-dir` 載入，依檔名排在它自己的 `00-`、`10-` 之後。寫之前先檢查 factor 在 0 與 1 之間、policy 是 `None` 或 `TieredReservation`；改寫時先備份、印出差異。值在 `group_vars/all/k3s.yml`：`k3s_memory_qos_enabled: true`、`k3s_memory_throttling_factor: 0.9`、`k3s_memory_reservation_policy: "None"`。`k3s_memory_qos_enabled` 改成 false 時，先備份再刪掉 drop-in。

- 1.37 的 feature gate 預設已開，但不設這兩個欄位就不會寫 `memory.high`。
- 前提是 cgroup v2。
- 效果是 CI 的記憶體逼近上限時先被拖慢。**超過 `memory.max` 一樣會被 OOM kill；把 Memory QoS 當成「CI 不會被 OOM kill」的保證，會在 CI 記憶體暴增時誤以為其他服務很安全。**
- 這個設定作用於整台主機：每個 Burstable 的 Pod 都會被設 `memory.high = request + factor x (limit - request)`，Guaranteed 的 Pod 不受影響。重啟之前就在跑的容器不會被設。
- kubelet 起不來時，照 runbook 回退設定、等節點恢復，不要部署其他東西。

**逐出與 OOM 的順序**：

- kubelet 因記憶體不足逐出 Pod 時，先逐出 CI 的 Pod（Burstable、PriorityClass `ci-runner-low`）。
- PriorityClass 只影響 kubelet 逐出的順序，不決定 kernel 的 OOM killer 殺誰。kernel 看的是 QoS 決定的 OOM 分數，所以觀測元件必須是 Guaranteed。

**磁碟**：runner Pod 有 `ephemeral-storage` 的 requests 與 limits（2Gi、25Gi），`ci-runners` 的 ResourceQuota 也限制總額（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#資源上限)）。超過的 Pod 會被逐出，不會讓節點進入 DiskPressure。emptyDir 的 `sizeLimit` 管不到容器的可寫層與 stdout log，所以兩者都要。這組值是暫定。

### 套用 manifest

所有 manifest 都經 `roles/kube/tasks/apply.yml` 套用：

1. 把 render 好的內容寫到 `infra_deploy_dir/manifests/<名稱>.yaml`（0600）。
2. 用 `k3s kubectl diff --server-side --force-conflicts --field-manager=gh-self-runner --filename -` 從 stdin 比對這次的內容。結束碼 0 是沒差異、1 是有差異，大於 1 才算失敗。
3. 結束碼是 0 時，用 `k3s kubectl get --filename - --ignore-not-found --output jsonpath=...`（一樣走 stdin，唯讀）讀叢集上的物件，收集它們的 `kubectl.kubernetes.io/last-applied-configuration` annotation。jsonpath 同時涵蓋 List（多份文件）與單一物件。
4. 結束碼是 1，或第 3 步發現還有 annotation 時，跑帶同樣三個旗標的 `kubectl apply`，並回報 changed。

changed 看 diff 與 annotation 的讀取結果判斷，不看 apply 的輸出。

- **Server-side apply。** 由 server 依它記錄的欄位擁有者比對，server 補的預設值（ValidatingAdmissionPolicy、PV 的 `claimRef`）不會被當成差異。
- **固定一個 field manager**：`roles/kube/defaults/main.yml` 的 `kube_field_manager: gh-self-runner`，diff 與 apply 共用。不能用預設的 `kubectl`：用那個 manager 時，只要物件還帶著 client-side 的 `last-applied-configuration` annotation，`diff --server-side` 每次都回報有差異，因為 API server 會持續同步那個 annotation。
- **`--force-conflicts`。** 最初由 `kubectl-client-side-apply` 寫入的欄位（例如 `ci-runner-admission` 政策的 `.spec.matchConstraints`）沒有它，diff 會因為衝突而失敗。這些物件只由這個 role 管，接手欄位是預期行為。
- **大小。** Server-side apply 會把 `managedFields` 存在物件旁邊。`tests/test_kube_apply.py` 檢查每個 render 出來的物件（dashboard、告警、admission 與其他）的 JSON 都小於 200,000 bytes。
- **遷移。** 只靠 diff 遷移不了：內容沒變的物件，即使還歸 `kubectl-client-side-apply` 管，`kubectl diff --server-side` 也回 0。所以第 3 步讀到的 annotation 就是舊狀態的記號。這次改動之後的第一次部署，會對每個還帶 annotation 的物件套用一次：擁有者換成 `gh-self-runner`（`managedFields` 只剩 `gh-self-runner/Apply`），last-applied annotation 被移除。下一次 run 讀不到 annotation，回報無變更。`--check` 時 apply 照常被跳過，並用警告指出正式跑會遷移哪份 manifest。2026-12-19 在 `local` 手動驗證過：對每個物件跑一次 `kubectl apply --server-side --force-conflicts --field-manager=gh-self-runner` 就完整遷移。
- **不要對整個 `/var/lib/gh-self-runner/manifests` 目錄跑 `kubectl apply -f`。** 目錄裡還留著先前 run 的過期檔案（例如只有 `deleteRules` 的告警 manifest、舊的 dashboard 檔），會蓋掉叢集上的現行物件。一次套用一個現行的檔案，並帶同樣三個旗標。
- 兩個 PAT Secret 不經 kube 套用；它們已經用預設 manager 做 server-side apply，且一律回報 changed。

- **Secret 一律不經 kube 套用**，因為 manifest 會寫成主機上的檔案。Secret 都另外經 stdin 交給 `kubectl`。
- 呼叫端必須（MUST）先用 `set_fact` 把模板 render 成字串再傳進來。在 `include_role` 的 vars 裡寫 `lookup('template')` 會延遲求值，跑到 `kube` 這個 role 找模板，遇到同名模板就套錯（`tests/test_include_role.py` 用真的 ansible-core 鎖住）。

## 設定

主機、k3s 與版本的變數和預設值列在 [`../configuration/inventory.zh-TW.md`](../configuration/inventory.zh-TW.md)。

### preflight 的檢查

preflight（`roles/preflight`）只有 assert，加上一個在控制端執行的唯讀 `find`（見[怎樣算合法的環境](#怎樣算合法的環境)），不改主機、不需要 root。它的 play 只收集最基本的 facts（`gather_subset: ["!all"]`），用來核對主機的架構：

| 檢查 | 規則 | 違反時 |
|---|---|---|
| 環境 | inventory 是[合法的環境](#怎樣算合法的環境)：在這個 repo 的 `inventories/<環境>/` 底下、名稱合法、`group_vars/<環境>.yml` 存在 | 停，寫出沒通過哪一條，並列出找到的合法環境 |
| 主機在環境的 group 裡 | 主機在 `<環境>` 這個 group 裡（`group_names` 含 inventory 的目錄名稱）。不在的話，`group_vars/<環境>.yml` 不會載入 | 停，提示照 `hosts.example.yml` 放 |
| `host_arch` | 在 `bundle_host_archs`（`amd64`、`arm64`）裡 | 停 |
| `image_arch` | `amd64` 或 `arm64` | 停 |
| 主機實際的架構 | facts 的 `architecture`（`x86_64` 換成 `amd64`、`aarch64` 換成 `arm64`）等於 `host_arch` | 停，印出兩邊的值 |
| `lgtm_min_free_gb` | 不小於 0 的數字（用 `-e` 傳進來的字串也接受） | 停 |

preflight 只在 `site.yml` 跑。單獨跑 `deploy_k3s.yml` 時不核對架構，主機不在環境的 group 裡時，會照預設的 `amd64` 裝 k3s。環境的檢查（包含 group 的檢查）也會在 `deploy_runner.yml` 的 pre_tasks 跑（[怎樣算合法的環境](#怎樣算合法的環境)）。

### 怎樣算合法的環境

環境就是放 inventory 檔的那個目錄。`site.yml`（在 preflight）與 `deploy_runner.yml`（在 pre_tasks）在任何 task 改動主機之前，用 `roles/preflight` 裡同一個 task 檔做同一組檢查：下面三個條件，加上主機是否在 `<環境>` 這個 group 裡。這些檢查之前會先收集 facts，所以 Ansible 還是會先連上主機。assert 之前，會先在控制端用唯讀的 `find` 列出 `inventories/` 底下的目錄，失敗訊息才能列出合法的環境。環境 `<環境>` 要同時符合三個條件才合法：

1. inventory 檔直接放在這個 repo 的 `inventories/<環境>/`：解析後的 `inventory_dir` 等於解析後的 `playbook_dir` 加上 `/inventories/<環境>`。
2. `<環境>` 符合 `^[a-z][a-z0-9_]*$`，所以也是合法的 Ansible group 名稱。
3. `inventories/<環境>/group_vars/<環境>.yml` 存在。

主機也必須在 `<環境>` 這個 group 裡（見 [preflight 的檢查](#preflight-的檢查)），單獨跑 `deploy_runner.yml` 時也會檢查。沒有允許環境的清單：加一個環境只要在 `inventories/<環境>/` 底下建檔案，不用改那個目錄以外任何進版控的檔案。

| 前提 | 動作 | 結果 |
|---|---|---|
| 有 `inventories/<環境>/hosts.yml`、`group_vars/<環境>.yml`，主機放在 `all.children.<環境>.hosts` | 用 `ENV=<環境>` 跑 `make deploy-site` 或 `make deploy-runner` | 環境的檢查通過 |
| 缺 `group_vars/<環境>.yml` | `site.yml` 或 `deploy_runner.yml` | 停；訊息寫出缺的檔案，並列出在 `inventories/` 底下找到的合法環境 |
| inventory 檔不在這個 repo 的 `inventories/` 底下（例如 `ansible-playbook -i /tmp/x/hosts.yml`） | `site.yml` 或 `deploy_runner.yml` | 停；訊息說 inventory 必須是這個 repo 的 `inventories/<環境>/hosts.yml` |
| 目錄名稱不符合規則（例如 `Prod-1`） | `site.yml` 或 `deploy_runner.yml` | 停；訊息寫出規則 |

單獨跑 `deploy_k3s.yml` 與 `deploy_observability.yml`（`make deploy-k3s`、`make deploy-observability`）時不做這些檢查，跟 preflight 其他檢查一樣：不合法的環境還是可能透過它們改動主機。只有 `make deploy-site` 與 `make deploy-runner` 有這道檢查。

repo 內建兩個進版控的環境：

| 環境 | 依哪台機器估算 | 硬上限 | quota（CPU limits、記憶體 limits、Pod 數、ephemeral-storage requests、ephemeral-storage limits） |
|---|---|---|---|
| `local` | Mac 上 OrbStack 的 arm64 機器：8 核、約 8 GiB、約 17 GiB 可用磁碟；amd64 映像透過 Rosetta 執行 | 2 | 4500m、4608Mi、4、4176Mi、51392Mi |
| `server` | 原生 amd64 的 Linux 主機：8 vCPU、16 GiB、100 GB 磁碟 | 4 | 8500m、8704Mi、6、8272Mi、102592Mi |
| `ci` | public repo 的 GitHub-hosted `ubuntu-24.04` runner：4 vCPU、16 GiB；runner 同時是控制機與主機（`ansible_connection: local`） | 2 | 4500m、4608Mi、4、4176Mi、51392Mi |

`server` 其他設定都用預設值：`host_arch` 是 `amd64`，`github_runner_listener_settings`（`perRepoMax` 3、`capacityMin` 2）、`lgtm_resources`、`lgtm_disk`（PVC 合計 12 GiB）與 `lgtm_min_free_gb`（25）都不覆寫。它的記憶體分配寫在 `inventories/server/group_vars/server.yml` 的註解：系統與 k3s 約 1536 MiB、觀測元件 2432 MiB、listener 與對帳 512 MiB、4 個 runner 各 2048 MiB，剩約 3712 MiB。範例檔是 `inventories/server/hosts.example.yml`（一台主機 `gh-self-runner-server`，位址在 `192.0.2.0/24`，`ansible_user` 是佔位值）與 `inventories/server/host_vars/gh-self-runner-server.example.yml`。`server` 還沒有部署到任何主機。

環境相關的測試只把有 git 追蹤檔案的目錄當成環境（`git ls-files inventories/`），所以管理者自己不進版控的 `inventories/<環境>/` 不會被拿來檢查尺寸，也不會跟預期的清單比對。但 `make check` 不是完全看不到它：YAML 解析測試與 `ansible-check` 仍會讀 `inventories/` 底下找得到的每個檔案。進版控卻缺 `group_vars/<環境>.yml` 的目錄會讓測試失敗。每個進版控的環境都會檢查 `validate.yml` 的 quota 加總、`github_runner_max_runners + 2` 放得進 `github_runner_quota_pods`，以及 `perRepoMax` 不超過 `github_runner_max_runners`。失敗時會寫出是哪個環境、哪個值放不下。

### inventory 的值放哪裡

覆寫 `group_vars/all/` 的預設值，放在這兩個地方之一：

| 放哪 | 進版控 | 放什麼 |
|---|---|---|
| `inventories/<環境>/group_vars/<環境>.yml` | 會 | 環境共用的設定（主機架構、資源），不放主機位址與使用者名稱 |
| `inventories/<環境>/host_vars/<主機>.yml` | 不會 | 只屬於那台主機、不想公開的值 |

**inventory 的值必須（MUST）寫在這兩個地方，不能寫在 `hosts.yml` 的 `all.vars` 或 `inventories/<環境>/group_vars/all.yml`：這兩者的優先序都比 playbook 旁的 `group_vars/all/` 低，寫在那裡的值會被預設值蓋掉，而且不會有任何警告。** `inventories/<環境>/group_vars/<環境>.yml` 是指定 group（不是 all）的 inventory group_vars，優先序比 playbook 的 `group_vars/all/` 高。`tests/test_inventories.py` 用真的 ansible-core 確認 `local` 的值會蓋過預設值。

實際的 `hosts.yml` 與 `host_vars/<主機>.yml` 不進版控（由 `.gitignore` 擋掉），repo 裡只有 `*.example.yml` 與 `group_vars/<環境>.yml`。範例的檔名刻意跟主機名稱不同，Ansible 不會把它當成真的 host_vars 載入。`make deploy-*` 一律要 `ENV=<環境>`；沒給、環境不存在、缺 `hosts.yml` 或填好的 host_vars 時，`deploy-inventory` 在呼叫 Ansible 之前就停下，並說明缺什麼。

## 合約

### 主機要先有的東西

| 項目 | 誰需要 | 沒有時 |
|---|---|---|
| Mac 能經 SSH 登入的帳號 | 每支 `deploy_*.yml` 與 `site.yml` | 連不上 |
| `python3` | Ansible 的模組、`observability_fs` 的磁碟檢查 | 停在第一個需要 Python 的 task |
| sudo（Ansible 的 `become`） | 每支 `deploy_*.yml` | 要密碼時加 `ANSIBLE_ARGS=-K` |
| cgroup v2 | Memory QoS | 不會寫 `memory.high` |
| 能連外到 `api.github.com` | `deploy_runner.yml` 的 private repo 檢查，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#部署與註冊) | 停在那一步檢查 |
| 固定的 IPv4 位址，或位址換了之後重跑 `make deploy-runner` | `deploy_runner.yml` 只讀一次節點的 IPv4 InternalIP，寫進 NetworkPolicy `ci-listener-egress`（`<節點 IP>/32`，port 6443 與 10250）與 listener 的 `kubeletUrl`，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#runner-pod-的網路) | **換了位址不會有任何地方報錯：listener 照舊用舊位址跑，讀不到節點使用率，只開 `capacityMin` 個 runner（`usage_ok: false`）。** 它呼叫 kube API 大概也會被擋，可能完全建不出 runner Pod（未實測；怎麼確認見 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#ci-排隊或並行數不對)） |

Mac 這一側：skopeo、docker 加 buildx、helm（打包用），以及 uv（`make deploy-*` 用 `uvx` 跑釘住的 ansible-core 2.22.1）。`make doctor` 會列出缺什麼。

### 主機上的路徑

| 路徑 | 擁有者與權限 | 內容 |
|---|---|---|
| `/var/lib/gh-self-runner` 與子目錄 | root，0700 | `k3s-install.sh`、`manifests/`、`airgap/`、`charts/`、`bin/helm` |
| `/etc/rancher/k3s/config.yaml` | root，0600 | k3s 設定 |
| `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` | root，0600 | Traefik 的 HelmChartConfig |
| `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf` | root，0600 | kubelet 的 Memory QoS drop-in |
| `/etc/rancher/k3s/k3s.yaml` | root，0600 | k3s 的管理者 kubeconfig，Ansible 與這個 repo 的 helm 用它 |

觀測元件在主機上的路徑見 [`observability.zh-TW.md`](observability.zh-TW.md)。共用池不在主機上放任何檔案，只有在有 AppArmor 的主機上會裝上 `/etc/apparmor.d/gh-self-runner-runner`（root、`0644`）並載入（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)）。移除共用池時卸載並刪掉這個檔案，舊版留下的 `/etc/apparmor.d/ci-runner` 也一起刪掉（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#移除共用池)）。

### label

這個 repo 建的每個物件都帶 `gh-self-runner/managed-by: gh-self-runner`（`infra_managed_by`）。這個值只記是誰裝的，不代表擁有權。帶這個 label 的有：`monitoring` 的 namespace、它的 NetworkPolicy 與 Grafana sidecar 的 Role、Grafana 的 admin Secret、CI 的 dashboard 與告警 ConfigMap（`github_runner` 建）、`ci-runners` 裡的所有物件，以及共用池的 cluster 層級物件。listener 建的 runner Pod 也帶同一個 label（值寫在 `ci-scheduler/internal/kube/pod.go`）。

**改 `infra_managed_by` 時，`pod.go` 的 `managedByValue` 要一起改：兩邊各有一份，不同步的話 runner Pod 的 label 會跟其他物件對不上，而且不會有任何錯誤。**

Grafana 的兩個 sidecar 收 ConfigMap 時看的是另外兩個 label：`gh-self-runner/grafana-dashboard: "true"` 與 `gh-self-runner/grafana-alert: "true"`，見 [`observability.zh-TW.md`](observability.zh-TW.md#grafana-的-dashboard-與告警-sidecar)。

## 限制

### dry-run 能驗到什麼

正式跑一律當成叢集在，讀不到就讓原本的 task 失敗。`--check` 時，凡是要讀叢集的步驟先看 `kube_cluster_reachable`：讀不到（k3s 沒裝，或裝了但 API 沒回應）就跳過，印一行 `[WARNING] --check: …`，讓 dry-run 跑完。跳過的項目：

| 元件 | 沒驗到的事 |
|---|---|
| k3s | 啟動 k3s、等 node Ready |
| kube | 每份 manifest 跟叢集的差異 |
| airgap_images | containerd 已經有哪些映像與 digest（清單上的映像都當成要匯入） |
| observability_fs | 見 [`observability.zh-TW.md`](observability.zh-TW.md#dry-run-能驗到什麼) |
| github_runner | Grafana 有沒有 sidecar、listener 現有的 PAT 雜湊、manifest 的差異 |

叢集讀得到時，這次 run 才會建的 namespace 或 CRD 所屬的 manifest，`kube` 一樣比對不了：`--check` 時只警告、繼續往下；正式跑會先建 namespace 再套用。

在還沒裝 k3s 的主機上，dry-run 仍然需要打包好的 `bundle/`。`tests/test_check_mode.py` 用真的 ansible-core 在沒有 k3s 的 localhost 跑 `--check`，確認觀測元件那一段跑得完，並印出跳過了什麼。

## 驗證到哪裡

- **測試鎖住的**：每次 `make check` 都跑 syntax-check、ansible-lint（production profile）與 pytest。pytest 用 jinja2 實際 render 模板、求值條件式，不連主機；`tests/test_check_mode.py` 在沒有叢集的情況下用真的 ansible-core 跑 `--check`。CI 跑同一套。
- **在 `local` 驗過的**（arm64 的 OrbStack 機器）：2026-12-18 `make deploy-site ENV=local` 從乾淨的機器跑到 `failed=0`，第二次只有兩個 PAT 的 Secret 是 changed（記錄在 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#驗證到哪裡)）。在那之前手動確認過：arm64 的 k3s v1.37.3+k3s1 的系統 Pod 起得來；arm64 節點能匯入並執行 amd64 映像（Rosetta）；kubelet 的 `/stats/summary` 有節點的記憶體與 CPU 用量；核心沒有 AppArmor 與 PSI，有 cgroup v2。
- **已在 `local` 經 Ansible 驗證（2026-12-19）**：把 `monitoring` 的三個物件改回 client-side 狀態（不帶 `--server-side` 的 `kubectl apply`）後，下一次 `make deploy-observability ENV=local` 完成遷移（`changed=3`，每份 manifest 一次；annotation 移除，managedFields 只剩 `gh-self-runner/Apply`），再下一次回報 `changed=0`。從模板拿掉一個 label 後，下一次 run 也從線上物件刪掉了它，遷移後沒有欄位被共同持有。
- **在 `local` 驗過的（2026-12-19）**：Memory QoS。主機上 kubelet 的 configz 是 `memoryThrottlingFactor: 0.9`，來自 `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`（cgroup v2，cgroup driver 是 systemd）。重啟後新建的 Burstable Pod（v0.3 的探測 Pod，requests 與 limits 跟現在的對帳 Pod 相同：requests 64Mi、limits 256Mi），容器的 `memory.high` 是 248299520 bytes（236.8Mi = 64 + 0.9 x (256 - 64)），`memory.max` 是 256Mi；Pod 那一層的 cgroup 仍是 `memory.high=max`。runner Pod 只活幾秒，沒抓到它本身，但套的是同一條公式（requests 1Gi、limits 2Gi 約 1.9Gi）。
- **相容性 workflow 在原生 amd64 主機上驗過（2026-12-20，[run](https://github.com/libterty/GH-Self-Runner/actions/runs/50621357231)）**：在 GitHub-hosted 的 `ubuntu-24.04` runner（核心 7.0.0-1020-azure、AppArmor 有開、cgroup v2、4 CPU、15983 MiB、刪掉預裝工具後可用 104 GB）上，從零跑 `make deploy-bundle`、`make deploy-k3s ENV=ci`、`make deploy-observability ENV=ci` 都是 `failed=0`，兩者第二次都是 `changed=0`，`monitoring` 的每個 Pod 都 `Ready`、`.status.qosClass` 是 `Guaranteed`，`make deploy-runner-check ENV=ci` 也是 `failed=0`。前幾次 run 抓到全新主機第二次部署 k3s 會回報 `changed=3`（比對設定用的暫存檔），已修正。
- **還沒驗的**：在 CI 以外的原生 amd64 主機上跑 `make deploy-k3s` 與 `make deploy-site`（#61）。共用池本身已經在一台有 AppArmor 的原生 amd64 Ubuntu 26.04 主機上，部署到不是這個 repo 裝的 k3s 叢集，記錄在 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#在原生-amd64-主機上驗證到的)。

### 相容性 workflow

`.github/workflows/compatibility.yml` 在相關檔案改動時，部署到一台全新的原生 amd64 主機。它在非草稿的 PR、push 到 `main` 與 `workflow_dispatch` 時跑，而且只有 `roles/`、`group_vars/`、`inventories/`、`images/`、`ci-scheduler/`、`scripts/` 底下的路徑、根目錄的 playbook、`Makefile`、`ansible.cfg` 或這個 workflow 本身有改才跑。同一個 ref 有新的 push 時，會取消舊的 run。它不用任何 secret，權限只有 `contents: read`。

| job | runner | 檢查什麼 |
|---|---|---|
| Linux | `ubuntu-24.04`，`timeout-minutes: 60` | 先刪掉預裝的工具騰出磁碟，把核心、AppArmor、cgroup 版本、CPU、記憶體與可用磁碟寫進 job 摘要，接著用 `ENV=ci`：`make deploy-bundle`、`make deploy-k3s`、`make deploy-observability`；兩個部署再跑一次要 `changed=0`；`monitoring` 的每個 Pod 都 `Ready`，`.status.qosClass` 是 `Guaranteed`；不給 PAT 跑 `make deploy-runner-check` |
| macOS | `macos-latest`，`timeout-minutes: 30` | 把 `CI` 清掉跑 `make test`（需要 docker 的測試會跳過並列出來，跟沒裝 docker 的 Mac 一樣），再跑 `make ansible-check` |

它不會真的部署共用池、不跑 `runner-selftest.yml`，也不測 Windows、WSL2 或 arm64 Linux。
