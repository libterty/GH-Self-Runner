[English](./README.md) | **繁體中文**

# GH-Self-Runner

在一台 Linux 主機上跑的 GitHub Actions self-hosted runner 共用池。用 Ansible 從 Mac 經 SSH 在主機上裝好 k3s，把 listener、只接一個 job 的 runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s，主機不從 registry 拉映像。

listener 是這個 repo 自己寫的（`ci-scheduler/`），用 GitHub 官方的 `actions/scaleset` client 替每個被服務的 repo 註冊兩個 scale set（`<repo>-push`、`<repo>-pr`），依節點使用率與每個 repo 的上限分名額。每個 job 有自己的 runner Pod，跑完那一個 job 就刪掉。目前服務的 repo 只有 `libterty/floci-bedrock-cli-demo-ci`，部署的環境只有 `local`（Mac 上 OrbStack 的 arm64 機器），還沒有正式主機。這個 repo 的 Python 只有測試與工具，沒有應用程式。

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
