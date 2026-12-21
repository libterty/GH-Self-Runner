[English](./README.md) | **繁體中文**

# 被服務的 repo 用的 workflow 範本

這裡的 workflow 不在這個 repo 執行，要複製到**被共用池服務的 repo**的 `.github/workflows/`。這個 repo 自己的 CI 一律跑在 `ubuntu-latest`，不上共用池。

| 檔案 | 做什麼 | 什麼時候跑 |
|---|---|---|
| `runner-selftest.yml` | 在 runner Pod 裡檢查隔離：非 root、不能提權、沒有 ServiceAccount token、沒有 docker socket、kill 得了自己的子程序、連不到叢集、主機與區網、DNS 只用公網 nameserver、連得到 GitHub | 每次部署或升版之後手動跑一次 |

把一個 repo 加進共用池的完整步驟見 [`../../docs/getting-started/onboard-a-repository.zh-TW.md`](../../docs/getting-started/onboard-a-repository.zh-TW.md)，自我檢查的輸入怎麼填見 [`../../docs/operations/runner-pool.zh-TW.md`](../../docs/operations/runner-pool.zh-TW.md#跑隔離的自我檢查)。

## 複製之後要改的地方

1. **scale set 名稱。** 範本與下面 `runs-on` 的範例用佔位 repo `example-repo`，寫的是 `example-repo-push` 與 `example-repo-pr`。換成 `<你的 repo 名稱>-push` 與 `<你的 repo 名稱>-pr`；名稱要跟 `github_runner_repos` 裡那一筆的 `name` 一致，這份清單設在 GH-Self-Runner 不進版控的 `inventories/<環境>/host_vars/<主機>.yml`。
2. 其他都不要改。

## 你的 repo 裡有 `ci-probe.yml` 的話

v0.4.0 以前的 GH-Self-Runner 每 5 分鐘在每個被服務的 repo 觸發一次 `.github/workflows/ci-probe.yml`。v0.4.0 起已經沒有東西會觸發或讀它，共用池也不會在你的 repo 建立任何 run。你那一份隨時可以刪掉，不刪也沒關係。

## 在 self-hosted 與 GitHub-hosted 之間切換

你的 CI 用 repo variable `CI_SELF_HOSTED` 選 runner。可能跑在共用池的 job，`runs-on` 都照這樣寫：

```yaml
jobs:
  test:
    runs-on: >-
      ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
      (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && 'example-repo-push' || 'example-repo-pr') }}
```


- `true`：`push`、`workflow_dispatch` 進 `<repo>-push`，其他事件進 `<repo>-pr`。
- 其他值或沒設：全部跑在 `ubuntu-latest`。

切換只改 repo variable，不用開 PR：

```bash
gh variable set CI_SELF_HOSTED --body true --repo <owner>/<repo>
```

共用池停機時改成 `false`，不要刪掉變數。

`runner-selftest.yml` 不看開關，固定跑在 `<repo>-push`。

## 你的 CI 要跑在共用池時的限制

可能跑在共用池的 job（`runs-on` 不是字面值 `ubuntu-latest` 的都算）要遵守下面幾條。GH-Self-Runner 的 `tests/test_ci_workflow.py` 用同一套規則檢查這支範本。

- 不引用任何 secret；repo 與 environment 層級都不要設 Actions secret。
- `permissions` 不給 `write`。
- 不用 `sudo`：runner Pod 是非 root、`allowPrivilegeEscalation: false`。
- 不部署、不跑真的 `ansible-playbook`。
- 不用 `pull_request_target`、`workflow_run`。
- runner Pod 裡沒有 docker：要 `docker run` 的 job 留在 `ubuntu-latest`。

repo 一定要是 **private**：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼，部署時查到 repo 是 public 就會停。

## 快取 key 可以讀 runner 映像

listener 把 runner 映像的名稱與 tag 寫進 runner Pod 的環境變數 `GH_SELF_RUNNER_IMAGE`。想在映像換版時讓快取失效，可以把它加進快取的 key；GitHub-hosted 上沒有這個變數，key 本來就會不同。
