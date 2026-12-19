[English](./README.md) | **繁體中文**

# 被服務的 repo 用的 workflow 範本

這裡的兩支 workflow 不在這個 repo 執行，要複製到**被共用池服務的 repo**（例如 `libterty/floci-bedrock-cli-demo-ci`）的 `.github/workflows/`。這個 repo 自己的 CI 一律跑在 `ubuntu-latest`，不上共用池。

| 檔案 | 做什麼 | 什麼時候跑 |
|---|---|---|
| `ci-probe.yml` | 讓共用池的探測量排隊時間：job 什麼都不做，只印出 `probe_id` | 探測的 CronJob 用 `workflow_dispatch` 觸發，不要手動跑 |
| `runner-selftest.yml` | 在 runner Pod 裡檢查隔離：非 root、不能提權、沒有 ServiceAccount token、沒有 docker socket、kill 得了自己的子程序、連不到叢集、主機與區網、DNS 只用公網 nameserver、連得到 GitHub | 每次部署或升版之後手動跑一次 |

把一個 repo 加進共用池的完整步驟見 [`../../docs/getting-started/onboard-a-repository.zh-TW.md`](../../docs/getting-started/onboard-a-repository.zh-TW.md)，自我檢查的輸入怎麼填見 [`../../docs/operations/runner-pool.zh-TW.md`](../../docs/operations/runner-pool.zh-TW.md#9-跑隔離的自我檢查)。

## 複製之後要改的地方

1. **scale set 名稱。** 範本以驗證 repo 為例，寫的是 `floci-bedrock-cli-demo-ci-push` 與 `floci-bedrock-cli-demo-ci-pr`。換成 `<你的 repo 名稱>-push` 與 `<你的 repo 名稱>-pr`；名稱要跟 `group_vars/all/github_runner.yml` 的 `github_runner_repos` 裡那一筆的 `name` 一致。
2. 其他都不要改。`ci-probe.yml` 的檔名、`run-name` 與 `probe_id` 輸入是跟探測之間的合約，改了探測會回 `dispatch_failed` 或找不到它的 run。

## 在 self-hosted 與 GitHub-hosted 之間切換

`ci-probe.yml` 與你自己的 CI 用同一個開關：repo variable `CI_SELF_HOSTED`。

- `true`：`push`、`workflow_dispatch` 進 `<repo>-push`，其他事件進 `<repo>-pr`。
- 其他值或沒設：全部跑在 `ubuntu-latest`。

切換只改 repo variable，不用開 PR：

```bash
gh variable set CI_SELF_HOSTED --body true --repo <owner>/<repo>
```

共用池停機時改成 `false`，不要刪掉變數。

`runner-selftest.yml` 不看開關，固定跑在 `<repo>-push`。

## 你的 CI 要跑在共用池時的限制

可能跑在共用池的 job（`runs-on` 不是字面值 `ubuntu-latest` 的都算）要遵守下面幾條。GH-Self-Runner 的 `tests/test_ci_workflow.py` 用同一套規則檢查這兩支範本。

- 不引用任何 secret；repo 與 environment 層級都不要設 Actions secret。
- `permissions` 不給 `write`。
- 不用 `sudo`：runner Pod 是非 root、`allowPrivilegeEscalation: false`。
- 不部署、不跑真的 `ansible-playbook`。
- 不用 `pull_request_target`、`workflow_run`。
- runner Pod 裡沒有 docker：要 `docker run` 的 job 留在 `ubuntu-latest`。

repo 一定要是 **private**：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼，部署時查到 repo 是 public 就會停。

## 快取 key 可以讀 runner 映像

listener 把 runner 映像的名稱與 tag 寫進 runner Pod 的環境變數 `GH_SELF_RUNNER_IMAGE`。想在映像換版時讓快取失效，可以把它加進快取的 key；GitHub-hosted 上沒有這個變數，key 本來就會不同。
