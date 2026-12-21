[English](./onboard-a-repository-checklist.md) | **繁體中文**

# 把一個 repo 加進共用池：檢查清單

在 `local` 把一個 repo 加進共用池時要跑的指令，照順序排，每一步都寫了成功時會看到什麼。給已經讀過一次 [`onboard-a-repository.zh-TW.md`](./onboard-a-repository.zh-TW.md) 的共用池管理者用；理由、逐個 job 的檢查與拿掉 repo 的步驟都在那一頁。2026-12-21 在 `local` 用一個 private repo 從頭到尾照做過一次，不算等 repo 的 PR 審查，大約 25 分鐘。

每個 shell 先設好這兩個變數，下面每個指令都會用到：

```bash
owner=<owner>   # the GitHub account or organization
repo=<repo>     # the repository name, lowercase; it becomes the scale set prefix
```

| 步驟 | 在哪裡 | 誰做 |
| --- | --- | --- |
| 1 | Mac | 管理者 |
| 2 | 那個 repo 的 PR | 管理者寫，repo 的 admin 合併 |
| 3 | 兩把 PAT 的 GitHub 設定頁 | 建立 PAT 的人 |
| 4、5 | Mac（`~/workspace/me/GH-Self-Runner`，或 inventory 所在的位置） | 管理者；步驟 5 要 vault 密碼 |
| 6、7 | Mac | 管理者；步驟 7 要 repo 的 admin |

**做到步驟 7 之前，那個 repo 的 CI 行為完全不變。**

## 步驟 1 — 確認 repo 是 private、job 能搬

```bash
gh api "repos/$owner/$repo" --jq '{visibility, allow_forking, default_branch}'
curl -s -o /dev/null -w '%{http_code}\n' "https://api.github.com/repos/$owner/$repo"
gh secret list -R "$owner/$repo"
gh api "repos/$owner/$repo/environments" --jq '.environments[].name'
branch=$(gh api "repos/$owner/$repo" --jq .default_branch)
gh api "repos/$owner/$repo/contents/.github/workflows" --jq '.[].name'
gh api "repos/$owner/$repo/contents/.github/workflows/ci.yml" --jq .content | base64 -d \
  | grep -nE 'runs-on|matrix|sudo|docker|services:|secrets\.|permissions|write|pull_request_target|workflow_run|deploy'
```

**每一項都要成立，有一項不成立就停：這個 repo 不能加。** 部署只檢查 repo 是不是 private，不會讀 workflow 或 repo 設定。

| 項目 | 應該看到 |
| --- | --- |
| 可見度與 fork | `"visibility": "private"`、`"allow_forking": false` |
| 不帶憑證的 API 查詢 | `404`。其他狀態碼也會讓步驟 5 的部署停下來 |
| secret 與 environment | 兩個指令都什麼都不印。owner 是組織時，還要照[前提檢查](./onboard-a-repository.zh-TW.md#前提檢查)看組織的 secret |
| 觸發條件 | 所有 workflow 都沒有 `pull_request_target`、`workflow_run`。**有就停**：它會用 base 分支的權限跑 PR 的程式 |
| 預設分支 | 存在 `$branch`；步驟 6、7 從這個分支觸發 |

接著逐一判斷 `ci.yml` 的每個 job（其他 workflow，例如 `release.yml`，一律不搬）：

| job 如果 | 怎麼做 |
| --- | --- |
| 只跑 `make`、shell 工具、`git`、`setup-python` 裝的 Python 或 `pip`，而且只檢查程式（lint、test、render） | 搬 |
| 會部署、發版、發布，或連到叢集、主機，就算是透過 `make` target | 留在 `ubuntu-latest` |
| 用到 `docker`、`services:`、`sudo`、secret 或 `write` 權限 | 留在 `ubuntu-latest`；細節見[完整頁面的步驟 1](./onboard-a-repository.zh-TW.md#步驟-1--確認每個-job-能不能搬) |
| 寫 `runs-on: ${{ matrix.os }}` | 只搬 matrix 裡 `ubuntu-latest` 的那幾組；寫法見步驟 2 的 matrix 版本 |
| 跑在 `macos-*` 或寫死的映像（例如 `ubuntu-24.04`） | 留著 |

`grep` 只看得到 workflow 字面上寫的東西。要搬的 job 呼叫的 `make` target 與 script，判斷前要讀過。

## 步驟 2 — 在那個 repo 開 PR

1. 在 repo 的 clone 開新分支，把每個要搬的 job 的 `runs-on` 改成：

   ```yaml
   runs-on: >-
     ${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr') }}
   ```

   matrix 的 job，搬不了的那幾組維持原本的映像：

   ```yaml
   runs-on: >-
     ${{ matrix.os != 'ubuntu-latest' && matrix.os ||
     (vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' ||
     (contains(fromJSON('["push","workflow_dispatch"]'), github.event_name) && '<repo>-push' || '<repo>-pr')) }}
   ```

   `<repo>` 換成 repo 名稱。**名稱拼錯的話，job 會永遠排隊，而且沒有任何地方會報錯。** matrix 版本搭配 `setup-python` 在共用池上跑：還沒驗證。
2. 複製自我檢查的 workflow，只改 scale set 名稱：

   ```bash
   sed "s/example-repo-push/$repo-push/" <path to GH-Self-Runner>/examples/consumer-workflows/runner-selftest.yml \
     > .github/workflows/runner-selftest.yml
   grep -n "runs-on" .github/workflows/runner-selftest.yml
   ```

   印出 `runs-on: <repo>-push`。
3. 跑 repo 自己的檢查，commit、push、開 PR。這個 PR 的 CI 仍然跑在 GitHub-hosted runner：

   ```bash
   run_id=$(gh run list -R "$owner/$repo" --limit 1 --json databaseId --jq '.[0].databaseId')
   gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.runner_name)"'
   ```

   每一行結尾都是 `GitHub Actions <number>`。
4. 合併。步驟 6 的自我檢查只能從預設分支觸發。

## 步驟 3 — 讓兩把 PAT 涵蓋這個 repo

兩把 token（listener 的，以及對帳用的探測 PAT）各做一次：

1. 打開 `https://github.com/settings/personal-access-tokens`，點 token 名稱。
2. 點 **Access on `<owner>`** 旁邊的 **Edit**。（沒有 `/edit` 這個網址，直接開會 404。）
3. **Select repositories** → 搜尋 repo → 勾選 → 點清單外面 → **Update**。

會看到：上方出現「Your personal access token has been updated」，token 頁的 **Repository access** 列出這個 repo。探測 PAT 仍然顯示「Read access to actions and metadata」。token 的值不變，所以 `inventories/local/ci-runner.vault` 不用動。

## 步驟 4 — 把 repo 加進 inventory 並跑 dry-run

1. 在 `inventories/local/host_vars/gh-self-runner-local.yml` 的 `github_runner_repos` 底下加一筆：

   ```yaml
     - name: <repo>
       url: https://github.com/<owner>/<repo>
   ```

2. 跑 dry-run：

   ```bash
   make deploy-runner-check ENV=local
   ```

   會看到：`failed=0`；「Write the manifest file for ci-listener」與「Write the manifest file for ci-grafana」是 `changed`；diff 在 `ci-listener-config` 的 `repos` 加上 `<owner>/<repo>`，告警規則加上 `<repo>-push`、`<repo>-pr` 與 `<owner>/<repo>` 的補 0 series；「Look up each repo on the GitHub API without credentials」列出這個 repo。`RECONCILE_REPOS` 看不到變化：dry-run 不讀加密檔，所以不會產生對帳的設定。

## 步驟 5 — 部署

1. 在步驟 4 的同一個 checkout 裡：

   ```bash
   make deploy-runner ENV=local
   ```

   輸入 vault 密碼。結尾是 `failed=0`。
2. 在主機上確認叢集已經套用：

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["repos"])'
   sudo k3s kubectl -n ci-runners get cronjob ci-reconcile -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].env[?(@.name=="RECONCILE_REPOS")].value}{"\n"}'
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=5m | grep -E 'listener_start|poll_ok'
   ```

   會看到：兩份清單都有這個 repo；`listener_start` 帶著新的清單，大約一分鐘內出現 `<repo>-push` 與 `<repo>-pr` 的 `poll_ok`。

注意：兩個新 scale set 在第一筆 `poll_ok` 出現前（大約一分鐘），「Listener is not polling」會響（[#73](https://github.com/libterty/GH-Self-Runner/issues/73)）。

## 步驟 6 — 跑自我檢查

1. 在主機上查輸入值，並確認主機連得到每個目標：

   ```bash
   api=$(sudo k3s kubectl get service kubernetes -n default -o jsonpath='{.spec.clusterIP}')
   dns=$(sudo k3s kubectl get service kube-dns -n kube-system -o jsonpath='{.spec.clusterIP}')
   loki=$(sudo k3s kubectl get service loki -n monitoring -o jsonpath='{.spec.clusterIP}')
   host=$(hostname -I | cut -d' ' -f1)
   gw=$(ip route show default | awk '{print $3; exit}')
   echo "-f api_server=$api:443 -f coredns=$dns:53 -f loki=$loki:3100 -f host_ip=$host -f lan_host=$gw:443"
   for t in $api/443 $dns/53 $loki/3100 $host/6443 $host/443 $gw/443; do
     timeout 5 bash -c "exec 3<>/dev/tcp/$t" 2>/dev/null && echo "ok $t" || echo "FAIL $t"
   done
   ```

   每一行都是 `ok`。2026-12-21 在 `local` 查到的值是 `10.43.0.1:443`、`10.43.0.10:53`、`10.43.45.60:3100`、`192.168.139.96` 與 `192.168.139.1:443`。
2. 在 Mac 上用上面印出的 `-f` 參數觸發，再讀結果：

   ```bash
   gh workflow run runner-selftest.yml -R "$owner/$repo" <the -f arguments>
   sleep 6
   run_id=$(gh run list -R "$owner/$repo" --workflow runner-selftest.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$owner/$repo" "$run_id"
   gh run view -R "$owner/$repo" --log "$run_id" | grep -E 'Z \[(PASS|FAIL)\]|Checked [0-9]+ items'
   ```

   最後一行是 `Checked 16 items, 0 failed`。**只要有一行 `[FAIL]` 就停在這裡**，把整份 log 留下來。

## 步驟 7 — 切換

```bash
gh variable set CI_SELF_HOSTED --body true -R "$owner/$repo"
gh workflow run ci.yml -R "$owner/$repo" --ref "$branch"
sleep 6
run_id=$(gh run list -R "$owner/$repo" --workflow ci.yml --limit 1 --json databaseId --jq '.[0].databaseId')
gh run watch -R "$owner/$repo" "$run_id"
gh api "repos/$owner/$repo/actions/runs/$run_id/jobs" --jq '.jobs[]|"\(.name) \(.conclusion) \(.runner_name)"'
```

會看到：run 成功，每個搬過去的 job 都跑在 `<repo>-push-<5 個字元>`；沒搬的 job 顯示 `GitHub Actions <number>`。5 分鐘內對帳會算進這個 repo（在主機上）：

```bash
sudo k3s kubectl -n ci-runners logs -l app.kubernetes.io/component=reconcile --tail=50 | grep reconcile_cycle
```

`repos` 比原本多 1，`gaps` 是 0。任何時候要退回：`gh variable set CI_SELF_HOSTED --body false -R "$owner/$repo"`。

## 已知的坑

| 症狀 | 原因 | 怎麼處理 |
| --- | --- | --- |
| `make deploy-runner` 跑完了，`ci-listener-config` 卻沒有這個 repo，也沒有新的 `listener_start` | 在 `host_vars` 沒有這個 repo 的 checkout 裡跑（例如另一個 worktree），或跑成了 `deploy-runner-check` | 在步驟 4 改過的那個 checkout 跑 `make deploy-runner ENV=local`，再做一次步驟 5 的檢查 |
| listener 重啟了，但 log 有 `session_open_giving_up`，或建 scale set 失敗 | listener PAT 沒涵蓋這個 repo，或少了 Administration 寫入 | listener 那把 token 重做步驟 3 |
| 新 repo 出現 `reconcile_gap` | 探測 PAT 沒涵蓋它 | 探測那把 token 重做步驟 3 |
| `gh workflow run runner-selftest.yml` 說找不到 workflow | 步驟 2 的 PR 還沒合併 | 合併後再觸發 |
| 用 `gh api .../contents/...` 推 workflow 檔回 `404 Not Found` | `gh` 的 token 沒有 `workflow` scope；錯誤訊息不會提到 scope | 改用 `git` 透過 SSH commit、push |
| 搬過去的 job 一直排隊，listener 對它什麼都沒印 | `runs-on` 裡的 scale set 名稱拼錯 | 對照 `runs-on` 與 `<repo>-push` / `<repo>-pr` |
