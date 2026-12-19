# 把一個 repo 加進 CI runner 共用池操作手冊

適用對象：要讓另一個 repo 的 CI 跑在共用池上，或把一個 repo 拿掉的管理者。會用 `make`、`kubectl` 與 `gh`；改 repo variable、調 PAT 的 repo 範圍要那個 repo 的 admin。

什麼時候看：有人想讓某個 repo 的 CI 改跑在共用池、新 repo 切換後 CI 紅了，或要把一個 repo 從共用池拿掉時。

讀完能做什麼：判斷一個 repo 能不能加；照順序改好兩個 repo、PAT 與部署；跑自我檢查、切換，出事時回退；把一個 repo 拿掉。

部署、PAT、日常檢查與常見故障見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)；規格見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。給被服務的 repo 用的 workflow 範本在 [`../../examples/consumer-workflows/`](../../examples/consumer-workflows/)。

**部署是要先取得同意的動作。** 目前只有 `local` 環境（Mac 上 OrbStack 的機器）；正式主機到了之後，那台的部署規則另外定。

---

## 1. 這件事做什麼

共用池的容量是所有 repo 合計，不是每個 repo 各自：加一個 repo 不用改 ResourceQuota，也不會多開 runner，只是多一個 repo 來分同樣的名額（`github_runner_max_runners`）。新的 repo 預設同時最多用 3 個（`perRepoMax`），要不同的上限就在 `github_runner_listener_settings.repoMax` 加一筆 `owner/name`，規格見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈每個 repo 的上限〉。listener 啟動時替新 repo 建兩個 scale set（`<repo>-push`、`<repo>-pr`），探測也會開始探它。

### 整體順序

加一個 repo 會動到兩個 repo、GitHub 的 PAT 與部署。**順序不能換**，直到第 7 步之前，CI 的行為都不變：

| 順序 | 在哪裡 | 做什麼 | 做完 CI 的行為 | 照哪一節 |
| --- | --- | --- | --- | --- |
| 1 | 新 repo | 確認〈前提檢查〉每一項都成立 | 不變 | 2 |
| 2 | 新 repo 的 PR | `runs-on` 改成看 `CI_SELF_HOSTED`、加 `ci-probe.yml` 與 `runner-selftest.yml`、處理 sudo 與預裝工具 | 不變：`CI_SELF_HOSTED` 還沒設，全跑 `ubuntu-latest` | 3、4 |
| 3 | GitHub | listener 與探測的 PAT 涵蓋新 repo | 不變 | 5 |
| 4 | 這個 repo 的 PR | `github_runner_repos` 加一筆、告警的 repo 清單加一筆；需要時改 `images/ci-runner/Dockerfile` | 不變 | 6 |
| 5 | Mac | `make deploy-runner ENV=<環境>`，listener 建新 repo 的兩個 scale set，探測開始探它；告警規則（`ci-runner-probe-failing` 的 repo 清單）跟著 `make deploy-runner` 一起更新 | 不變（`CI_SELF_HOSTED` 還沒設，探測的 job 也跑在 `ubuntu-latest`） | 7 |
| 6 | 新 repo | 跑自我檢查 | 不變 | 8 |
| 7 | 新 repo | `CI_SELF_HOSTED=true` | 搬過去的 job 跑在共用池 | 9 |

**第 2 步的 PR 一定要在第 5 步之前合併進新 repo 的預設分支。** 探測照 repo 清單 dispatch 每個 repo 的 `ci-probe.yml`，`workflow_dispatch` 只認預設分支上有的檔案；先部署的話新 repo 的探測每一輪都是 `dispatch_failed`，「Runner cannot pick up jobs」告警會一直 Firing。

出事時隨時可以照〈回退〉把 `CI_SELF_HOSTED` 改回 `false`，不用開 PR。

### 開始前

下面的指令都在 Mac 上先設好新 repo 的 owner 與名稱，之後整段複製就能用：

```bash
owner=<owner>   # 換成新 repo 的 owner
repo=<repo>     # 換成新 repo 的名稱
```

repo 名稱就是 scale set 名稱的前綴（`<repo>-push`、`<repo>-pr`），要是小寫英數字與 `-`，跟 GitHub 上的 repo 名稱相同，而且不能跟清單裡已有的重複。scale set 名稱最長 57 字元。

目前清單裡的驗證 repo `libterty/floci-bedrock-cli-demo-ci` 就是照這份加進來的，可以拿它的 workflow 當例子。

---

## 2. 前提檢查

**每一項都要成立，不成立就不要加。** 以下在 Mac 上查。

| 項目 | 怎麼確認 | 要看到 |
| --- | --- | --- |
| repo 是 private，不能 fork | `gh api repos/$owner/$repo --jq '{visibility, allow_forking}'` | `"visibility": "private"`、`"allow_forking": false` |
| 沒有分給這個 repo 的 Actions secret | `gh secret list -R $owner/$repo`；`gh api repos/$owner/$repo/environments --jq '.environments[].name'`；owner 是 organization 時再查 `gh api orgs/$owner/actions/secrets --jq '.secrets[] \| {name, visibility}'`（要 organization admin） | 前兩個沒有輸出；organization 層級沒有 `visibility` 是 `all`、`private` 或選了這個 repo 的 secret |
| 要搬的 job 只跑 CI | 讀 workflow，見下面 | 每個要搬的 job 都不用 `sudo`、docker、`services:`、secret、`write` 權限，也不部署 |
| 要搬的 job 是 Linux | 看 `runs-on` | 原本是 `ubuntu-*`。runner 是 Linux，`macos-*` 的 job 不能搬 |
| 預設分支 | `gh api repos/$owner/$repo --jq .default_branch` | `main`。不是的話在 `group_vars/all/github_runner.yml` 的 `github_runner_probe_refs` 加一筆 `<repo>: <分支>` |
| 共用池撐得住 | 在 Grafana 的 CI dashboard 看現有 repo 尖峰時的排隊時間 | 已經常常排隊的話，多一個 repo 會更久；先跟管理者講好 |

repo 一定要是 private：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼。部署前 playbook 會不帶憑證查 GitHub API，查得到（public）就停，規格見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈部署與註冊〉。

### 讀 workflow 判斷每個 job 能不能搬

先把要看的關鍵字找出來，再逐一讀那幾行的上下文：

```bash
gh api "repos/$owner/$repo/contents/.github/workflows/ci.yml" --jq .content | base64 -d \
  | grep -nE 'runs-on|sudo|docker|services:|secrets\.|permissions|write|pull_request_target|workflow_run|deploy'
```

ci.yml 以外的 workflow（例如 `release.yml`）一律不搬，`runs-on` 留 `ubuntu-latest`。

| 看到什麼 | 怎麼判斷 |
| --- | --- |
| `runs-on: macos-*` | 不能搬，留原樣 |
| 某一步 `sudo apt-get install ...` | job 可以搬，但那一步要照〈job 裡有 sudo 的步驟〉處理 |
| job 名稱或指令有 `deploy` | 看它實際做什麼。只 render、lint、不連叢集就能搬；會連叢集或主機就不能搬 |
| `docker`、`services:` | 不能搬，`runs-on` 寫死 `ubuntu-latest`：runner Pod 裡沒有 docker |
| `secrets.`、`permissions` 有 `write` | 不能搬 |
| `pull_request_target`、`workflow_run` 觸發 | 這個 repo 不能加，先改掉觸發方式 |

**`grep` 只看得到 workflow 的字面內容。** `make` 目標與測試裡呼叫的外部指令要另外讀，見〈ubuntu-latest 預裝、runner 映像沒有的工具〉。

---

## 3. 處理 runner 映像沒有的工具

runner 映像裡的工具只有 `images/ci-runner/Dockerfile` 裝的（`git`、`make`、`python3`、`perl`、`libxml2-utils`、`jq`、shellcheck 0.11.0）加上官方 actions-runner 映像本身帶的。`ubuntu-latest` 預裝的大量工具這裡都沒有。

- 映像沒有 `sudo`，job 裡不能裝套件。
- 映像是所有 repo 共用的。
- 能用 setup action 解決的工具不要加進映像：映像加得越多越難升版。

### job 裡有 sudo 的步驟

例子：用 `sudo apt-get install libxml2-utils` 裝 `xmllint` 的 job。

1. 在這個 repo 把套件加進 `images/ci-runner/Dockerfile` 的 `apt-get install` 那一行，跟 repo 清單放同一支 PR。改了 Dockerfile，映像的 tag 就會變。
2. 在新 repo 的 workflow，那一步加條件，只在 GitHub-hosted 跑：

   ```yaml
   - if: vars.CI_SELF_HOSTED != 'true'
     run: sudo apt-get update && sudo apt-get install -y --no-install-recommends libxml2-utils
   ```

3. 部署時照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈部署或重新部署〉重新打包。之後新建的 runner Pod（所有 repo 都是）用新映像。

### ubuntu-latest 預裝、runner 映像沒有的工具

例子：測試要 `helm` render chart，`ubuntu-latest` 預裝 `helm`，所以 workflow 一直沒寫安裝步驟，也沒人發現它依賴 `helm`；切到共用池才在 runner 上找不到指令。

做法：在 job 裡加 setup action，釘 commit SHA，版本跟 repo 其他地方一致。

**切換前一定要讀過測試會叫哪些外部指令**，不要等切換後 CI 紅了才發現。

1. 在新 repo 的 clone 裡找出測試與程式呼叫的外部指令：

   ```bash
   git grep -nE 'subprocess|shutil\.which|check_output|check_call|os\.system' -- tests/ src/ scripts/
   ```

2. 再讀 `Makefile` 裡 CI 會跑的目標（`ci.yml` 的 `run: make ...`）各自呼叫哪些指令，逐一對照 `images/ci-runner/Dockerfile` 與官方映像有沒有。
3. 要實際確認，就在新 repo 開一支暫時的 PR，加一步 `command -v helm kubectl node uv docker xmllint || true`，切換後在 runner 上跑一次看輸出。共用池的 runner Pod 只在跑 job 時存在，沒有常駐的 Pod 可以 `exec` 進去查。
4. 沒印出來的就要在 job 裡用 setup action 裝（`uv` 用 `astral-sh/setup-uv`、`node` 用 `actions/setup-node`），或照上一節加進映像。

---

## 4. 改新 repo 的 workflow

在新 repo 開一支 PR。**合併不改變 CI 行為**：`CI_SELF_HOSTED` 沒設時全跑 `ubuntu-latest`。

1. 每個能搬的 job 的 `runs-on` 改成（`<repo>` 換成新 repo 的名稱）：

   ```yaml
   runs-on: >-
     ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr') }}
   ```

   - `push` 與 `workflow_dispatch` 進 `<repo>-push`（先拿到名額），其他事件進 `<repo>-pr`。
   - **scale set 名稱拼錯時 job 會一直排隊，listener 不會報錯**；事件對應寫反時 job 照樣跑，只是優先級錯了。
   - `ci-ok` 這類彙總 job 也一起搬，不然 runner 離線時它還在 GitHub-hosted 上等。
   - 不能搬的 job（macOS、docker、`release.yml`）不動。
2. 照〈處理 runner 映像沒有的工具〉處理 sudo 步驟與預裝工具。
3. 從這個 repo 的 [`examples/consumer-workflows/`](../../examples/consumer-workflows/) 複製兩支範本到新 repo 的 `.github/workflows/`，把範本裡的驗證 repo 名稱換成新 repo 的。在新 repo 的 clone 根目錄跑（`<GH-Self-Runner 的路徑>` 換成這個 repo 在你 Mac 上的路徑）：

   ```bash
   src=<GH-Self-Runner 的路徑>/examples/consumer-workflows
   for f in ci-probe.yml runner-selftest.yml; do
     sed "s/floci-bedrock-cli-demo-ci-push/$repo-push/; s/floci-bedrock-cli-demo-ci-pr/$repo-pr/" \
       "$src/$f" > ".github/workflows/$f"
   done
   grep -n "$repo-p" .github/workflows/ci-probe.yml .github/workflows/runner-selftest.yml
   ```

   `ci-probe.yml` 印出含 `'<repo>-push'` 與 `'<repo>-pr'` 的那一行，`runner-selftest.yml` 印出 `runs-on: <repo>-push`。用法與要換掉的地方見範本旁的 [`README.md`](../../examples/consumer-workflows/README.md)。探測程式靠下面三樣認出自己的 run，對不上會記 `id_mismatch`，也不會取消它，所以除了 scale set 名稱都不要改：

   - 檔名是 `ci-probe.yml`。
   - 輸入叫 `probe_id`。
   - run-name 是 `ci-probe ${{ inputs.probe_id }}`。
4. 建議也在新 repo 加一支護欄測試，參考這個 repo 的 `tests/test_ci_workflow.py` 檢查範本的那一段：擋住可能跑在 self-hosted 的 job 帶 secret、`write` 權限、`sudo` 與危險的觸發事件，規則見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈workflow 的測試擋住什麼〉。注意：它把 `run` 裡的 `deploy-` 當成部署擋下，新 repo 有 `make deploy-check` 這類只做 render 的目標時要調整規則。
5. 那個 repo 的檢查跑過，開 PR。PR 描述寫明「合併不改變 CI 行為」與合併後要做的事。合併進預設分支。

---

## 5. 讓 PAT 涵蓋新 repo

listener 要在新 repo 建 scale set、查排隊，探測要在新 repo dispatch，兩把 PAT 都要涵蓋它。兩把都是 fine-grained PAT：

| PAT | 權限 |
| --- | --- |
| listener | Administration 寫入、Actions 讀取 |
| 探測 | Actions 寫入、Metadata 讀取 |

1. 請建 PAT 的人到 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens**，兩把的 Repository access 都加上新 repo。建 PAT 的帳號要是新 repo 的 admin（listener 要能建 scale set）。
2. 新 repo 的 owner 是 organization 時，那個 organization 可能要求核准 PAT 的存取；到 organization 的 **Settings → Personal access tokens** 看有沒有待核准的請求。owner 是個人帳號時沒有這一步。
3. 只改了範圍、PAT 的值沒變時，`inventories/<環境>/ci-runner.vault` 不用動，也不用重啟 listener。換了新的 PAT 就照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈換 token〉用 `make ci-pat-store` 重新存。

---

## 6. 改這個 repo 的 repo 清單

1. 在 Mac 上從 `main` 開分支，改 `group_vars/all/github_runner.yml`，在 `github_runner_repos` 加一筆：

   ```yaml
     - name: <repo>
       url: https://github.com/<owner>/<repo>
   ```

   沒有 Pod 數，也不用改 quota。預設分支不是 `main` 時，一起在 `github_runner_probe_refs` 加一筆。
2. 改 `roles/github_runner/files/ci-runner-alerts.yaml` 的 `ci-runner-probe-failing`：查詢最後每個 repo 各有一段 `or label_replace(vector(0), "repo", "<owner>/<repo>", "", "")`，加上新 repo 的那一段。少了這段，新 repo 完全沒有探測樣本時不會觸發告警；`tests/test_ci_runner_alerts.py` 會比對兩邊的 repo 清單。
3. 需要的話一起改 Dockerfile（〈job 裡有 sudo 的步驟〉）。
4. `make check`，開 PR、合併進 `main`。

---

## 7. 部署

**前提，三項都要成立：**

- 〈改新 repo 的 workflow〉的 PR 已經合併進新 repo 的預設分支。
- 〈改這個 repo 的 repo 清單〉的 PR 已經合併進 `main`。
- 兩把 PAT 都已經涵蓋新 repo。

1. 照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈部署或重新部署〉在 Mac 上（改過 Dockerfile 時先 `make deploy-bundle`）跑 dry-run：

   ```bash
   make deploy-runner-check ENV=local
   ```

   diff 要有：
   - ConfigMap `ci-listener-config` 的 `repos` 多了 `<owner>/<repo>`；
   - CronJob `ci-probe` 的 `PROBE_REPOS` 多了 `<owner>/<repo>@main`，`activeDeadlineSeconds` 多了一個 repo 的時間（`(github_runner_probe_timeout_minutes + 1) × 60` 秒）。

   停在 private 檢查代表新 repo 不是 private 或查不到。
2. 正式跑，**listener 與探測的 PAT 都要給**：沒給探測的 PAT 時 playbook 跳過探測，CronJob 還是舊的 repo 清單。

   ```bash
   make deploy-runner ENV=local
   ```

   `inventories/local/ci-runner.vault` 存在時會問 vault 密碼，裡面要同時有 `listener` 與 `probe` 兩把（沒有加密檔時讀 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 或提示輸入）。結尾 `failed=0`。PAT 怎麼交給 playbook 見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈部署或重新部署〉。

   告警規則也在這一步更新：`ci-runner-probe-failing` 的 repo 清單（〈改這個 repo 的 repo 清單〉第 2 步改的）在 `roles/github_runner/files/ci-runner-alerts.yaml`，`make deploy-runner` 把它放進 `monitoring` 的 ConfigMap，Grafana 的 sidecar 收進去。不用另外跑 `make deploy-observability`。
3. 確認 listener 連上新 repo 的兩個 scale set（在 Mac 上，用連得到叢集的 kubectl，或經 SSH 在主機上跑 `sudo k3s kubectl`）：

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   多了 `<repo>-push` 與 `<repo>-pr` 兩行。listener 起不來就看 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md) 的常見故障，最常見的是 PAT 在新 repo 沒有 Administration 寫入（`session_open_giving_up` 或建 scale set 失敗）。
4. 等下一輪探測（最多 5 分鐘再加一輪的時間），照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈確認健康〉看，新 repo 有一筆 `probe_sample` 是 `success`。`dispatch_failed` 就回頭看〈改新 repo 的 workflow〉第 3 步。

   **這筆 `success` 只證明 `ci-probe.yml` dispatch 得到**：這時 `CI_SELF_HOSTED` 還沒設，探測跑在 `ubuntu-latest`。共用池能不能替新 repo 接 job，要到〈跑自我檢查〉才知道。

---

## 8. 跑自我檢查

照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈跑隔離的自我檢查〉，`-R` 換成 `$owner/$repo`。最後一行要是 `0 failed`。**有任何 `[FAIL]` 就不要切換**，把整段輸出給管理者。

**`workflow_dispatch` 只認預設分支上有的 workflow 檔。** 〈改新 repo 的 workflow〉的 PR 還沒合併時 `gh workflow run` 會說找不到這個 workflow。

---

## 9. 切換

前提：〈跑自我檢查〉`0 failed`。以下在 Mac 上做。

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

   整個 run 是綠的。預設分支不是 `main` 時 `--ref` 換成那個分支。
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

### 之前踩到、已經修好的坑

某個 job 在 runner 上紅、在 GitHub-hosted 綠，多半是缺工具：看 log 找 `command not found`，先〈回退〉，再照〈處理 runner 映像沒有的工具〉補上。新 repo 的 CI 切過去後失敗，先對照這張表：

| 症狀 | 原因 | 修在哪 |
| --- | --- | --- |
| 測試 kill 子程序時 `PermissionError: [Errno 13]`，或取消、逾時的測試等滿時間才失敗 | Ubuntu 26.04 的容器 AppArmor 標籤是疊加的（`cri-containerd.apparmor.d//&unconfined`），containerd 預設設定檔不准容器內互送信號 | 只發生在核心有 AppArmor 的主機：runner Pod 不設 AppArmor，containerd 照樣套它的預設設定檔。`local` 的 OrbStack 機器沒有 AppArmor，不會遇到；新主機要先跑自我檢查的「kill 得了自己的子程序」，不過就回頭處理 Pod 的 AppArmor 設定（見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈runner Pod 的隔離〉） |
| shellcheck 印出 `commitBuffer: invalid argument (invalid character)` 後失敗 | Pod 沒有 UTF-8 語系，shellcheck 印中文訊息時當掉 | runner 容器設 `LANG`、`LC_ALL` 為 `C.UTF-8` |
| shellcheck 在 runner 上回報 ubuntu-latest 沒報的警告（例如 SC2015） | 版本不同 | 映像用官方 release 的 0.11.0。ubuntu-latest 升 shellcheck 時要跟著改 `images/ci-runner/Dockerfile` |
| 某個 job 在 ubuntu-latest 綠、在 runner 上找不到指令 | ubuntu-latest 預裝了那個工具，runner 映像沒有 | 在 job 加 setup action，或照〈處理 runner 映像沒有的工具〉加進映像 |
| job 裡的 `sudo apt-get install` 失敗 | runner 沒有 sudo | 工具加進映像，那一步加 `if: vars.CI_SELF_HOSTED != 'true'` |

---

## 10. 回退

runner 出事、或切換後 CI 紅了，不用開 PR。在 Mac 上：

```bash
gh variable set CI_SELF_HOSTED --body false -R "$owner/$repo"
```

**改成 `false`，不要刪掉**：organization 層級若有同名的 variable，刪掉之後會改讀 organization 的值。還在排隊的 run 照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈回退到 GitHub-hosted〉取消後重跑。新的 run 全部跑在 `ubuntu-latest`。

---

## 11. 拿掉一個 repo

要拿掉最後一個 repo，改照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈全部移除〉。

1. 先〈回退〉：`CI_SELF_HOSTED` 改成 `false`，取消還在排隊的 run。
2. 在 Mac 上從 `github_runner_repos` 拿掉那一筆（`github_runner_probe_refs` 有它的話一起拿掉），`ci-runner-probe-failing` 告警裡那個 repo 的 `label_replace` 那一段也拿掉，`make check`，開 PR、合併進 `main`。新 repo 的 `runs-on`、`ci-probe.yml` 與 `runner-selftest.yml` 可以留著：`CI_SELF_HOSTED` 是 `false` 就不會用到，探測也不再 dispatch 它。
3. 照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈部署或重新部署〉跑 `make deploy-runner-check ENV=local`（diff 是 `ci-listener-config` 的 `repos` 與 `ci-probe` 的 `PROBE_REPOS` 少了那個 repo），再帶著**兩把** PAT 跑 `make deploy-runner ENV=local`，結尾 `failed=0`。告警規則（第 2 步拿掉 `label_replace` 那段）跟著這次部署一起更新；沒合併第 2 步的改動就部署的話，拿掉的 repo 沒有探測樣本，`ci-runner-probe-failing` 會一直觸發。
4. 確認：

   ```bash
   kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   沒有 `<repo>-push` 與 `<repo>-pr`。
5. 刪 GitHub 上那個 repo 的兩個 scale set：請 repo admin 到那個 repo 的 **Settings → Actions → Runners**，刪掉 `<repo>-push` 與 `<repo>-pr`（這個畫面在這個 repo 還沒實測，以 GitHub 實際的按鈕為準）。listener 從不刪 scale set；沒刪的不會收 job，只是留在清單上。
6. 兩把 fine-grained PAT 的 Repository access 拿掉那個 repo。

---

## 12. 遇到這些情況請停止操作

- 〈前提檢查〉任一項不成立，或有人要讓 runner 上的 job 用 secret、`write` 權限、docker 或跑部署。
- 有人要把共用池服務的 repo 改成 public。先照〈拿掉一個 repo〉拿掉，再改。部署時的 private 檢查只在跑 `make deploy-runner` 那一刻有效。
- 自我檢查有任何一項 `[FAIL]`，卻有人要把 `CI_SELF_HOSTED` 設成 `true`。
- 有人為了加 repo 要求調高 `github_runner_max_runners` 或 quota，卻沒看過主機的資源或管理者還沒同意。
- 新 repo 的 scale set 名稱跟既有的撞名，或 GitHub 上出現不認得的 scale set 或 runner。
- PAT 被貼到聊天室、issue 或其他留存的地方。照 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈換 token〉處理。

停下來後把指令、完整輸出與 `git log --oneline -1` 給管理者。
