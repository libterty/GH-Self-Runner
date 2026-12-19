# 主機與 k3s

這份文件負責主機這一層：部署的順序與每支 playbook 動手前的檢查、inventory 的必填值、在 Mac 上打包（bundle）與 airgap 匯入映像、k3s 本身的安裝與設定、kubelet 的 Memory QoS、套用 manifest 的方式，以及這個 repo 建的物件帶的 label。

Loki、Grafana、Alloy 見 [`observability.zh-TW.md`](observability.zh-TW.md)；叢集裡的共用池（namespace `ci-runners`）見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)。操作步驟見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md)，決策理由見 [`../adr/`](../adr/)。

## 1. 核心名詞定義

| 名詞 | 英文對照 | 系統定義與範疇 |
|---|---|---|
| 主機 | `host` | 一台被 Ansible 管的 Linux 機器，在 `inventories/<環境>/hosts.yml` 有一筆。目前只有環境 `local`：Mac 上 OrbStack 的 arm64 機器。正式主機還沒到。 |
| 部署機 | `deploy machine` | 跑 `bundle.yml` 與 `deploy_*.yml`、`site.yml` 的那台，一律是管理者的 Mac。Ansible 從 Mac 經 SSH 連主機，不把 repo 放到主機上跑。 |
| 叢集 | `cluster` | 主機上的單節點 k3s，跑觀測元件與共用池。 |
| 打包 | `bundle` | `bundle.yml` 在 Mac 上把 k3s、helm、chart、映像下載或建好，放進 repo 根目錄的 `bundle/`（不進版控）。`deploy_*.yml` 只從 `bundle/` 複製到主機，主機不連任何 registry。 |
| 映像清單 | `image list` | `group_vars/all/images.yml` 的 `lgtm_images`：Loki、Grafana、Alloy、Alloy chart 的 config reloader 與 Grafana chart 的 k8s-sidecar，共 5 個。每筆是 `ref`（tag）加 `digest`。共用池的 runner 映像與工具映像是自己建的，不在清單裡，見〈打包〉。 |
| 部署目錄 | `infra_deploy_dir` | `/var/lib/gh-self-runner`，root 擁有、0700。放 `k3s-install.sh`、`manifests/`、`airgap/`、`charts/`、`bin/helm` 與設定檔的備份。 |
| 這個 repo 的 helm | `infra_helm_path` | `/var/lib/gh-self-runner/bin/helm`，裝 Loki、Grafana、Alloy 用。不在 PATH 上。 |
| 叢集讀得到 | `kube_cluster_reachable` | 一次執行裡只算一次的 fact。正式跑一律是 true；`--check` 時探測 `k3s kubectl get --raw /readyz`，失敗就是 false。 |
| dry-run | `--check` | `make deploy-*-check` 跑的 `ansible-playbook --check --diff`。 |
| 主機架構 | `host_arch` | 主機的 CPU 架構，決定裝哪一份 k3s、k3s 自帶的 airgap 映像與 helm。預設 `amd64`（`group_vars/all/versions.yml`），`local` 在 `inventories/local/group_vars/local.yml` 覆寫成 `arm64`。 |
| 映像架構 | `image_arch` | runner 與工具映像建哪個平台，也是 `images.yml` 的第三方映像 digest 釘的平台。所有環境都是 `amd64`：arm64 的主機靠 Rosetta 執行 amd64 映像。 |

## 2. 系統行為與約束

### 部署的順序

`site.yml` 依序跑四段，順序就是安裝順序，沒有 claim、沒有主機鎖。入口是在 Mac 上跑 `make deploy-site ENV=<環境>`：

| 順序 | 內容 | 動主機嗎 |
|---|---|---|
| 1 | preflight：`roles/preflight` 檢查 inventory（見〈inventory 的必填值〉），再以 root 跑 `observability_fs` 的 `disk.yml` 量資料磁碟的剩餘空間（見 [`observability.zh-TW.md`](observability.zh-TW.md)〈安裝前的磁碟檢查〉） | 不動；量磁碟那一步要 root |
| 2 | `deploy_k3s.yml`：建 `infra_deploy_dir` 與子目錄，接著 k3s、helm | 動 |
| 3 | `deploy_observability.yml`：匯入 `lgtm_images`，裝 Loki、Grafana（帶 dashboard 與告警的 sidecar）、Alloy | 動 |
| 4 | `deploy_runner.yml`：共用池與 CI 的 dashboard、告警規則（ConfigMap），見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈部署與註冊〉 | 動 |

**preflight 擋錯的環境：inventory 的目錄名稱不在 `github_runner_environments` 時，`site.yml` 在裝 k3s 之前就停下。** `deploy_runner.yml` 自己也擋，但單獨跑 `deploy_k3s.yml` 或 `deploy_observability.yml` 時沒有這道檢查。

每支 `deploy_*.yml` 也能單獨跑（`make deploy-k3s`、`make deploy-observability`、`make deploy-runner`）。單獨跑時它的 pre_tasks 先唯讀確認前一支跑過了，順序錯了就停下來，不會裝到一半：

| playbook | 動手前確認 | 不齊時 |
|---|---|---|
| `deploy_observability.yml` | k3s 的 node Ready、`infra_helm_path` 是檔案、`infra_deploy_dir/manifests` 與 `charts` 是目錄 | 停，提示先跑 `deploy_k3s.yml`；`--check` 時只警告 |
| `deploy_runner.yml` | inventory 在 `github_runner_environments` 裡；`bundle/ci-runner-image` 與 `bundle/ci-tools-image` 的內容格式對 | inventory 不對：停。紀錄檔格式不對：停，提示重跑 `make deploy-bundle`。紀錄檔不存在時是 Ansible 的 lookup 錯誤，不是整理過的訊息。不另外確認 node Ready |

**第二次跑同一支 playbook，除了共用池兩個 PAT 的 Secret（server-side apply 每次都算 changed）之外不應該有任何 changed。** 每個寫入的 task 都先比對現況（manifest 用 `kubectl diff`、helm release 比 chart 版本與 values、映像先列 containerd），有差異才動。

`make deploy-site` 在 PAT 加密檔存在時加 `--ask-vault-pass`，vault 密碼在 playbook 一開始就問，不會等到 k3s 與觀測元件裝完才問；`make deploy-site-check` 不讀加密檔、不問密碼。PAT 怎麼讀見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈PAT 從哪裡來〉。

### inventory 的必填值

preflight（`roles/preflight`）只有 assert，不改主機、不需要 root。它的 play 只收集最基本的 facts（`gather_subset: ["!all"]`），用來核對主機的架構：

| 檢查 | 規則 | 違反時 |
|---|---|---|
| 環境 | `inventories/<環境>/` 的目錄名稱在 `github_runner_environments`（目前只有 `local`） | 停，印出允許的環境與這次的 inventory |
| 主機在環境的 group | 主機在 `<環境>` 這個 group 裡（`group_names` 含 inventory 的目錄名稱）。不在的話 `group_vars/<環境>.yml` 不會載入 | 停，提示照 `hosts.example.yml` 放 |
| `host_arch` | 在 `bundle_host_archs`（`amd64`、`arm64`）裡 | 停 |
| `image_arch` | `amd64` 或 `arm64` | 停 |
| 主機實際的架構 | facts 的 `architecture`（`x86_64` 換成 `amd64`、`aarch64` 換成 `arm64`）等於 `host_arch` | 停，印出兩邊的值 |
| `lgtm_min_free_gb` | 不小於 0 的數字（從 `-e` 傳進來的字串也接受） | 停 |

preflight 只在 `site.yml` 跑。單獨跑 `deploy_k3s.yml` 時不核對架構，主機不在環境的 group 時會照預設的 `amd64` 裝 k3s。

覆寫 `group_vars/all/` 的預設值放兩個地方：

| 放哪 | 進版控 | 放什麼 |
|---|---|---|
| `inventories/<環境>/group_vars/<環境>.yml` | 會 | 環境共用的設定（主機架構、資源），不放主機位址與使用者名稱 |
| `inventories/<環境>/host_vars/<主機>.yml` | 不會 | 只屬於那台主機、不想公開的值 |

**inventory 的值必須（MUST）寫在這兩個地方，不能寫在 `hosts.yml` 的 `all.vars` 或 `inventories/<環境>/group_vars/all.yml`：這兩者的優先序都比 playbook 旁的 `group_vars/all/` 低，寫在那裡的值會被預設值蓋掉，而且不會有任何警告。** `inventories/<環境>/group_vars/<環境>.yml` 是 inventory 的 group_vars（不是 all），優先序比 playbook 的 `group_vars/all/` 高；`tests/test_inventories.py` 用真的 ansible-core 確認 `local` 的值會蓋過預設。

實際的 `hosts.yml` 與 `host_vars/<主機>.yml` 不進版控（`.gitignore` 擋掉），repo 只有 `*.example.yml` 與 `group_vars/<環境>.yml`。範例檔名跟主機名稱刻意不同，Ansible 不會把它當成真的 host_vars 載入。`make deploy-*` 一律要 `ENV=<環境>`，沒給、環境不存在、缺 `hosts.yml` 或填好的 host_vars 時，`deploy-inventory` 在呼叫 Ansible 之前就停下並說明缺什麼。

### 打包

`make deploy-bundle` 跑 `bundle.yml`，在 Mac 本機（localhost）執行，不需要 root、不需要 ENV。產出放在 `bundle_dir`（repo 根目錄的 `bundle/`）。不能用 `--check`：`--check` 會跳過所有 command，打包等於沒做。依序：

1. 確認 skopeo、`docker buildx`、helm 都在。
2. 對 `bundle_host_archs` 的每個架構（`amd64`、`arm64`），下載 k3s 的 binary 與 airgap 映像到 `bundle/k3s/<架構>/`（對官方的 `sha256sum-<架構>.txt` 驗），helm 解到 `bundle/helm/<版本>/linux-<架構>/`（對官方的 `.sha256sum` 驗）；再下載同一個 tag 的 `install.sh`（跟架構無關，對 `k3s_install_script_sha256` 驗）。`bundle.yml` 不讀 inventory，不知道要部署到哪個架構的主機，所以兩種都打包，兩份放在不同路徑，不互相覆蓋；`deploy_k3s.yml` 依 `host_arch` 取用。
3. 用 `helm pull` 下載 Loki、Grafana、Alloy 三個 chart，對 `lgtm_charts.*.sha256` 驗。
4. 用 `skopeo copy --preserve-digests` 把 `lgtm_images` 照 digest 存成 OCI archive。先寫暫存檔，成功才改名，中途失敗不會留下看起來完整的檔案。
5. 用 `docker buildx build --platform linux/<image_arch>` 建 runner 映像與工具映像，存成 tarball，名稱與 tag 寫進紀錄檔。
6. 拿掉每個檔案的 group 與 other 權限，再在 umask 077 下寫 `SHA256SUMS`。內容沒變時不換檔、不回報 changed。

共用池的兩個映像：

| 映像 | Dockerfile | tag | 紀錄檔 |
|---|---|---|---|
| runner 映像 `gh-self-runner-runner` | `images/ci-runner/`，官方底層映像以 linux/amd64 manifest 的 digest 釘住（這是它唯一的外部錨） | runner 版本加 Dockerfile 與進入點腳本內容的 sha256 前 12 碼 | `bundle/ci-runner-image` |
| 工具映像 `gh-self-runner-tools`（listener 與探測） | `images/ci-tools/`，build context 是 `ci-scheduler/`；golang 與 distroless 底層映像以 digest 釘住 | Dockerfile 加上 `ci-scheduler/` 所有檔案（不含 `*_test.go`）內容的 sha256 前 12 碼 | `bundle/ci-tools-image` |

已經下載過的檔案不重抓。版本全部釘在 `group_vars/all/versions.yml`：

| 元件 | 版本 |
|---|---|
| k3s | `v1.37.3+k3s1` |
| helm | `v4.3.2` |
| `host_arch`（預設） | `amd64`；`local` 是 `arm64` |
| `image_arch` | `amd64` |

`--preserve-digests` 不能拿掉：registry 上很多映像是 Docker v2 manifest，skopeo 寫 OCI archive 時預設會轉成 OCI manifest，digest 跟著變，匯入後的 digest 檢查就會失敗。

**`images.yml` 的 digest 必須（MUST）是 `linux/amd64` 的單一平台 manifest，不能是多平台 index：skopeo 不帶 `--all` 時對 index 只存目前平台那一份，存出來的 digest 是平台 manifest 的，跟 index 對不上，匯入後的檢查會把映像刪掉並停下。**

主機架構與映像架構是兩個變數：`local` 的 OrbStack 機器是 arm64，k3s 與 helm 用 arm64，映像維持 amd64，在 arm64 節點上靠 Rosetta 執行（`ctr images import` 預設只匯入主機架構的映像，所以匯入時一律帶 `--platform linux/<image_arch>`；不帶的話，buildx 以 `type=docker` 存的單一平台 tarball，例如 runner 與工具映像，會整份被濾掉，只回 `image might be filtered out`）。runner 與工具映像的 tag 不含架構：改了 `image_arch` 卻沒刪掉 `bundle/images/` 裡的舊 tarball，打包會沿用舊的那份。

### 打包的信任邊界

`SHA256SUMS` 是同一份 bundle 自己產的，只防複製途中損壞，不防有人改過 bundle。所以：

- 匯入映像前，`bundle/` 與 `SHA256SUMS` 只要 group 或 other 可寫就停（`airgap_images` 的檢查）。打包的最後一步已經拿掉這些權限；Mac 的 umask 是 002 也不影響。
- 第三方映像另外以 `images.yml` 的 digest 為錨，chart 以 `versions.yml` 的 sha256 為錨，複製到主機後再驗一次。
- runner 映像與工具映像只以 Dockerfile 釘的底層映像 digest 為錨；Dockerfile 裡 apt 裝的套件沒有釘版本，每次打包可能拿到不同的修補版。

### airgap 匯入映像

`roles/airgap_images` 由呼叫的 playbook 傳入 `airgap_images_list`（第三方映像，沒給就停）；共用池另外傳 `airgap_images_built_records`，讀 `bundle/` 裡的紀錄檔匯入自己建的映像。

1. 列出 containerd（namespace `k8s.io`）已經有的映像，清單上已經在的不重複匯入。
2. 缺的映像：把 tarball 複製到 `infra_deploy_dir/airgap/images/`，用 `SHA256SUMS` 那一行跑 `sha256sum --check`，`k3s ctr images import`，再刪掉 tarball。
3. 每次都核對每個第三方映像在 containerd 裡的 digest，不論這次有沒有匯入。不符時先 `ctr images rm` 再停下，下一輪才會重新匯入。
4. digest 對了，而且 containerd 裡沒有 `<repository>@<digest>` 這筆名稱時，用 `ctr images tag` 補上。

第 4 步不能少：`ctr images import` 只建 `name:tag`，Pod 寫的是 `name:tag@sha256:…`，CRI 要靠 `name@sha256` 這筆名稱才找得到映像，少了就停在 `ErrImageNeverPull`。

所有 chart 與 manifest 都用 `imagePullPolicy: Never`，主機不從任何 registry 拉映像；映像沒匯入時 Pod 停在 `ErrImageNeverPull`，不會悄悄連外。

### k3s 的安裝與設定

`roles/k3s` 在 `deploy_k3s.yml` 裡無條件跑：

1. 讀 `/usr/local/bin/k3s --version`。已裝的版本比 `k3s_version` 新就停（不降版）；檔案在卻讀不到版本也停。這一步在 `--check` 時照樣真的讀。
2. 複製 binary、k3s 的 airgap 映像與 `install.sh`（放 `infra_deploy_dir/k3s-install.sh`）。
3. `/etc/rancher/k3s/config.yaml`、Traefik 的設定檔與 kubelet 的 Memory QoS drop-in 要改寫時，先把原檔備份成 `.bak-<時間>`，並印出遮蔽過 token、secret、password、key 的差異。
4. 用 `INSTALL_K3S_SKIP_DOWNLOAD=true` 跑 `install.sh`（`/etc/systemd/system/k3s.service` 已經存在就跳過）。
5. 啟動並設成開機啟動，等 node Ready（最多 300 秒）。

k3s 的設定：

| 設定 | 值 | 效果 |
|---|---|---|
| `write-kubeconfig-mode` | `0600` | `/etc/rancher/k3s/k3s.yaml` 只有 root 讀得到 |
| `cluster-cidr` | `10.42.0.0/16` | Pod 的位址；共用池的 egress 規則要它落在被擋的 `10.0.0.0/8` 裡 |
| `service-cidr` | `10.43.0.0/16` | 同上 |
| `secrets-encryption` | `true` | Secret 在 k3s 的資料庫裡加密。金鑰在同一顆磁碟上，擋不住拿走整顆磁碟的人 |

k3s 內建的 Traefik、ServiceLB、local-path-provisioner 都留著。共用池沒有對外的 HTTP 服務，Traefik 只用 `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` 的 HelmChartConfig 收緊：80 不對外、access log 不記 URL 路徑與任何 header、關掉版本檢查與匿名統計。

ServiceLB 用 hostPort 把 Traefik 的 443 開在主機上。**主機上原本就有別的服務聽 443（連 127.0.0.1 也算）時，部署後連到主機 443 的流量會被轉進 Traefik，那個服務不會報錯，只是再也收不到 443 的連線。**

### 資源保護

觀測元件與共用池在同一台主機上。主機資源吃緊時，先被拖慢、先被殺的要是 CI。

**觀測元件是 Guaranteed QoS**（每個 container 的 cpu 與 memory 都是 request 等於 limit，含 Alloy chart 注入的 config reloader），數值在 `group_vars/all/lgtm.yml` 的 `lgtm_resources`。共用池的 runner、listener、探測刻意是 Burstable，用 PriorityClass `ci-runner-low`（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈資源上限〉）。`tests/test_guaranteed_qos.py` render chart 實際產生的 Pod 逐一檢查；例外清單是空的。驗證看 Pod 的 `.status.qosClass` 與 cgroup，不看設定檔。

**Memory QoS**：k3s 的 kubelet 設定 `memoryThrottlingFactor` 與 `memoryReservationPolicy`，Burstable Pod 的 cgroup 才有 `memory.high`。設定由 `roles/k3s` 寫成 kubelet 的 drop-in `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`（k3s 以 `--config-dir` 載入，依檔名排在它自己的 `00-`、`10-` 之後），寫之前檢查 factor 在 0 與 1 之間，改寫時先備份、印出差異。值在 `group_vars/all/k3s.yml`：`k3s_memory_qos_enabled: true`、`k3s_memory_throttling_factor: 0.9`、`k3s_memory_reservation_policy: "None"`。`k3s_memory_qos_enabled` 改成 false 時，先備份再刪掉 drop-in。

- 1.37 的 feature gate 預設已開，但不設這兩個欄位不會寫 `memory.high`。
- 前提是 cgroup v2。
- 效果是 CI 的記憶體逼近上限時先被拖慢。**超過 `memory.max` 仍會被 OOM kill，把 Memory QoS 當成「CI 不會被 OOM kill」的保證，會在 CI 記憶體暴增時誤判其他服務很安全。**
- 這個設定作用於整台主機：每個 Burstable 的 Pod 都會被設 `memory.high = request + factor x (limit - request)`，Guaranteed 的 Pod 不受影響。重啟前就在跑的容器不會被設。
- kubelet 起不來時照 runbook 回退設定、等節點恢復，不部署其他東西。

**逐出與 OOM 的順序**：

- kubelet 因記憶體不足逐出 Pod 時，先逐出 CI Pod（Burstable、PriorityClass `ci-runner-low`）。
- PriorityClass 只影響 kubelet 逐出的順序，不決定 kernel OOM 殺誰；kernel OOM 看的是 QoS 決定的 OOM 分數，所以觀測元件要是 Guaranteed。

**磁碟**：runner Pod 有 `ephemeral-storage` 的 requests 與 limits（2Gi、25Gi），`ci-runners` 的 ResourceQuota 也有總額，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈資源上限〉；超過的 Pod 被逐出，不會讓節點進入 DiskPressure。emptyDir 的 `sizeLimit` 管不到容器的可寫層與 stdout log，所以兩者都要。這組值是暫定。

### 套用 manifest

所有 manifest 都經 `roles/kube/tasks/apply.yml` 套用：

1. 把 render 好的內容寫到 `infra_deploy_dir/manifests/<名稱>.yaml`（0600）。
2. `k3s kubectl diff --filename -` 從 stdin 比對這次的內容。結束碼 0 是沒差異、1 是有差異、大於 1 才算失敗。
3. 只有結束碼是 1 時才 `kubectl apply`，並回報 changed。

不看 apply 的輸出判斷 changed：client-side apply 對 ValidatingAdmissionPolicy 這類會被 server 補預設值的物件，每次都印 `configured`，結果其實一樣。

- **不用 kube 套用 Secret**：manifest 會寫在主機的檔案裡。Secret 一律另外經 stdin 交給 `kubectl`。
- 呼叫端要先用 `set_fact` 把模板 render 成字串再傳進來。在 `include_role` 的 vars 裡寫 `lookup('template')` 會延遲求值，跑到 `kube` 這個 role 找模板，遇到同名模板就套錯（`tests/test_include_role.py` 用真的 ansible-core 鎖住）。

### dry-run 能驗到什麼

正式跑時一律當成叢集在，讀不到就讓原本的 task 失敗。`--check` 時，凡是要讀叢集的步驟先看 `kube_cluster_reachable`：讀不到（k3s 沒裝，或裝了但 API 沒回應）就跳過並印一行 `[WARNING] --check: …`，讓 dry-run 跑完。跳過的項目：

| 元件 | 沒驗到的事 |
|---|---|
| k3s | 啟動 k3s、等 node Ready |
| kube | 每份 manifest 跟叢集的差異 |
| airgap_images | containerd 已有的映像與 digest（清單上的映像都當成要匯入） |
| observability_fs | 見 [`observability.zh-TW.md`](observability.zh-TW.md)〈dry-run 能驗到什麼〉 |
| github_runner | listener 現有的 PAT 雜湊；manifest 的差異 |

在還沒裝 k3s 的主機上，dry-run 仍然需要打包好的 `bundle/`。`tests/test_check_mode.py` 用真的 ansible-core 在沒有 k3s 的 localhost 跑 `--check`，確認觀測元件那一段跑得完並印出跳過了什麼。

## 3. 相依與資料合約

### 主機要先有的東西

| 項目 | 誰需要 | 沒有時 |
|---|---|---|
| 從 Mac 經 SSH 登入的帳號 | 每支 `deploy_*.yml` 與 `site.yml` | 連不上 |
| `python3` | Ansible 的模組、`observability_fs` 的磁碟檢查 | 停在第一個要 python 的 task |
| sudo（Ansible 的 `become`） | 每支 `deploy_*.yml` | 要密碼時加 `ANSIBLE_ARGS=-K` |
| cgroup v2 | Memory QoS | 不會寫 `memory.high` |
| 連外到 `api.github.com` | `deploy_runner.yml` 的 private 檢查，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈部署與註冊〉 | 停在檢查那一步 |

Mac 這一側：skopeo、docker 加 buildx、helm（打包）、uv（`make deploy-*` 用 `uvx` 跑釘住的 ansible-core 2.22.1）。`make doctor` 會列出缺什麼。

### 主機上的路徑

| 路徑 | 擁有者與權限 | 內容 |
|---|---|---|
| `/var/lib/gh-self-runner` 與子目錄 | root，0700 | `k3s-install.sh`、`manifests/`、`airgap/`、`charts/`、`bin/helm` |
| `/etc/rancher/k3s/config.yaml` | root，0600 | k3s 設定 |
| `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` | root | Traefik 的 HelmChartConfig |
| `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf` | root | kubelet 的 Memory QoS drop-in |
| `/etc/rancher/k3s/k3s.yaml` | root，0600 | k3s 的管理者 kubeconfig，Ansible 與這個 repo 的 helm 用它 |

觀測元件在主機上的路徑見 [`observability.zh-TW.md`](observability.zh-TW.md)。共用池在主機上不放任何檔案；舊版留下的 `/etc/apparmor.d/ci-runner` 由移除共用池時清掉，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈移除共用池〉。

### label

每個由這個 repo 建的物件都帶 `gh-self-runner/managed-by: gh-self-runner`（`infra_managed_by`）。值只記是誰裝的，不是擁有權：monitoring 的 namespace、NetworkPolicy 與 Grafana sidecar 的 Role、Grafana 的 admin Secret、CI 的 dashboard 與告警的 ConfigMap（`github_runner` 建）、`ci-runners` 的所有物件與共用池的 cluster 層級物件。listener 建的 runner Pod 也帶同一個 label（值寫在 `ci-scheduler/internal/kube/pod.go`）。

**改 `infra_managed_by` 時，`pod.go` 的 `managedByValue` 要一起改：兩邊各寫一份，不同步的話 runner Pod 的 label 跟其他物件對不上，不會有任何錯誤。**

Grafana 的兩個 sidecar 收 ConfigMap 時讀的是另外兩個 label：`gh-self-runner/grafana-dashboard: "true"` 與 `gh-self-runner/grafana-alert: "true"`，見 [`observability.zh-TW.md`](observability.zh-TW.md)〈Grafana 的 dashboard 與告警 sidecar〉。

### 驗證到哪裡

- 每次 `make check` 跑 syntax-check、ansible-lint（production profile）與 pytest，pytest 用 jinja2 實際 render 模板、求值條件式，不連主機；`tests/test_check_mode.py` 用真的 ansible-core 跑沒有叢集時的 `--check`。CI 跑同一套。
- **這個 repo 還沒在任何主機上部署過。** `local` 的 OrbStack arm64 機器上手動驗過（沒有經過這個 repo 的 playbook）：arm64 的 k3s v1.37.3+k3s1 的系統 Pod 建得起來；arm64 節點能匯入並執行 amd64 映像（Rosetta）；kubelet 的 `/stats/summary` 有節點的記憶體與 CPU 用量；核心沒有 AppArmor 與 PSI，cgroup v2 有。
- 還沒驗：`make deploy-site ENV=local` 從零跑完、第二次 `changed=0`；Memory QoS 在主機上讓 runner Pod 的 cgroup 有 `memory.high`；觀測元件的 `.status.qosClass` 是 `Guaranteed`。
