[English](./requirements.md) | **繁體中文**

# 需要準備的東西

第一次部署前要備齊的東西：Mac 上的工具、一台 Mac 經 SSH 連得進去的 Linux 主機，以及 GitHub 上一個要服務的 private repo 和兩把 fine-grained PAT。打包與部署都在 Mac 上做，主機不從 registry 拉映像，也不放這個 repo 的 clone。下面都備齊之後，接著照 [`quick-start.zh-TW.md`](quick-start.zh-TW.md) 做。

## Mac 上的工具

`make doctor` 會檢查下面這些工具，缺什麼就印出安裝指令，不會自己裝。

```bash
make doctor
```

最後一行是 `All required tools are installed.`；第一組的工具缺了，結束碼是 1。

| 分組 | 工具 | 用途 |
|---|---|---|
| 開發（必要） | git、uv、helm、shellcheck、go、node（rulesync 用 `npx` 跑）、docker 與 buildx | `make check`；打包也要用 helm 與 docker buildx |
| 部署 | skopeo、python3、orb（OrbStack） | 打包與部署。這一組缺了會印 `[missing]`，但不影響結束碼 |

- Ansible 不用自己裝：每個 `make deploy-*` 都用 `uvx` 跑 `Makefile` 釘住的 ansible-core 2.22.1。
- `make ci-pat-store` 在暫時的 uv 環境裡用 Python 3.13 以上跑 ansible-core 的 VaultLib；Mac 上沒有這個版本的 Python 時 uv 會自己抓。
- 打包時 Docker Desktop 要開著：runner 與工具映像用 `docker buildx` 建。裝了 docker 但 daemon 沒在跑時，`make doctor` 會印一行 `[warn]`。
- OrbStack 只有 `local` 環境用得到。

## 主機

repo 內建的環境裡，目前只部署過 `local`：Mac 上 OrbStack 的 arm64 機器，跑 Ubuntu 24.04（`ubuntu:noble`），用 Rosetta 跑 amd64 的 runner、工具與觀測元件映像。repo 也內建 `server`，是原生 amd64 主機（8 vCPU、16 GiB 記憶體、100 GB 磁碟）的範例環境，還沒部署過。原生 amd64 的 Ubuntu 26.04 主機上，只把共用池部署到別的工具裝好的 k3s 叢集過（[驗證紀錄](../spec/ci-runner.zh-TW.md#在原生-amd64-主機上驗證到的)）；替新主機加環境見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md#加一個環境)。

| 項目 | 為什麼要 | 少了會怎樣 |
|---|---|---|
| Mac 經 SSH 登得進去的帳號 | 每支 playbook 都經 SSH 連線 | 連不上 |
| sudo | 每支 `deploy_*.yml` 都用 `become` | sudo 要密碼時加 `ANSIBLE_ARGS=-K` |
| `python3` | Ansible 的模組，以及裝觀測元件前的磁碟檢查 | 停在第一個需要 Python 的 task |
| cgroup v2 | kubelet 的 Memory QoS | 不會寫入 `memory.high` |
| 能往外連 `api.github.com` | `deploy_runner.yml` 的 private 檢查；listener 與對帳也只往外連 GitHub | 停在那個檢查 |
| 固定的 IPv4 位址（靜態位址或 DHCP 保留），或位址換了之後重跑 `make deploy-runner` | 部署會把節點的 IPv4 位址寫進 listener 的 NetworkPolicy 與 `kubeletUrl` | 換了位址不會有地方報錯。listener 讀不到節點使用率，只開 `capacityMin` 個 runner；可能完全建不出 runner Pod（未實測）。見 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#ci-排隊或並行數不對) |
| 架構跟 `host_arch` 一致 | preflight 比對主機實際的架構與 `host_arch`（預設 `amd64`，`local` 設成 `arm64`） | preflight 停下並印出兩個值 |
| 放觀測資料的磁碟空間 | local-path 目錄所在的檔案系統至少要剩 `lgtm_min_free_gb` GB（預設 25，`local` 設成 10） | 裝 Loki 與 Grafana 之前就停 |

`local` 的機器是由 OrbStack 用 DHCP 配位址（在機器上跑 `ip -4 addr show eth0`，位址會標 `dynamic`），所以固定位址那一列對它也適用。

`inventories/local/group_vars/local.yml` 的數字是照 Phase 0 量到的機器算的：8 核、約 8 GiB 記憶體、約 17 GiB 可用磁碟，放得下 2 個 runner。機器比這小就要重算。主機完整的前提見 [`../spec/k3s-host.zh-TW.md`](../spec/k3s-host.zh-TW.md#主機要先有的東西)。

## GitHub

| 項目 | 要求 |
|---|---|
| 被服務的 repo | **private，而且不能 fork。** public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼。部署時不帶憑證就讀得到這個 repo（代表它是 public）就停 |
| Actions secret | 被服務的 repo 在 repo 與 environment 層級都沒有；部署不會檢查這一項 |
| repo 的 admin | 建涵蓋這個 repo 的 PAT、設 `CI_SELF_HOSTED` 變數、刪 scale set 都要 |
| 兩把 fine-grained PAT | listener 一把、對帳一把（以探測的 PAT 存放），見下表 |

| PAT | 權限 | Repository access |
|---|---|---|
| listener | Administration：Read and write；Actions：Read-only | 只選被服務的 repo |
| 探測（給對帳用） | Actions：Read-only；Metadata：Read-only | 只選被服務的 repo |

兩把都在被服務 repo 的 admin 帳號建，路徑是 **Settings → Developer settings → Personal access tokens → Fine-grained tokens**。怎麼存、怎麼交給部署見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#把-pat-存進加密檔)；背後的安全模型見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md#pat-從哪裡來)。

## 下一步

- [`quick-start.zh-TW.md`](quick-start.zh-TW.md)：把 k3s、觀測元件與共用池部署到 `local` 的機器。
- [`onboard-a-repository.zh-TW.md`](onboard-a-repository.zh-TW.md)：讓一個 repo 的 CI 改跑在共用池。
