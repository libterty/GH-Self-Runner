# GH-Self-Runner

GitHub Actions 的 self-hosted runner 共用池。用 Ansible 從 Mac 經 SSH 在一台 Linux 主機上裝好 k3s，把 listener、runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s，主機不從 registry 拉映像。

listener 是自己寫的（`ci-scheduler/`），用 GitHub 官方的 `actions/scaleset` 替每個被服務的 repo 建兩個 scale set（`<repo>-push`、`<repo>-pr`），依主機的壓力與每個 repo 的上限分名額；每個 job 開一個只跑那一個 job 的 runner Pod，跑完就刪。目前服務的 repo 只有 `libterty/floci-bedrock-cli-demo-ci`，部署的環境只有 `local`（Mac 上 OrbStack 的 arm64 機器），正式主機還沒到。這個 repo 的 Python 只有測試與工具，沒有應用程式。

## 架構

```mermaid
flowchart LR
  subgraph Mac ["管理者的 Mac"]
    Bundle["make deploy-bundle<br>打包 k3s、helm、chart 與映像"]
    Vault["inventories/&lt;環境&gt;/ci-runner.vault<br>兩把 PAT (不進 repo)"]
    Ansible["make deploy-site ENV=local<br>Ansible 經 SSH"]
  end
  subgraph Host ["主機上的 k3s"]
    subgraph Mon ["namespace monitoring"]
      Alloy[Alloy]
      Loki[Loki]
      Grafana["Grafana<br>CI 的 dashboard 與告警"]
    end
    subgraph Pool ["namespace ci-runners"]
      Listener["listener<br>分名額、建立與刪除 runner Pod"]
      Runner["runner Pod<br>一個 job 一個 Pod"]
      Probe["探測<br>CronJob，每 5 分鐘"]
    end
  end
  GitHub["GitHub<br>被服務的 private repo<br>scale set &lt;repo&gt;-push、&lt;repo&gt;-pr"]
  Bundle --> Ansible
  Vault --> Ansible
  Ansible -->|"airgap 匯入映像、安裝"| Host
  Listener -->|建立、刪除| Runner
  Listener -->|往外連| GitHub
  Runner -->|"往外連：接 job"| GitHub
  Probe -->|"往外連：觸發 ci-probe.yml"| GitHub
  Pool -->|Pod 的 log| Alloy
  Alloy --> Loki
  Grafana -->|查詢| Loki
```

叢集裡的連線都是往外發起，GitHub 不會連進叢集。runner Pod 只能連公網，連不到叢集內的服務、主機與區網。架構的圖解見 [`docs/guide/guide-ci-runner-architecture.md`](docs/guide/guide-ci-runner-architecture.md)，現況規格見 [`docs/spec/ci-runner.md`](docs/spec/ci-runner.md)。

## 需要的工具

`make doctor` 會檢查下面這些工具，缺什麼就印出安裝指令，不會自己裝。

| 用途 | 工具 |
|---|---|
| 開發與 `make check` | git、uv、helm、shellcheck、Go、Node.js（rulesync 用 npx）、docker 與 buildx |
| 打包與部署 | skopeo、python3、OrbStack（本機環境 `local`） |

Ansible 由 `uvx` 跑 Makefile 釘住的版本，不用自己裝。

## 在本機部署

前提：OrbStack 的 arm64 機器已經建好，`ssh <機器>@orb` 連得進去。

```bash
cp inventories/local/hosts.example.yml inventories/local/hosts.yml
cp inventories/local/host_vars/gh-self-runner-local.example.yml inventories/local/host_vars/gh-self-runner-local.yml
make deploy-bundle                 # 在 Mac 打包 airgap 要用的東西
make ci-pat-store FOR=both         # 把 listener 與探測的 PAT 加密存進 inventories/local/ci-runner.vault（存一次就好）
make deploy-site-check ENV=local   # dry-run
make deploy-site ENV=local         # preflight → k3s → 觀測元件 → 共用池，會問 vault 密碼
```

每一步的預期輸出、只重跑其中一段、移除的步驟見 [`docs/runbook/runbook-deploy.md`](docs/runbook/runbook-deploy.md)；共用池的日常操作（調並行數、升版、換 token、回退）見 [`docs/runbook/runbook-ci-runner.md`](docs/runbook/runbook-ci-runner.md)。

## 讓一個 repo 用共用池

被服務的 repo 一定要是 private。要放進那個 repo 的 workflow 範本（探測用的 `ci-probe.yml`、隔離檢查用的 `runner-selftest.yml`）與切換開關 `CI_SELF_HOSTED` 的用法在 [`examples/consumer-workflows/`](examples/consumer-workflows/)，完整步驟見 [`docs/runbook/runbook-ci-runner-add-repo.md`](docs/runbook/runbook-ci-runner-add-repo.md)。

## 開發與檢查

```bash
make install   # uv sync，並啟用 .githooks/ 的 pre-commit（文件治理）
make check     # 提交前的全部檢查
make help      # 所有指令
```

- `make check` 跑 ruff、pytest、hygiene-check、shellcheck、Go 的 gofmt／vet／test、rulesync-check、docs-check、ansible-check。
- CI（`.github/workflows/ci.yml`）跑同一套檢查，一律在 GitHub-hosted 的 `ubuntu-latest`，不上共用池：這個 repo 會公開，fork 來的 PR 不能碰到共用池。
- 只用 `main` 一條分支：功能分支從 `main` 開，PR 回 `main`（squash merge），發版直接在 `main` 打 tag（[`docs/runbook/runbook-release.md`](docs/runbook/runbook-release.md)）。
- commit 用英文的 Conventional Commits，祈使句。
- 機密一律不進版控，加密過的也一樣。

## 文件地圖

| 需要什麼 | 去哪找 |
|---|---|
| 給 coding agent 的專案規則 | [`CLAUDE.md`](CLAUDE.md)（由 `.rulesync/rules/overview.md` 產生） |
| 網域詞彙 | [`CONTEXT.md`](CONTEXT.md) |
| 進行中的需求 | [`docs/PRD/`](docs/PRD/) |
| 系統現況規格 | [`docs/spec/`](docs/spec/) |
| 架構決策 | [`docs/adr/`](docs/adr/) |
| 操作步驟（部署、發版、stacked PR） | [`docs/runbook/`](docs/runbook/) |
| 部署本機環境與新主機、移除 | [`docs/runbook/runbook-deploy.md`](docs/runbook/runbook-deploy.md) |
| 共用池的部署、日常檢查、調並行數、升版、換 token、回退、移除、常見故障 | [`docs/runbook/runbook-ci-runner.md`](docs/runbook/runbook-ci-runner.md) |
| 把一個 repo 加進共用池或拿掉 | [`docs/runbook/runbook-ci-runner-add-repo.md`](docs/runbook/runbook-ci-runner-add-repo.md) |
| 共用池的架構圖解 | [`docs/guide/guide-ci-runner-architecture.md`](docs/guide/guide-ci-runner-architecture.md) |
| 開 issue 與標 label | [`docs/guide/guide-issues-and-labels.md`](docs/guide/guide-issues-and-labels.md) |
| 被服務 repo 的 workflow 範本 | [`examples/consumer-workflows/`](examples/consumer-workflows/) |
