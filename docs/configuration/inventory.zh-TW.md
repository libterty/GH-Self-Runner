[English](./inventory.md) | **繁體中文**

# inventory 與主機的設定

一個環境的 inventory 怎麼放、覆寫值放哪裡，以及主機、k3s 與版本的變數和預設值。預設值在 `group_vars/all/main.yml`、`k3s.yml` 與 `versions.yml`。共用池的變數見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)，觀測元件的見 [`observability.zh-TW.md`](observability.zh-TW.md)，憑證見 [`secrets.zh-TW.md`](secrets.zh-TW.md)。主機與 k3s 怎麼用這些值，見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md)。

`tests/test_doc_config.py` 會拿這頁的每個變數、預設值與 `local` 的值，跟 `group_vars` 及 `inventories/local/group_vars/local.yml` 比對。

## 一個環境的檔案

每個環境是 `inventories/` 底下的一個目錄，目錄名稱就是每個 `make deploy-*` 都要給的 `ENV`。符合[合法環境規則](../spec/k3s-host.zh-TW.md#怎樣算合法的環境)的目錄就是環境：名稱符合 `^[a-z][a-z0-9_]*$`、有 `group_vars/<環境>.yml`、主機在 `<環境>` 這個 group 裡。repo 內建 `local`（Mac 上 OrbStack 的 arm64 機器，目前唯一部署過的）與 `server`（原生 amd64 主機的範例，還沒部署過）。加環境的步驟見[加一個環境](../operations/deploy.zh-TW.md#加一個環境)。

| 檔案 | 進版控 | 放什麼 |
|---|---|---|
| `inventories/<環境>/hosts.example.yml` | 是 | inventory 範例。複製成 `hosts.yml` 再填連線資訊 |
| `inventories/<環境>/hosts.yml` | 否 | 實際的 inventory：主機名稱、`ansible_host`、`ansible_user`。主機必須放在 `<環境>` 這個 group 底下，不然 `group_vars/<環境>.yml` 不會套用；`site.yml` 的 preflight 與 `deploy_runner.yml` 檢查到就停 |
| `inventories/<環境>/host_vars/<主機>.example.yml` | 是 | host_vars 範例，複製成 `<主機>.yml`。檔名故意跟主機名稱不同，Ansible 才不會把它當成真的 host_vars 載入 |
| `inventories/<環境>/host_vars/<主機>.yml` | 否 | 只屬於這台主機、不該公開的值，包括 repo 清單（`github_runner_repos`） |
| `inventories/<環境>/group_vars/<環境>.yml` | 是 | 整個環境共用的設定（主機架構、資源），不放主機位址與使用者名稱 |
| `inventories/<環境>/ci-runner.vault` | 否 | 加密的 PAT，見 [`secrets.zh-TW.md`](secrets.zh-TW.md) |

`ENV` 沒給、環境不存在，或缺 `hosts.yml`、缺填好的 host_vars 時，`make deploy-*` 在呼叫 Ansible 前就停下，並說明缺什麼。

## repo 清單

共用池服務的 repo 都是 private，名稱不進版控。`github_runner_repos` 在 `group_vars/all/github_runner.yml` 的預設值是空清單，每個環境在自己的 host_vars 檔設實際的清單。`local` 的做法是把 `inventories/local/host_vars/gh-self-runner-local.example.yml` 複製成 `gh-self-runner-local.yml`，再換掉範例那一筆：

```yaml
github_runner_repos:
  - name: <repo>                            # GitHub 上的 repo 名稱，小寫
    url: https://github.com/<owner>/<repo>  # repo 層級，不是 organization 層級
```

清單是空的或有一筆不合格時，`roles/github_runner/tasks/validate.yml` 會讓 `deploy_runner.yml` 停下。寫到 repo 名稱的設定也放同一個檔案：`repoMax` 的一筆（Ansible 不合併 dict，要把整個 `github_runner_listener_settings` 複製過去）。告警 `ci-runner-listener-not-polling` 與 `ci-runner-demand-read-failing` 補 0 的 series 在部署時從這份清單產生，所以加一個 repo 就是改這個檔案再跑 `make deploy-runner`；完整步驟見 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md#步驟-5--把-repo-加進清單)。

## 覆寫值放哪裡

**覆寫預設值只能放在 `inventories/<環境>/group_vars/<環境>.yml` 或 `inventories/<環境>/host_vars/<主機>.yml`，不要放在 `hosts.yml` 的 `all.vars`，也不要放在 `inventories/<環境>/group_vars/all.yml`。** 這兩個地方的優先順序都低於 playbook 旁邊的 `group_vars/all/`，放在那裡的值會被預設值蓋掉，而且沒有任何警告。`tests/test_inventories.py` 用真的 ansible-core 確認 `local` 的值蓋得過預設值。Ansible 不合併 dict：只想改 dict 裡的一個鍵，也要把整個 dict 抄過去。細節見 [inventory 的值放哪裡](../spec/k3s-host.zh-TW.md#inventory-的值放哪裡)。

## 主機與目錄

| 變數 | 預設值 | 說明 |
|---|---|---|
| `infra_deploy_dir` | `/var/lib/gh-self-runner` | 主機上的部署目錄，擁有者是 root：k3s 的 `install.sh`、manifest、airgap 的 tarball、chart 與 helm 都放這裡 |
| `infra_helm_path` | `{{ infra_deploy_dir }}/bin/helm` | 這個 repo 自己的 helm，不放進主機共用的 `PATH` |
| `bundle_dir` | `{{ playbook_dir }}/bundle` | `bundle.yml` 在 Mac 上把 k3s、helm 與映像下載到這裡，`deploy_*.yml` 從這裡複製到主機 |
| `infra_managed_by` | `gh-self-runner` | label `gh-self-runner/managed-by` 的值，這個 repo 裝的每個物件都帶著它 |

## 架構與版本

每個版本都釘死。升版時改這裡、用 `bundle.yml` 重新打包，再跑對應的 `deploy_*.yml`。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `host_arch` | `amd64` | 主機的 CPU 架構：決定裝哪個 k3s、哪批 k3s 的 airgap 映像、哪個 helm。preflight 會拿它跟主機實際的架構比，不符就停 |
| `image_arch` | `amd64` | runner 與工具映像建給哪個平台，也是 `images.yml` 裡第三方 digest 的平台。每個環境都維持 amd64，arm64 的主機透過 Rosetta 跑。要改就得連 digest 與 Dockerfile 一起重新釘 |
| `bundle_host_archs` | `[amd64, arm64]` | `bundle.yml` 替哪些主機架構下載 k3s 與 helm（它不讀 inventory）。preflight 只接受這份清單裡的 `host_arch` |
| `k3s_version` | `v1.37.3+k3s1` | k3s 的版本。只能升不能降：`roles/k3s/tasks/check_version.yml` 擋降版 |
| `k3s_install_script_sha256` | `ed01f89fd977bf20ac1516bbebf8370bf3ddbaa55dac8aba610956a4c78cc00b` | 同一個 k3s tag 的 `install.sh` 的 sha256（release 的 checksum 檔沒有它）。改 `k3s_version` 時要重算 |
| `k3s_binary_names` | `{amd64: k3s, arm64: k3s-arm64}` | 各架構在 release 裡的 k3s 執行檔名稱 |
| `k3s_binary_name` | `{{ k3s_binary_names[host_arch] }}` | 這台主機用的執行檔名稱 |
| `helm_version` | `v4.3.2` | 這個 repo 自己的 helm（`infra_helm_path`）的版本 |

觀測元件的 chart 版本見 [`observability.zh-TW.md`](observability.zh-TW.md#chart-與映像)，runner 的版本見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#映像)。

## k3s

| 變數 | 預設值 | 說明 |
|---|---|---|
| `k3s_cluster_cidr` | `10.42.0.0/16` | Pod 網段。必須在 runner 的 egress 擋掉的 `10.0.0.0/8` 裡面（`tests/test_github_runner.py`） |
| `k3s_service_cidr` | `10.43.0.0/16` | Service 網段，規則同上 |
| `k3s_memory_qos_enabled` | `true` | 用 `kubelet.conf.d` 的 drop-in 打開 kubelet 的 Memory QoS：記憶體接近上限時，先被 cgroup v2 的 `memory.high` 減速，而不是直接撞到 `memory.max` 被 OOM kill。主機要用 cgroup v2 |
| `k3s_memory_throttling_factor` | `0.9` | `memory.high` = request + 係數 ×（limit − request）。越小越早減速。runner Pod（1Gi、2Gi）大約是 1.9Gi |
| `k3s_memory_reservation_policy` | `None` | `None` 不寫 `memory.min` 與 `memory.low`，不鎖任何記憶體 |

## `local` 的覆寫

`inventories/local/group_vars/local.yml` 的數字都是照 8 核、約 8 GiB 記憶體、約 17 GiB 可用磁碟的機器算的。機器的大小變了就要重算。

| 變數 | `local` 的值 | 為什麼 |
|---|---|---|
| `host_arch` | `arm64` | OrbStack 的機器是 arm64；映像維持 amd64，透過 Rosetta 跑 |
| `github_runner_max_runners` | `2` | 兩個 runner 各 2048Mi 就佔掉 4 GiB，沒有空間再多 |
| `github_runner_quota_cpu_millicores` | `4500` | 2 × 2000 + 200 + 300 |
| `github_runner_quota_memory_mib` | `4608` | 2 × 2048 + 256 + 256 |
| `github_runner_quota_pods` | `4` | 2 個 runner + listener + reconcile |
| `github_runner_quota_ephemeral_storage_requests_mib` | `4176` | 2 × 2048 + 64 + 16 |
| `github_runner_quota_ephemeral_storage_limits_mib` | `51392` | 2 × 25600 + 128 + 64。比磁碟大：每個 runner 25Gi 的上限寫在 `pod.go`；job 把磁碟寫滿時由 kubelet 的驅逐處理 |
| `github_runner_listener_settings.capacityMin` | `1` | 硬上限只有 2，最小值也是 2 的話名額永遠不動；從 1 開始，才看得到 `capacity_limit` 往上加 |
| `github_runner_listener_settings.perRepoMax` | `2` | 總共只有 2 個名額；預設的 3 超過硬上限，`validate.yml` 會停下 |
| `lgtm_resources.loki` | `{requests: {cpu: 500m, memory: 512Mi}, limits: {cpu: 500m, memory: 512Mi}}` | Alloy 現在只收共用池的 log；砍到 512Mi 才放得進 8 GiB |
| `lgtm_resources.grafana` | `{requests: {cpu: 1000m, memory: 1536Mi}, limits: {cpu: 1000m, memory: 1536Mi}}` | 第一次部署時 768Mi 被 OOMKilled：在 Rosetta 底下載入內建 plugin 比較吃記憶體。這是猜的，要照實際用量調 |
| `lgtm_resources.alloy` | `{requests: {cpu: 300m, memory: 512Mi}, limits: {cpu: 300m, memory: 512Mi}}` | 同 Loki |
| `lgtm_disk.loki` | `4Gi` | 一個 repo 30 天的 log 遠低於 4Gi |
| `lgtm_disk.grafana` | `1Gi` | 跟 Loki 合計 5Gi 的 PVC |
| `lgtm_min_free_gb` | `10` | 5Gi × 1.75 再無條件進位。這台機器約有 17 GiB 可用 |

Ansible 不合併 dict，所以 `local.yml` 把兩個 dict 整份重寫。`tests/test_inventories.py` 確認 `github_runner_listener_settings` 的其他鍵等於預設值，以及 `lgtm_resources` 有預設值的每個鍵；config reloader 與 Grafana 的 sidecar 沿用預設值。
