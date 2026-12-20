[English](./README.md) | **繁體中文**

# GH-Self-Runner

在一台 Linux 主機上跑的 GitHub Actions self-hosted runner 共用池。用 Ansible 從 Mac 經 SSH 在主機上裝好 k3s，把 listener、只接一個 job 的 runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s，主機不從 registry 拉映像。

listener 是這個 repo 自己寫的（`ci-scheduler/`），用 GitHub 官方的 `actions/scaleset` client 替每個被服務的 repo 註冊兩個 scale set（`<repo>-push`、`<repo>-pr`），依節點使用率與每個 repo 的上限分名額。每個 job 有自己的 runner Pod，跑完那一個 job 就刪掉。這個 repo 的 Python 只有測試與工具，沒有應用程式。

![Grafana 裡的 CI runner dashboard，涵蓋 50 分鐘：依事件類型與優先順序分的 job 排隊時間 p95 大約 50 秒、一個 repo 佔用的名額在 0、1、2 之間變動而上限是 2、探測成功率 100%，以及探測的排隊秒數](docs/images/dashboard.png)

`local` 環境上 `CI runner` dashboard 的四個面板，時間是 2026-12-19 22:45 到 23:35（UTC+8）。repo 名稱換成了 `example/repo`。

## 為什麼不用 actions-runner-controller？

[actions-runner-controller](https://github.com/actions/actions-runner-controller)（ARC）是 GitHub 官方在 Kubernetes 上跑 self-hosted runner 的通用做法，也是 GitHub 有提供支援的做法。GH-Self-Runner 的範圍比較窄：一台不連 registry 的 Linux 主機，讓好幾個 repo 依先後順序共用一小批名額。

| | ARC（runner scale set） | GH-Self-Runner |
|---|---|---|
| 跑在哪 | 你自己維運的 Kubernetes 叢集，用 Helm 安裝 | 一台 Linux 主機（amd64 或 arm64），Ansible 從 Mac 經 SSH 在主機上裝 k3s |
| 映像 | chart 與映像從 `ghcr.io` 拉，映像可以複製到私有 registry | k3s、helm、chart 與映像在 Mac 上打包並驗過 checksum 再匯入，每個 Pod 都用 `imagePullPolicy: Never` |
| 範圍 | repo、organization 或 enterprise 層級的 scale set，可以用 runner group | 只有 repo 層級，每個 repo 兩個 scale set（`<repo>-push`、`<repo>-pr`） |
| 並行上限 | 每個 scale set 各自設 `minRunners`、`maxRunners`，文件沒有提到跨 scale set 的上限 | 整池一個硬上限（預設 20），加上每個 repo 的上限（`perRepoMax`，預設 3） |
| job 的先後 | 文件沒有提到 scale set 之間的優先順序 | push 與 `workflow_dispatch` 的 job 先於 PR 的 job；PR 的 job 排隊超過 `maxWait`（15 分鐘）就先跑 |
| 容量依據 | 排隊中的 job | 排隊中的 job，名額上限每 30 秒依節點的記憶體與 CPU 使用率調整 |
| runner Pod | 用完即丟；`container:` 與 `services:` 的 job 要用 `dind`（privileged）或 `kubernetes` 模式 | 一個 Pod 只跑一個 job；非 root、沒有 capability、沒有 Kubernetes 憑證、只能連公網；**沒有 docker**，所以 `container:` 與 `services:` 的 job 留在 GitHub-hosted runner |
| GitHub 憑證 | GitHub App、classic PAT 或 fine-grained PAT，存在 Kubernetes Secret | 兩個 fine-grained PAT，在管理者的 Mac 上用 ansible-vault 加密，部署時經 SSH 送過去 |
| 監控 | controller 與 listener 輸出 Prometheus metrics，dashboard 與告警要自己做 | 每 5 分鐘一次的探測、存進 Loki 的 JSON 事件，以及跟著共用池一起部署的 Grafana dashboard 與告警規則 |
| 退回 GitHub-hosted | 不在 ARC 的範圍內 | 設定 repo 變數 `CI_SELF_HOSTED`，不用開 PR，也不用動叢集 |
| 支援與授權 | GitHub 支援最新版的 runner scale set；Apache-2.0 | 社群專案；MIT |

已經有 Kubernetes 叢集、需要 organization 或 enterprise 層級的 scale set、需要 docker 或 `container:`、`services:` 的 job，或要 GitHub Support 涵蓋的架構，就改用 ARC。ARC 這一欄依據 2026-12-20 的 GitHub 文件：[Actions Runner Controller](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller)、[Deploying runner scale sets](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/deploy-runner-scale-sets)、[Authenticating ARC to the GitHub API](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/authenticate-to-the-api) 與 [Support for ARC](https://docs.github.com/en/actions/concepts/runners/support-for-arc)。這個專案為什麼自己寫 listener，見 [`docs/adr/0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md`](docs/adr/0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md)。

## 功能

- **好幾個 repo 共用一個池。** 所有被服務的 repo 共用同一批名額。push 的 job 先於 PR 的 job，PR 也不會一直等下去，每個 repo 最多只能用到自己的上限。
- **容量跟著主機調整。** listener 每 30 秒從 kubelet 讀節點使用率，在最小值與硬上限之間調整名額上限。
- **一個 runner Pod 只跑一個 job。** runner Pod 以非 root 執行，沒有 capability、沒有 Kubernetes 憑證，只連得到公網，連不到叢集、主機與區網。admission policy 鎖住 listener 能建的 Pod 範本。
- **一個開關就能切換。** 被服務的 repo 改自己的 repo variable `CI_SELF_HOSTED`，就能在共用池與 GitHub-hosted runner 之間切換。退回 GitHub-hosted 不用開 PR，也不用動叢集。
- **主機不連 registry。** k3s、helm、chart 與映像都在 Mac 上打包並算好 checksum，每個 Pod 都用 `imagePullPolicy: Never`。
- **告警與 dashboard。** 探測每 5 分鐘確認每個 repo 的 job 還接得上 runner，剛跑過真實 job 的 repo 會略過。排隊時間、探測結果與名額都以 JSON 事件印到 stdout，Grafana 從 Loki 讀。
- **PAT 不進 repo。** 兩把 fine-grained PAT 用 ansible-vault 加密成一個只放在管理者 Mac 上的檔案。部署時在 Mac 上解密、經 SSH 送出，不會寫成主機上的檔案。

## 架構

![架構：在 Mac 打包、經 SSH 部署到主機上的 k3s；listener、runner Pod、探測都往外連 GitHub，Pod 的 log 經 Alloy 進 Loki，Grafana 查 Loki](docs/images/architecture.svg)

原始檔是 [`docs/images/architecture.excalidraw`](docs/images/architecture.excalidraw)。

叢集裡的連線都是往外發起，GitHub 不會連進叢集。共用池怎麼運作見 [`docs/concepts/architecture.zh-TW.md`](docs/concepts/architecture.zh-TW.md)，現況規格見 [`docs/spec/ci-runner.zh-TW.md`](docs/spec/ci-runner.zh-TW.md)。

## 需要什麼

**主機**：一台 amd64 或 arm64 的 Linux 機器，Mac 能經 SSH 連進去，有 `python3`、sudo、cgroup v2，能往外連 `api.github.com`。完整清單見 [`docs/spec/k3s-host.zh-TW.md`](docs/spec/k3s-host.zh-TW.md#主機要先有的東西)。

**被服務的 repo** 一定要是 private：public repo 的 fork 開 PR 就能在 runner Pod 裡執行任意程式碼。每個被服務的 repo 都要放 [`examples/consumer-workflows/`](examples/consumer-workflows/) 裡的 workflow 範本。

**GitHub 憑證**：兩把只涵蓋被服務 repo 的 fine-grained PAT，listener 與探測各一把。權限見 [`docs/spec/ci-runner.zh-TW.md`](docs/spec/ci-runner.zh-TW.md#pat-從哪裡來)。

**Mac 上的工具**：`make doctor` 會檢查，缺什麼就印出安裝指令，不會自己裝。

| 用途 | 工具 |
|---|---|
| 開發與 `make check` | git、uv、helm、shellcheck、Go、Node.js（rulesync 用 npx 跑）、docker 與 buildx |
| 打包與部署 | skopeo、python3、OrbStack（`local` 環境用） |

Ansible 由 `uvx` 跑 Makefile 釘住的版本，不用自己裝。完整清單（含 PAT 的權限與怎麼建）見 [`docs/getting-started/requirements.zh-TW.md`](docs/getting-started/requirements.zh-TW.md)。

## 支援的環境

| 環境 | 狀態 |
|---|---|
| Linux 主機、arm64、cgroup v2：`local` 環境，也就是 Mac 上的 OrbStack 機器，amd64 映像透過 Rosetta 執行 | 2026-12-18 從頭到尾驗證過：從零部署、job 跑在共用池、探測、dashboard 與告警、隔離自我檢查、移除。細節見[驗證到哪裡](docs/spec/ci-runner.zh-TW.md#驗證到哪裡) |
| Linux 主機、amd64、原生 | playbook 預設是 amd64，範例環境 `server` 也是照這種主機設定的，但還沒有部署過任何 amd64 主機 |
| `server`：原生 amd64 主機的範例環境，8 vCPU、16 GiB、100 GB 磁碟 | 有提供範例，還沒部署過。照[加一個環境](docs/operations/deploy.zh-TW.md#加一個環境)複製成自己主機的環境 |
| 有 AppArmor 的核心，例如較新的 Ubuntu | 還沒驗證：containerd 的預設 profile 可能讓 job 殺不掉自己的子程序（[#50](https://github.com/libterty/GH-Self-Runner/issues/50)） |
| 從 Linux 或 WSL2 部署，不用 Mac | 還沒驗證（[#49](https://github.com/libterty/GH-Self-Runner/issues/49)） |
| 被服務的 repo | 只能是 private repo，見「需要什麼」 |

新主機要準備什麼，見[加一個環境](docs/operations/deploy.zh-TW.md#加一個環境)。

## 接下來要做的

不寫日期，每一項都有對應的 issue。

- 在乾淨的原生 amd64 VM 上部署 `server` 範例（[#61](https://github.com/libterty/GH-Self-Runner/issues/61)）
- 從 Linux 或 WSL2 部署（[#49](https://github.com/libterty/GH-Self-Runner/issues/49)）
- 在有 AppArmor 的原生 amd64 主機上驗證 runner 的隔離，包含 seccomp（[#50](https://github.com/libterty/GH-Self-Runner/issues/50)）
- 新手在乾淨的 VM 上照著做得完的快速開始，時間實際量過（[#51](https://github.com/libterty/GH-Self-Runner/issues/51)）
- 跟 GitHub-hosted runner 比較的實測排隊時間與 job 執行時間（[#47](https://github.com/libterty/GH-Self-Runner/issues/47)）

## 快速開始

下面部署的是 `local` 環境。前提是 OrbStack 的 arm64 機器已經建好，`ssh <機器>@orb` 連得進去。含建機器與每一步預期輸出的完整步驟見 [`docs/getting-started/quick-start.zh-TW.md`](docs/getting-started/quick-start.zh-TW.md)。

```bash
cp inventories/local/hosts.example.yml inventories/local/hosts.yml
cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
make deploy-bundle                 # 在 Mac 上打包主機要的所有東西
make ci-pat-store FOR=both         # 把 listener 與探測的 PAT 加密存進 inventories/local/ci-runner.vault（存一次就好）
make deploy-site-check ENV=local   # dry-run
make deploy-site ENV=local         # preflight → k3s → 觀測元件 → 共用池，會問 vault 密碼
```

只重跑其中一段、全部移除見 [`docs/operations/deploy.zh-TW.md`](docs/operations/deploy.zh-TW.md)。共用池的日常操作（調並行數、升版、換 PAT、回退）見 [`docs/operations/runner-pool.zh-TW.md`](docs/operations/runner-pool.zh-TW.md)，症狀與修法見 [`docs/operations/troubleshooting.zh-TW.md`](docs/operations/troubleshooting.zh-TW.md)。

## 讓一個 repo 用共用池

被服務的 repo 要放的 workflow 範本（探測用的 `ci-probe.yml`、隔離自我檢查用的 `runner-selftest.yml`）與切換開關 `CI_SELF_HOSTED` 的用法在 [`examples/consumer-workflows/`](examples/consumer-workflows/)，完整步驟見 [`docs/getting-started/onboard-a-repository.zh-TW.md`](docs/getting-started/onboard-a-repository.zh-TW.md)。

## 開發

怎麼提問、回報問題、開 PR，見 [`CONTRIBUTING.zh-TW.md`](CONTRIBUTING.zh-TW.md)。

```bash
make install   # uv sync，並啟用 .githooks/ 的 pre-commit（文件治理）
make check     # 提交前的全部檢查
make help      # 所有指令
```

- `make check` 跑 ruff、pytest、hygiene-check、shellcheck、gofmt、go vet 與 go test、rulesync-check、docs-check、ansible-check。
- CI（`.github/workflows/ci.yml`）跑同一套檢查，一律在 GitHub-hosted 的 `ubuntu-latest`，不上共用池：這個 repo 是公開的，fork 來的 PR 不能碰到共用池。
- 只有 `main` 一條分支。功能分支從 `main` 開，以 squash merge 的 PR 回 `main`；發版就是在 `main` 打 tag（[`docs/contributing/release.zh-TW.md`](docs/contributing/release.zh-TW.md)）。
- commit message 用 Conventional Commits，英文、祈使句。
- 機密一律不進版控，加密過的也一樣。

## 文件

從 [`docs/README.zh-TW.md`](docs/README.zh-TW.md) 開始，那裡依要做的事找頁面。英文是正本，每一頁旁邊都有繁體中文翻譯（`*.zh-TW.md`）。

| 需要什麼 | 去哪找 |
|---|---|
| 需要準備什麼、第一次部署 | [`docs/getting-started/`](docs/getting-started/quick-start.zh-TW.md) |
| 網域詞彙，以及每個詞的中英文名稱 | [`docs/concepts/glossary.zh-TW.md`](docs/concepts/glossary.zh-TW.md) |
| 系統現在怎麼運作 | [`docs/spec/`](docs/spec/README.zh-TW.md) |
| 當時為什麼這樣做 | [`docs/adr/`](docs/adr/README.zh-TW.md) |
| 進行中的需求 | [`docs/prd/`](docs/prd/README.zh-TW.md) |
| 變數與預設值、機密 | [`docs/configuration/`](docs/configuration/inventory.zh-TW.md) |
| 部署、維運與故障排除 | [`docs/operations/`](docs/operations/README.zh-TW.md) |
| 開發、寫文件、發版與 issue | [`docs/contributing/`](docs/contributing/development.zh-TW.md) |
| 被服務 repo 的 workflow 範本 | [`examples/consumer-workflows/`](examples/consumer-workflows/) |
| 給 coding agent 的專案規則 | [`CLAUDE.md`](CLAUDE.md) 與 [`AGENTS.md`](AGENTS.md)，由 `.rulesync/` 產生 |

## 資安

資安問題不要開公開的 issue。私下回報的方式與涵蓋範圍見 [`SECURITY.md`](SECURITY.md)。

## 授權

[MIT](LICENSE)
