[English](./README.md) | **繁體中文**

# GH-Self-Runner

在一台 Linux 主機上跑的 GitHub Actions self-hosted runner 共用池。用 Ansible 從 Mac 經 SSH 在主機上裝好 k3s，把 listener、只接一個 job 的 runner Pod 與唯讀的排隊時間對帳部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s，主機不從 registry 拉映像。

listener 是這個 repo 自己寫的（`ci-scheduler/`），用 GitHub 官方的 `actions/scaleset` client 替每個被服務的 repo 註冊兩個 scale set（`<repo>-push`、`<repo>-pr`），依節點使用率與每個 repo 的上限分名額。每個 job 有自己的 runner Pod，跑完那一個 job 就刪掉。這個 repo 的 Python 只有測試與工具，沒有應用程式。

![Grafana 裡的 CI runner dashboard，涵蓋 3 小時：依事件類型與優先順序分的 job 排隊時間 p95 在 20 到 32 秒之間、一個 repo 的兩個 scale set 每 5 分鐘回報一次 poll_ok、這個 repo 佔用的名額在 0 與 1 之間變動而上限是 2，以及兩次 listener 啟動、沒有對帳缺口](docs/images/dashboard.png)

`local` 環境上 `CI runner` dashboard 的四個面板，時間是 2026-12-21 12:56 到 15:56（UTC+8）。repo 名稱換成了 `example/repo`。

## 什麼時候用這個，而不是 actions-runner-controller

[actions-runner-controller](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller)（ARC）是 GitHub [官方支援](https://docs.github.com/en/actions/concepts/runners/support-for-arc)在 Kubernetes 上跑 self-hosted runner 的做法。已經有 Kubernetes 叢集、要在 organization 或 enterprise 層級註冊 runner，或是 job 需要 docker（`container:` 或 `services:`）的話，用 ARC。

GH-Self-Runner 適合另一種情況：手邊有一台閒置的 Linux 機器、沒有 Kubernetes 叢集，想讓幾個 private repo 共用它。它會在那台機器上裝好 k3s，限制每個 repo 最多能佔幾個 runner，push 的 job 先於 PR 的 job，機器忙的時候自動少開幾個 runner。job 裡不能用 docker。

| | ARC | GH-Self-Runner |
|---|---|---|
| 要先有什麼 | 一座 Kubernetes 叢集，用 Helm 把 ARC 裝進去 | 一台能 SSH 進去的 Linux 機器，Ansible 會在上面裝 k3s |
| runner 能註冊在哪一層 | repo、organization 或 enterprise | 只有 repo |
| 好幾個 repo 共用一台機器 | 每個 scale set 各自設 `maxRunners` | 所有 repo 共用一個池，每個 repo 有上限，push 的 job 先於 PR 的 job |
| 需要 docker 的 job | 用 `dind` 模式（要 privileged 容器）或 `kubernetes` 模式支援 | 不支援，這類 job 留在 GitHub-hosted runner |

ARC 那一欄依據 [Deploying runner scale sets with ARC](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/deploy-runner-scale-sets)。這個專案為什麼自己寫 listener，見 [`docs/adr/0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md`](docs/adr/0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md)。

## 功能

- **好幾個 repo 共用一個池。** 所有被服務的 repo 共用同一批名額。push 的 job 先於 PR 的 job，PR 也不會一直等下去，每個 repo 最多只能用到自己的上限。
- **容量跟著主機調整。** listener 每 30 秒從 kubelet 讀節點使用率，在最小值與硬上限之間調整名額上限。
- **一個 runner Pod 只跑一個 job。** runner Pod 以非 root 執行，沒有 capability、沒有 Kubernetes 憑證，只連得到公網，連不到叢集、主機與區網。admission policy 鎖住 listener 能建的 Pod 範本。
- **一個開關就能切換。** 被服務的 repo 改自己的 repo variable `CI_SELF_HOSTED`，就能在共用池與 GitHub-hosted runner 之間切換。退回 GitHub-hosted 不用開 PR，也不用動叢集。
- **主機不連 registry。** k3s、helm、chart 與映像都在 Mac 上打包並算好 checksum，每個 Pod 都用 `imagePullPolicy: Never`。
- **告警與 dashboard。** 共用池不會在被服務的 repo 建立任何 run。健康告警看 listener 自己的事件（每個 scale set 是否都在 poll、指派的 job 有沒有開始、runner Pod 是否一直失敗），加上每 5 分鐘回報真實 job 排隊時間的唯讀對帳。這些都以 JSON 事件印到 stdout，Grafana 從 Loki 讀。
- **PAT 不進 repo。** 兩把 fine-grained PAT 用 ansible-vault 加密成一個只放在管理者 Mac 上的檔案。部署時在 Mac 上解密、經 SSH 送出，不會寫成主機上的檔案。

## 架構

![架構：在 Mac 打包、經 SSH 部署到主機上的 k3s；listener、runner Pod、對帳都往外連 GitHub，Pod 的 log 經 Alloy 進 Loki，Grafana 查 Loki](docs/images/architecture.svg)

原始檔是 [`docs/images/architecture.excalidraw`](docs/images/architecture.excalidraw)。

叢集裡的連線都是往外發起，GitHub 不會連進叢集。共用池怎麼運作見 [`docs/concepts/architecture.zh-TW.md`](docs/concepts/architecture.zh-TW.md)，現況規格見 [`docs/spec/ci-runner.zh-TW.md`](docs/spec/ci-runner.zh-TW.md)。

## 需要什麼

**主機**：一台 amd64 或 arm64 的 Linux 機器，Mac 能經 SSH 連進去，有 `python3`、sudo、cgroup v2，能往外連 `api.github.com`。完整清單見 [`docs/spec/k3s-host.zh-TW.md`](docs/spec/k3s-host.zh-TW.md#主機要先有的東西)。

**被服務的 repo** 一定要是 private：public repo 的 fork 開 PR 就能在 runner Pod 裡執行任意程式碼。每個被服務的 repo 都要照切換開關寫 `runs-on`，並放上 [`examples/consumer-workflows/`](examples/consumer-workflows/) 裡的自我檢查 workflow。

**GitHub 憑證**：兩把只涵蓋被服務 repo 的 fine-grained PAT，listener 與對帳各一把（對帳那把以 `probe` 的名字存放）。權限見 [`docs/spec/ci-runner.zh-TW.md`](docs/spec/ci-runner.zh-TW.md#pat-從哪裡來)。

**Mac 上的工具**：`make doctor` 會檢查，缺什麼就印出安裝指令，不會自己裝。

| 用途 | 工具 |
|---|---|
| 開發與 `make check` | git、uv、helm、shellcheck、Go、Node.js（rulesync 用 npx 跑）、docker 與 buildx |
| 打包與部署 | skopeo、python3、OrbStack（`local` 環境用） |

Ansible 由 `uvx` 跑 Makefile 釘住的版本，不用自己裝。完整清單（含 PAT 的權限與怎麼建）見 [`docs/getting-started/requirements.zh-TW.md`](docs/getting-started/requirements.zh-TW.md)。

## 支援的環境

| 環境 | 狀態 |
|---|---|
| Linux 主機、arm64、cgroup v2：`local` 環境，也就是 Mac 上的 OrbStack 機器，amd64 映像透過 Rosetta 執行 | 2026-12-18 從頭到尾驗證過：從零部署、job 跑在共用池、探測（v0.4.0 已拿掉）、dashboard 與告警、隔離自我檢查、移除。細節見[驗證到哪裡](docs/spec/ci-runner.zh-TW.md#驗證到哪裡) |
| Linux 主機、amd64、原生 | 每次相關改動，`compatibility.yml` 都會在 GitHub-hosted 的 `ubuntu-24.04` runner 上從零部署 k3s 與觀測元件，包括確認第二次部署沒有變更。2026-12-22 在一台原生 amd64 的 Ubuntu 26.04 主機上，只用 `deploy_runner.yml` 把共用池部署到既有的 k3s 叢集：job 跑在共用池上，隔離自我檢查 16 項全過，移除也正常（[細節](docs/spec/ci-runner.zh-TW.md#在原生-amd64-主機上驗證到的)）。在這種主機上用 `make deploy-site` 完整部署還沒驗證（[#61](https://github.com/libterty/GH-Self-Runner/issues/61)） |
| `server`：原生 amd64 主機的範例環境，8 vCPU、16 GiB、100 GB 磁碟 | 有提供範例，還沒部署過。照[加一個環境](docs/operations/deploy.zh-TW.md#加一個環境)複製成自己主機的環境 |
| 有 AppArmor 的核心，例如較新的 Ubuntu | 2026-12-22 在 Ubuntu 26.04 驗證過：runner Pod 用這個 repo 提供的 AppArmor 設定檔，隔離自我檢查全過（[runner Pod 的 AppArmor 設定檔](docs/spec/ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)）。其他版本（例如 Ubuntu 24.04）還沒試過（[#61](https://github.com/libterty/GH-Self-Runner/issues/61)） |
| 從 Linux 或 WSL2 部署，不用 Mac | 還沒驗證（[#49](https://github.com/libterty/GH-Self-Runner/issues/49)） |
| 被服務的 repo | 只能是 private repo，見「需要什麼」 |

新主機要準備什麼，見[加一個環境](docs/operations/deploy.zh-TW.md#加一個環境)。

## 接下來要做的

不寫日期，每一項都有對應的 issue。

- 在乾淨的原生 amd64 VM 上部署 `server` 範例，包括在 Ubuntu 24.04 的 AppArmor 下跑隔離自我檢查（[#61](https://github.com/libterty/GH-Self-Runner/issues/61)）
- 從 Linux 或 WSL2 部署（[#49](https://github.com/libterty/GH-Self-Runner/issues/49)）
- 新手在乾淨的 VM 上照著做得完的快速開始，時間實際量過（[#51](https://github.com/libterty/GH-Self-Runner/issues/51)）
- 跟 GitHub-hosted runner 比較的實測排隊時間與 job 執行時間（[#47](https://github.com/libterty/GH-Self-Runner/issues/47)）

## 快速開始

下面部署的是 `local` 環境。前提是 OrbStack 的 arm64 機器已經建好，`ssh <機器>@orb` 連得進去。含建機器與每一步預期輸出的完整步驟見 [`docs/getting-started/quick-start.zh-TW.md`](docs/getting-started/quick-start.zh-TW.md)。

```bash
cp inventories/local/hosts.example.yml inventories/local/hosts.yml
cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
make deploy-bundle                 # 在 Mac 上打包主機要的所有東西
make ci-pat-store FOR=both         # 把 listener 與探測（對帳）的 PAT 加密存進 inventories/local/ci-runner.vault（存一次就好）
make deploy-site-check ENV=local   # dry-run
make deploy-site ENV=local         # preflight → k3s → 觀測元件 → 共用池，會問 vault 密碼
```

只重跑其中一段、全部移除見 [`docs/operations/deploy.zh-TW.md`](docs/operations/deploy.zh-TW.md)。共用池的日常操作（調並行數、升版、換 PAT、回退）見 [`docs/operations/runner-pool.zh-TW.md`](docs/operations/runner-pool.zh-TW.md)，症狀與修法見 [`docs/operations/troubleshooting.zh-TW.md`](docs/operations/troubleshooting.zh-TW.md)。

## 讓一個 repo 用共用池

被服務的 repo 要放的 workflow 範本（隔離自我檢查用的 `runner-selftest.yml`）與切換開關 `CI_SELF_HOSTED` 的用法在 [`examples/consumer-workflows/`](examples/consumer-workflows/)，完整步驟見 [`docs/getting-started/onboard-a-repository.zh-TW.md`](docs/getting-started/onboard-a-repository.zh-TW.md)。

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
