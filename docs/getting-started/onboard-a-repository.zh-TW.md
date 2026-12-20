[English](./onboard-a-repository.md) | **繁體中文**

# 把一個 repo 加進共用池

讓另一個 repo 的 CI 改跑在共用池，或把一個 repo 從共用池拿掉。給共用池的管理者看，會用到 `make`、`kubectl` 與 `gh`；改 repo variable、調 PAT 的 repo 範圍要那個 repo 的 admin。部署、PAT、日常檢查與常見故障見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)；共用池怎麼運作見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)；給被服務 repo 用的 workflow 範本在 [`../../examples/consumer-workflows/`](../../examples/consumer-workflows/README.zh-TW.md)。

**部署是要先取得同意的動作。** 目前部署過的環境只有 `local`（Mac 上 OrbStack 的機器）；正式主機到了之後，那台的部署規則另外定。

## 開始前

共用池的容量是所有 repo 合計，不是每個 repo 各自一份。加一個 repo 不用改 ResourceQuota，也不會多開 runner，只是多一個 repo 來分同樣的名額（`github_runner_max_runners`）。一個 repo 預設同時最多用 3 個名額（`perRepoMax`；`local` 只有 2 個名額，所以設成 2）；要不同的上限就在 `github_runner_listener_settings.repoMax` 加一筆 `owner/name`，見 [每個 repo 的上限](../spec/ci-runner.zh-TW.md#每個-repo-的上限)。listener 啟動時替新 repo 建兩個 scale set（`<repo>-push`、`<repo>-pr`），探測也會開始探它。

### 整體順序

加一個 repo 會動到新 repo、GitHub 的 PAT、Mac 上的 inventory 與部署。**順序不能換：到步驟 8 之前，CI 的行為都跟原本一樣。**

| 順序 | 在哪裡 | 做什麼 | 做完 CI 的行為 | 照哪一步 |
| --- | --- | --- | --- | --- |
| 1 | 新 repo | [前提檢查](#前提檢查)每一項都成立，每個 job 都看過 | 不變 | 開始前、1 |
| 2 | 新 repo 的 PR | `runs-on` 改成看 `CI_SELF_HOSTED`、加 `ci-probe.yml` 與 `runner-selftest.yml`、處理 sudo 與預裝工具 | 不變：`CI_SELF_HOSTED` 還沒設，全跑 `ubuntu-latest` | 2、3 |
| 3 | GitHub | listener 與探測的 PAT 涵蓋新 repo | 不變 | 4 |
| 4 | Mac | 在環境的 host_vars 檔（不進版控）的 `github_runner_repos` 加一筆；要改 `images/ci-runner/Dockerfile` 時才在這個 repo 開 PR | 不變 | 5 |
| 5 | Mac | `make deploy-runner ENV=<環境>`：listener 建新 repo 的兩個 scale set，探測開始探它，從 repo 清單產生的告警規則 `ci-runner-probe-failing` 也在這次一起更新 | 不變（`CI_SELF_HOSTED` 還沒設，探測的 job 也跑在 `ubuntu-latest`） | 6 |
| 6 | 新 repo | 跑自我檢查 | 不變 | 7 |
| 7 | 新 repo | `CI_SELF_HOSTED=true` | 搬過去的 job 跑在共用池 | 8 |

**順序 2 的 PR 一定要在順序 5 部署之前合併進新 repo 的預設分支。** 探測會 dispatch 每個 repo 的 `ci-probe.yml`，而 `workflow_dispatch` 只認預設分支上有的檔案；先部署的話，新 repo 每一輪探測都是 `dispatch_failed`，「Runner cannot pick up jobs」告警會一直 Firing。

出事時隨時可以[回退](#回退)，把 `CI_SELF_HOSTED` 改回 `false`，不用開 PR。

### 設好 repo 名稱

下面的指令都假設 Mac 上已經設好這兩個 shell 變數，之後每一段都能直接貼：

```bash
owner=<owner>   # 換成新 repo 的 owner
repo=<repo>     # 換成新 repo 的名稱
```

repo 名稱就是 scale set 名稱的前綴（`<repo>-push`、`<repo>-pr`）。它要跟 GitHub 上的 repo 名稱相同（小寫），長度 1 到 42 個字元，只能有小寫英數字與 `-`，頭尾不能是 `-`，也不能跟清單裡已有的重複；不符合時 `roles/github_runner/tasks/validate.yml` 會讓部署停下。

共用池目前服務的驗證 repo 就是照這份加進來的；它的 workflow 跟 [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.zh-TW.md) 的範本一樣，範本裡用佔位名稱 `example-repo`。

### 前提檢查

**每一項都要成立，有一項不成立就不要加。** 以下在 Mac 上查。

| 項目 | 怎麼確認 | 要看到 |
| --- | --- | --- |
| repo 是 private，不能 fork | `gh api repos/$owner/$repo --jq '{visibility, allow_forking}'` | `"visibility": "private"`、`"allow_forking": false` |
| 沒有分給這個 repo 的 Actions secret | `gh secret list -R $owner/$repo`；`gh api repos/$owner/$repo/environments --jq '.environments[].name'`；owner 是 organization 時再查 `gh api orgs/$owner/actions/secrets --jq '.secrets[] \| {name, visibility}'`（要 organization admin） | 前兩個沒有輸出；organization 層級沒有 `visibility` 是 `all`、`private` 或選了這個 repo 的 secret |
| 要搬的 job 只跑 CI | 讀 workflow，見[步驟 1](#步驟-1--確認每個-job-能不能搬) | 要搬的 job 都不用 `sudo`、docker、`services:`、secret、`write` 權限，也不部署 |
| 要搬的 job 是 Linux | 看 `runs-on` | 原本是 `ubuntu-*`。runner 是 Linux，`macos-*` 的 job 不能搬 |
| 預設分支 | `gh api repos/$owner/$repo --jq .default_branch` | `main`。不是的話在[步驟 5](#步驟-5--把-repo-加進清單) 那個 host_vars 檔的 `github_runner_probe_refs` 加一筆 `<repo>: <分支>` |
| 共用池撐得住 | 在 Grafana 的 CI dashboard 看現有 repo 尖峰時的排隊時間 | 已經常常排隊的話，多一個 repo 會更久；先跟管理者講好 |

repo 一定要是 private：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼。部署前 playbook 會不帶憑證查 GitHub API，查得到（public）就停，見[部署與註冊](../spec/ci-runner.zh-TW.md#部署與註冊)。

## 步驟 1 — 確認每個 job 能不能搬

先把要看的關鍵字找出來，再逐一讀那幾行的上下文：

```bash
gh api "repos/$owner/$repo/contents/.github/workflows/ci.yml" --jq .content | base64 -d \
  | grep -nE 'runs-on|sudo|docker|services:|secrets\.|permissions|write|pull_request_target|workflow_run|deploy'
```

`ci.yml` 以外的 workflow（例如 `release.yml`）一律不搬，`runs-on` 留 `ubuntu-latest`。

| 看到什麼 | 怎麼判斷 |
| --- | --- |
| `runs-on: macos-*` | 不能搬，留原樣 |
| 某一步 `sudo apt-get install ...` | job 可以搬，但那一步要照[步驟 2](#job-裡有-sudo-的步驟)處理 |
| job 名稱或指令有 `deploy` | 看它實際做什麼。只 render、lint、不連叢集就能搬；會連叢集或主機就不能搬 |
| `docker`、`services:` | 不能搬，`runs-on` 寫死 `ubuntu-latest`：runner Pod 裡沒有 docker |
| `secrets.`、`permissions` 有 `write` | 不能搬 |
| `pull_request_target`、`workflow_run` 觸發 | 這個 repo 不能加，先改掉觸發方式 |

**`grep` 只看得到 workflow 的字面內容。** `make` 目標與測試裡呼叫的外部指令要另外讀，見[步驟 2](#ubuntu-latest-預裝runner-映像沒有的工具)。

## 步驟 2 — runner 映像沒有的工具

runner 映像裡只有 `images/ci-runner/Dockerfile` 裝的工具（`git`、`make`、`python3`、`perl`、`libxml2-utils`、`jq`、shellcheck 0.11.0），加上官方 actions-runner 映像本身帶的。`ubuntu-latest` 預裝的大量工具這裡都沒有。

- 映像沒有 `sudo`，job 裡不能裝套件。
- 映像是所有 repo 共用的。
- 能用 setup action 解決的工具不要加進映像：映像加得越多越難升版。

### job 裡有 sudo 的步驟

例子：用 `sudo apt-get install libxml2-utils` 裝 `xmllint` 的 job。

1. 在這個 repo 把套件加進 `images/ci-runner/Dockerfile` 的 `apt-get install` 那一行，開 PR，在[步驟 6](#步驟-6--部署) 之前合併進 `main`。改了 Dockerfile，映像的 tag 就會變。
2. 在新 repo 的 workflow，那一步加條件，只在 GitHub-hosted 跑：

   ```yaml
   - if: vars.CI_SELF_HOSTED != 'true'
     run: sudo apt-get update && sudo apt-get install -y --no-install-recommends libxml2-utils
   ```

3. 部署時照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#部署或重新部署) 重新打包。之後新建的 runner Pod（所有 repo 都是）用新映像。

### ubuntu-latest 預裝、runner 映像沒有的工具

例子：測試要 `helm` render chart，`ubuntu-latest` 預裝 `helm`，所以 workflow 一直沒寫安裝步驟，也沒人發現它依賴 `helm`；切到共用池才在 runner 上找不到指令。

做法：在 job 裡加 setup action，釘 commit SHA，版本跟那個 repo 其他地方一致。

**切換前就要讀過測試會叫哪些外部指令**，不要等 CI 紅了才發現。

1. 在新 repo 的 clone 裡找出測試與程式呼叫的外部指令：

   ```bash
   git grep -nE 'subprocess|shutil\.which|check_output|check_call|os\.system' -- tests/ src/ scripts/
   ```

2. 再讀 `Makefile` 裡 CI 會跑的目標（`ci.yml` 的 `run: make ...`）各自呼叫哪些指令，逐一對照 `images/ci-runner/Dockerfile` 與官方映像有沒有。
3. 要實際確認，就在新 repo 開一支暫時的 PR，加一步 `command -v helm kubectl node uv docker xmllint || true`，切換後在共用池上跑一次看輸出。runner Pod 只在跑 job 時存在，沒有常駐的 Pod 可以 `exec` 進去查。
4. 沒印出來的就在 job 裡用 setup action 裝（`uv` 用 `astral-sh/setup-uv`、`node` 用 `actions/setup-node`），或照上一節加進映像。

## 步驟 3 — 改 workflow

在新 repo 開一支 PR。**合併不會改變 CI 的行為**：`CI_SELF_HOSTED` 沒設時全跑 `ubuntu-latest`。

1. 每個能搬的 job 的 `runs-on` 改成這樣（`<repo>` 換成新 repo 的名稱）：

   ```yaml
   runs-on: >-
     ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr') }}
   ```

   - `push` 與 `workflow_dispatch` 進 `<repo>-push`（先拿到名額），其他事件進 `<repo>-pr`。
   - **scale set 名稱拼錯時 job 會一直排隊，listener 不會報錯。** 兩種事件對應寫反時 job 照樣跑，只是優先級錯了。
   - `ci-ok` 這類彙總 job 也一起搬，不然共用池離線時它還在 GitHub-hosted 上等。
   - 不能搬的 job（macOS、docker、`release.yml`）不動。
2. 照[步驟 2](#步驟-2--runner-映像沒有的工具)處理 sudo 步驟與預裝工具。
3. 從 [`examples/consumer-workflows/`](../../examples/consumer-workflows/README.zh-TW.md) 複製兩支範本到新 repo 的 `.github/workflows/`，把佔位名稱 `example-repo` 換成新 repo 的名稱。在新 repo 的 clone 根目錄跑（`<GH-Self-Runner 的路徑>` 換成這個 repo 在你 Mac 上的路徑）：

   ```bash
   src=<GH-Self-Runner 的路徑>/examples/consumer-workflows
   for f in ci-probe.yml runner-selftest.yml; do
     sed "s/example-repo-push/$repo-push/; s/example-repo-pr/$repo-pr/" \
       "$src/$f" > ".github/workflows/$f"
   done
   grep -n "$repo-p" .github/workflows/ci-probe.yml .github/workflows/runner-selftest.yml
   ```

   `ci-probe.yml` 印出含 `'<repo>-push'` 與 `'<repo>-pr'` 的那一行，`runner-selftest.yml` 印出 `runs-on: <repo>-push`。探測靠下面三樣認出自己的 run，對不上會記 `id_mismatch`，也不會取消那個 run，所以除了 scale set 名稱都不要改：

   - 檔名是 `ci-probe.yml`。
   - 輸入叫 `probe_id`。
   - run-name 是 `ci-probe ${{ inputs.probe_id }}`。
4. 建議也在新 repo 加一支護欄測試，參考這個 repo 的 `tests/test_ci_workflow.py` 檢查範本的那一段：擋住可能跑在共用池的 job 帶 secret、`write` 權限、`sudo` 與危險的觸發事件，規則見 [workflow 的測試擋住什麼](../spec/ci-runner.zh-TW.md#workflow-的測試擋住什麼)。注意：它把 `run` 裡的 `deploy-` 當成部署擋下，新 repo 有 `make deploy-check` 這類只做 render 的目標時要調整規則。
5. 跑過那個 repo 的檢查後開 PR。PR 描述寫明「合併不改變 CI 行為」與合併後要做的事。合併進預設分支。

## 步驟 4 — 讓 PAT 涵蓋新 repo

listener 要在新 repo 建 scale set、讀排隊的 job，探測要在新 repo dispatch workflow，所以兩把 PAT 都要涵蓋它。兩把都是 fine-grained PAT：

| PAT | 權限 |
| --- | --- |
| listener | Administration：Read and write；Actions：Read-only |
| 探測 | Actions：Read and write；Metadata：Read-only |

1. 請建 PAT 的人到 **Settings → Developer settings → Personal access tokens → Fine-grained tokens**，兩把的 Repository access 都加上新 repo。那個帳號要是新 repo 的 admin（listener 要建 scale set）。
2. 新 repo 屬於 organization 時，那個 organization 可能要求核准 PAT 的存取；到 organization 的 **Settings → Personal access tokens** 看有沒有待核准的請求。個人帳號沒有這一步。
3. 只改了範圍、PAT 的值沒變時，`inventories/<環境>/ci-runner.vault` 不用動，listener 也不用重啟。換了新的 PAT 就照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#換-pat) 用 `make ci-pat-store` 重新存。

## 步驟 5 — 把 repo 加進清單

repo 清單不進版控：被服務的 repo 都是 private，名稱不放進這個 repo。清單是 Mac 上環境的 host_vars 檔 `inventories/<環境>/host_vars/<主機>.yml` 裡的 `github_runner_repos`（`local` 是 `inventories/local/host_vars/gh-self-runner-local.yml`，從 `gh-self-runner-local.example.yml` 複製）。`group_vars/all/github_runner.yml` 的預設值是空清單，清單是空的時候 `roles/github_runner/tasks/validate.yml` 會讓部署停下。

1. 在 Mac 上，在那個檔案的 `github_runner_repos` 加一筆：

   ```yaml
   github_runner_repos:
     - name: <現有的 repo>
       url: https://github.com/<owner>/<現有的 repo>
     - name: <repo>
       url: https://github.com/<owner>/<repo>
   ```

   沒有 Pod 數，quota 也不用改。預設分支不是 `main` 時，在同一個檔案的 `github_runner_probe_refs` 加一筆 `<repo>: <分支>`。
2. 告警不用另外改：`make deploy-runner` 會 render `roles/github_runner/templates/ci-runner-alerts.yaml.j2`，從 `github_runner_repos` 產生 `ci-runner-probe-failing` 補 0 的 series（每個 repo 一段 `or label_replace(vector(0), "repo", "<owner>/<repo>", "", "")`）。新 repo 完全沒有探測樣本時，告警就是靠這段才會觸發。
3. 只有要改 Dockerfile 時（[job 裡有 sudo 的步驟](#job-裡有-sudo-的步驟)）：從 `main` 開分支改好，跑 `make check`，開 PR、合併進 `main`。

## 步驟 6 — 部署

**下面三項都要先成立：**

- [步驟 3](#步驟-3--改-workflow) 的 PR 已經合併進新 repo 的預設分支。
- [步驟 5](#步驟-5--把-repo-加進清單) 的 host_vars 檔已經有新 repo；有改 Dockerfile 的話，那個 PR 已經合併進 `main`。
- 兩把 PAT 都已經涵蓋新 repo。

1. 在 Mac 上照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#部署或重新部署)（改過 Dockerfile 時先 `make deploy-bundle`）跑 dry-run：

   ```bash
   make deploy-runner-check ENV=local
   ```

   diff 要有：
   - ConfigMap `ci-listener-config` 的 `repos` 多了 `<owner>/<repo>`；
   - CronJob `ci-probe` 的 `PROBE_REPOS` 多了 `<owner>/<repo>@main`，`activeDeadlineSeconds` 多了一個 repo 的時間（`(github_runner_probe_timeout_minutes + 1) × 60` 秒）。

   停在 private 檢查代表新 repo 不是 private 或查不到。
2. 正式跑。**listener 與探測的 PAT 都要給：** 沒給探測的 PAT 時 playbook 跳過探測，CronJob 還是舊的 repo 清單。

   ```bash
   make deploy-runner ENV=local
   ```

   `inventories/local/ci-runner.vault` 存在時會問 vault 密碼，裡面要同時有 `listener` 與 `probe` 兩把（沒有加密檔時讀 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 或提示輸入）。結尾 `failed=0`。PAT 怎麼交給 playbook 見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#部署怎麼拿到-pat)。

   告警規則也在這一步更新：`make deploy-runner` 用[步驟 5](#步驟-5--把-repo-加進清單) 的 repo 清單 render `roles/github_runner/templates/ci-runner-alerts.yaml.j2`，結果放進 `monitoring` 的 ConfigMap，Grafana 的 sidecar 會收進去。不用另外跑 `make deploy-observability`。
3. 確認 listener 連上新 repo 的兩個 scale set（在 Mac 上用連得到叢集的 kubectl，或經 SSH 在主機上跑 `sudo k3s kubectl`）：

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   多了 `<repo>-push` 與 `<repo>-pr` 兩行。listener 起不來就看 [`../operations/troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#從症狀找章節)，最常見的是 PAT 在新 repo 沒有 Administration 寫入（`session_open_giving_up` 或建 scale set 失敗）。
4. 等下一輪探測（CronJob 每 5 分鐘跑一次，再加一輪本身的時間），照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#確認健康) 看：新 repo 有一筆 `probe_sample`，`result` 是 `success`。`dispatch_failed` 就回頭看[步驟 3](#步驟-3--改-workflow) 第 3 項。

   **這筆 `success` 只證明 `ci-probe.yml` dispatch 得到：** 這時 `CI_SELF_HOSTED` 還沒設，探測跑在 `ubuntu-latest`。共用池能不能替新 repo 接 job，要到[步驟 7](#步驟-7--跑自我檢查)才知道。

## 步驟 7 — 跑自我檢查

照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#跑隔離的自我檢查)，`-R` 換成 `$owner/$repo`。最後一行要是 `Checked <N> items, 0 failed`。**有任何一行是 `[FAIL]` 就不要切換，** 把整段輸出給管理者。

**`workflow_dispatch` 只認預設分支上有的 workflow 檔。** [步驟 3](#步驟-3--改-workflow) 的 PR 還沒合併時，`gh workflow run` 會說找不到這個 workflow。

## 步驟 8 — 切換

前提：[步驟 7](#步驟-7--跑自我檢查) 是 `0 failed`。以下在 Mac 上做。

1. 請那個 repo 的 admin 設 repo variable：

   ```bash
   gh variable set CI_SELF_HOSTED --body true -R "$owner/$repo"
   ```

2. 手動跑一次 CI：

   ```bash
   gh workflow run ci.yml -R "$owner/$repo" --ref main
   sleep 5
   run_id=$(gh run list -R "$owner/$repo" --workflow ci.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$owner/$repo" "$run_id"
   ```

   整個 run 是綠的。預設分支不是 `main` 時，`--ref` 換成那個分支。
3. 確認每個 job 跑在哪：

   ```bash
   gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.runner_name)"'
   ```

   | job | `runner_name` |
   | --- | --- |
   | 搬過去的 job，手動觸發（`workflow_dispatch`） | `<repo>-push-<5 碼>` |
   | 搬過去的 job，開 PR 時 | `<repo>-pr-<5 碼>` |
   | 沒搬的 job（例如用 docker 的 job） | `GitHub Actions <數字>` 這類名稱 |
   | 被 `if` 跳過的 job | 空的 |

### 搬過去的 job 失敗時

某個 job 在共用池上紅、在 GitHub-hosted 綠，多半是缺工具：看 log 找 `command not found`，先[回退](#回退)，再照[步驟 2](#步驟-2--runner-映像沒有的工具)補上。之前踩過的其他坑與修法整理在 [job 在 runner 上失敗](../operations/troubleshooting.zh-TW.md#job-在-runner-上失敗)，新 repo 切過去後 CI 失敗時先對照那張表。

## 回退

共用池出事、或切換後 CI 紅了，不用開 PR。在 Mac 上：

```bash
gh variable set CI_SELF_HOSTED --body false -R "$owner/$repo"
```

**改成 `false`，不要刪掉：** organization 層級若有同名的 variable，刪掉之後會改讀 organization 的值。還在排隊的 run 照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#回退到-github-hosted) 取消後重跑。新的 run 全部跑在 `ubuntu-latest`。

## 拿掉一個 repo

要拿掉最後一個 repo 時，改照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#全部移除)。

1. 先[回退](#回退)：`CI_SELF_HOSTED` 改成 `false`，取消還在排隊的 run。
2. 在 Mac 上從[步驟 5](#步驟-5--把-repo-加進清單) 那個 host_vars 檔的 `github_runner_repos` 拿掉那一筆（`github_runner_probe_refs` 有它的話一起拿掉）。告警不用改。新 repo 的 `runs-on`、`ci-probe.yml` 與 `runner-selftest.yml` 可以留著：`CI_SELF_HOSTED` 是 `false` 就用不到，探測也不再 dispatch 它。
3. 照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#部署或重新部署) 跑 `make deploy-runner-check ENV=local`（diff 是 `ci-listener-config` 的 `repos` 與 `ci-probe` 的 `PROBE_REPOS` 少了那個 repo），再帶著**兩把** PAT 跑 `make deploy-runner ENV=local`，結尾 `failed=0`。告警規則會重新產生、不含拿掉的 repo，跟著這次部署一起更新。
4. 確認：

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   沒有 `<repo>-push` 與 `<repo>-pr`。
5. 刪掉 GitHub 上那個 repo 的兩個 scale set：請 repo admin 到那個 repo 的 **Settings → Actions → Runners**，刪掉 `<repo>-push` 與 `<repo>-pr`（這個畫面在這個 repo 還沒實際操作過，以 GitHub 實際的按鈕為準）。listener 從不刪 scale set；沒刪的不會收 job，只是留在清單上。
6. 兩把 fine-grained PAT 的 Repository access 拿掉那個 repo。

## 遇到這些情況請停止操作

- [前提檢查](#前提檢查)有任一項不成立，或有人要讓共用池上的 job 用 secret、`write` 權限、docker 或跑部署。
- 有人要把共用池服務的 repo 改成 public。先照[拿掉一個 repo](#拿掉一個-repo)拿掉，再改。部署時的 private 檢查只在跑 `make deploy-runner` 那一刻有效。
- 自我檢查有任何一項 `[FAIL]`，卻有人要把 `CI_SELF_HOSTED` 設成 `true`。
- 有人為了加 repo 要求調高 `github_runner_max_runners` 或 quota，卻沒看過主機的資源，或管理者還沒同意。
- 新 repo 的 scale set 名稱跟既有的撞名，或 GitHub 上出現不認得的 scale set 或 runner。
- PAT 被貼到聊天室、issue 或其他會留存的地方。照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md#換-pat) 處理。

停下來後把指令、完整輸出與 `git log --oneline -1` 給管理者。
