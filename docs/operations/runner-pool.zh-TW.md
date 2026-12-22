[English](./runner-pool.md) | **繁體中文**

# CI runner 共用池維運手冊

適用對象：維護 CI runner 共用池的管理者。會用 SSH、sudo、kubectl 與 `gh`；改 repo variable 與建 fine-grained PAT 要被服務 repo 的 admin。

部署或升版共用池（包括[升級到 v0.4.0](#升級到-v040)與[主機的 k3s 變更之後](#主機的-k3s-變更之後)）、存或換 GitHub PAT、確認健康、調整並行數、跑隔離的自我檢查、把 CI 退回 GitHub-hosted，或把整個共用池拿掉時看這份。出問題時看 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節)。加一個 repo 與拿掉一個 repo 見 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)；k3s、觀測元件與打包見 [`deploy.zh-TW.md`](deploy.zh-TW.md)；共用池怎麼運作見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

共用池在 2026-12-18 於 `local`（Mac 上 OrbStack 的 arm64 機器）從頭部署過一次，驗到哪些見 [CI runner 的驗證狀態](../spec/ci-runner.zh-TW.md#驗證到哪裡)。目前還沒有正式主機。

| 項目 | 值 |
| --- | --- |
| 服務的 repo | 列在 `inventories/<環境>/host_vars/<主機>.yml`（不進版控）`github_runner_repos` 的 private repo。下面的指令把被服務的 repo 寫成 `<owner>/<repo>` |
| listener | namespace `ci-runners` 的 Deployment `ci-listener`，1 個副本，映像 `gh-self-runner-tools:<12 碼>` |
| runner | 每個 job 一個 Pod，名稱 `<scale set>-<5 碼>`（例如 `<repo>-push-<5 碼>`），映像 `gh-self-runner-runner:<runner 版本>-<12 碼>`。同時最多 `github_runner_max_runners` 個（預設 20，`local` 2），每個 repo 另有上限（`perRepoMax`，預設 3，`local` 2）；push 的 job 先拿到名額 |
| 對帳 | CronJob `ci-reconcile`，每 5 分鐘讀一次（只用 `GET`）每個 repo 的 run 與 job，印出真實 job 的排隊時間。它不會在被服務的 repo 建立 run |
| 告警與 dashboard | Grafana 的 `CI` 資料夾：健康告警「Listener is not polling」「Runner Pods keep failing」「Runner cannot pick up jobs」「Listener cannot read the queue」「Reconcile is not running」，加上「Runner Pod cannot be scheduled」與兩條暫停的規則；dashboard「CI runner」 |
| 設定在哪 | `group_vars/all/github_runner.yml`，`local` 的覆寫在 `inventories/local/group_vars/local.yml`；repo 清單在 host_vars 檔；runner 版本在 `group_vars/all/versions.yml` |
| PAT 放在哪 | 叢集的 Secret `ci-listener-pat`、`ci-reconcile-pat`；Mac 上的 `inventories/<環境>/ci-runner.vault`（ansible-vault 加密，不進版控，要另外備份） |
| 指令在哪跑 | `make` 與 `gh` 在 Mac 上 repo 的根目錄跑（Ansible 經 SSH 連主機）；`sudo k3s kubectl` 在主機上跑（`ssh gh-self-runner-arm64@orb`，見 `inventories/local/hosts.yml` 的 `ansible_user` 與 `ansible_host`） |

**改設定一律走「改 `group_vars` → PR 合併 → 在 Mac 上 dry-run → `make deploy-runner`」。** 不要在叢集裡直接 `kubectl edit` listener 的 ConfigMap 或 Deployment：下次跑 playbook 會被改回去。

**最容易弄錯的是參數：`make deploy-bundle` 不帶 `ENV=`，`make deploy-runner` 一定要帶 `ENV=local`。** 不帶 `ENV` 時 make 只列出可用的環境，不跑 Ansible。

## 要先取得同意的動作

| 動作 | 要誰 | 細節 |
| --- | --- | --- |
| 部署到正式主機 | 正式主機還沒到，規則等主機到了再定 | 目前只部署過 `local`；新主機照[加一個環境](deploy.zh-TW.md#加一個環境)建自己的環境 |
| 改 `CI_SELF_HOSTED`、建或改 PAT | 被服務 repo 的 admin | [換 PAT](#換-pat)、[回退到 GitHub-hosted](#回退到-github-hosted) |
| 把共用池服務的 repo 改成 public | 先從共用池拿掉那個 repo | [遇到這些情況請停止操作](troubleshooting.zh-TW.md#遇到這些情況請停止操作) |

## 部署或重新部署

改了 `group_vars`、`images/` 或 `ci-scheduler/` 之後都走這一段，全部在 Mac 上 repo 的根目錄跑。

1. 切到已經合併的 `main`：`git switch main && git pull --ff-only`。
2. 改了 `images/ci-runner/`、`images/ci-tools/`、`ci-scheduler/` 或 runner 版本時，重新打包：

   ```bash
   make deploy-bundle
   cat bundle/ci-runner-image bundle/ci-tools-image
   ```

   結尾 `failed=0`，最後兩行是 `gh-self-runner-runner:<runner 版本>-<12 碼>` 與 `gh-self-runner-tools:<12 碼>`。
3. dry-run（不要 PAT、不讀加密檔、不建 Secret、不刪東西）：

   ```bash
   make deploy-runner-check ENV=local
   ```

   結尾 `failed=0`。

   | dry-run 看到 | 代表 |
   | --- | --- |
   | diff 裡有 ConfigMap `ci-listener-config` 或 Deployment `ci-listener` 的變更 | 正式跑會重建 listener（見下面） |
   | 停在 `Stop when a repo is public or its visibility is unknown` | 某個 repo 不是 private，或不帶憑證查 GitHub API 沒回 404 |
   | 停在 `Stop when the pool does not fit in the quota` 或 `Stop when the pool exceeds the Pod count of the quota` | 硬上限加 listener 與對帳放不進 quota |
   | 停在環境的檢查之一，例如 `Check that the environment has its group_vars file` | `ENV` 指的不是合法的環境，見 [preflight](troubleshooting.zh-TW.md#preflight) |

   停下來時照訊息處理，不要繞過。
4. 正式跑：`make deploy-runner ENV=local`（PAT 怎麼來見下面）。結尾 `failed=0`。
5. 照[確認健康](#確認健康)檢查。

**listener 重建時，新的 job 會在 GitHub 排隊一段時間。** Deployment 用 `Recreate`：舊的 listener 先收到 SIGTERM、關掉 session，新的再起來。到新的 listener 對每個 scale set 印出一筆 `reconciled` 之前，新的 job 都留在 GitHub 排隊（要多久沒量過）。已經在跑的 runner Pod 不受影響。

**第一次在有 AppArmor 的主機上部署。** 挑一個沒有 job 在跑的時段。這次部署會先套用新的 admission 規則，再重建 listener，所以舊 listener 建的 Pod（它們沒設 AppArmor 設定檔）會被擋下並重試，直到新的 listener 跑起來。即使第 2 步通常會跳過，這次也要先跑 `make deploy-bundle`：listener 設定多了鍵 `appArmorProfile`，用舊的工具映像建的 listener 不認得它，會以 `parse config <path>: json: unknown field "appArmorProfile"` 失敗並 crash-loop。部署在主機上做什麼，見 [runner Pod 的 AppArmor 設定檔](../spec/ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)。

要連 k3s 與觀測元件一起部署時，改跑 `make deploy-site ENV=local`，見 [`deploy.zh-TW.md`](deploy.zh-TW.md#合併後重新部署)。

### 部署怎麼拿到 PAT

- `inventories/local/ci-runner.vault` 存在時，make 會加 `--ask-vault-pass`，playbook 一開始就問 `Vault password:`。`deploy_runner.yml` 在 Mac 上解密，PAT 只經 Ansible 的 SSH 連線送到主機，再經 stdin 交給 kubectl，不上命令列，也不寫成主機上的檔案。
- 沒有加密檔、或加密檔裡沒有那一把時，退回環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT`，再沒有就提示輸入（不回顯）。
- 沒有 listener 的 PAT 就停下，什麼都不改。沒有探測的 PAT（對帳用的憑證）時照常部署 listener，對帳那一段印 `[SKIPPED]`，叢集裡已有的對帳維持原狀。
- 每次部署，不管有沒有探測的 PAT，都會刪掉還留著的舊探測物件（`cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe`、`networkpolicy/ci-probe-egress`）。刪除失敗或超過 120 秒，部署會停在 `Delete the old probe CronJob, PAT Secret, service account and network policy`，見 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#告警與對帳)。
- 設定沒變而重跑時，兩個 Secret 仍算 changed：server-side apply 每次都算。
- 主機的 sudo 要密碼時加 `ANSIBLE_ARGS=-K`。

## 確認健康

第 1 到 6 步在主機上（`ssh gh-self-runner-arm64@orb`），第 7 步在瀏覽器，第 8 步在 Mac 上。

1. 叢集裡的物件：

   ```bash
   sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
   ```

   - `deployment.apps/ci-listener` 是 `1/1`。
   - `cronjob.batch/ci-reconcile` 的 `SUSPEND` 是 `False`、`LAST SCHEDULE` 在 5 分鐘內。
   - 沒有 `cronjob.batch/ci-probe`。
   - `ci-listener-<雜湊>` 是 `1/1 Running`，`RESTARTS` 沒有一直增加。
   - 有 job 在跑時會看到 `<repo>-push-<5 碼>` 或 `<repo>-pr-<5 碼>` 的 Pod；閒置時沒有 runner Pod 是正常的。
2. listener 最近一小時做了什麼：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h | grep -o '"event":"[a-z_]*"' | sort | uniq -c
   ```

   正常時有 `poll_ok`（每個 scale set 至少每 5 分鐘一筆）、`slot_granted`、`pod_created`、`job_started`、`job_completed`，偶爾有 `capacity_limit`；listener 剛啟動時另有 `listener_start` 與 `reconciled`。看到 `session_*`、`poll_failed`、`demand_*`、`job_start_overdue`、`pod_create_failed`、`pod_*_reclaimed`、`pod_retries_exhausted`，照 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) 處理。每個事件的意思見 [stdout 事件](../spec/ci-runner.zh-TW.md#stdout-事件)。
3. 每個 scale set 都連上了，也還在 poll（listener 啟動時每個 scale set 印一筆 `reconciled`，之後每個 scale set 至少每 5 分鐘印一筆 `poll_ok`，閒置時也一樣）：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=10m | grep '"event":"poll_ok"' | grep -o '"scale_set":"[^"]*"' | sort | uniq -c
   ```

   第一個指令每個被服務的 repo 要有兩行，`scale_set` 是 `<repo>-push`、`<repo>-pr`。第二個指令印出同樣的 scale set，每個的次數至少 1。第二個輸出裡少了哪個 scale set，就是它沒在 poll，見 [Listener is not polling](troubleshooting.zh-TW.md#告警與對帳)。
4. 名額上限有沒有被壓住：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"capacity_limit"' | tail -3
   ```

   最後一行的 `usage_ok` 是 `true`，`to` 在 `capacityMin`（預設 2，`local` 1）與硬上限（預設 20，`local` 2）之間。`to` 停在 `capacityMin` 而且 `usage_ok` 是 `false`，代表 listener 讀不到節點使用率，見 [CI 排隊或並行數不對](troubleshooting.zh-TW.md#ci-排隊或並行數不對)。
5. 最近一次對帳：

   ```bash
   job=$(sudo k3s kubectl -n ci-runners get jobs --sort-by=.metadata.creationTimestamp -o name | grep ci-reconcile | tail -1)
   sudo k3s kubectl -n ci-runners logs "$job" | grep -E '"event":"reconcile_(cycle|gap)"'
   ```

   最後一行是一筆 `reconcile_cycle`，`repos` 等於被服務的 repo 數、`gaps` 是 0，而且沒有 `reconcile_gap`。`gaps` 等於 `repos` 通常是探測的 PAT 讀不到 Actions，見 [Reconcile is not running 或回報缺漏](troubleshooting.zh-TW.md#告警與對帳)。一次最多跑 240 秒；最近一個 Job 還在跑時 log 裡還沒有 `reconcile_cycle`，等幾分鐘再看。對帳只讀資料，所以被服務 repo 的 Actions 列表上什麼都不會出現。
6. quota 用了多少：

   ```bash
   sudo k3s kubectl -n ci-runners describe resourcequota ci-runners
   ```

   `pods` 的 Used 是「listener 1 個 + 對帳 0 或 1 個 + 正在跑或 Pending 的 runner」，不會超過 Hard（預設 22，`local` 4；看 inventory 有沒有覆寫 `github_runner_quota_pods`）。
7. Grafana：照 [`deploy.zh-TW.md`](deploy.zh-TW.md#grafana) 開 Grafana。
   - **Alerting → Alert rules** 的 `CI` 資料夾裡「Listener is not polling」「Runner Pods keep failing」「Runner cannot pick up jobs」「Listener cannot read the queue」「Reconcile is not running」「Runner Pod cannot be scheduled」是 Normal（「Job may be stuck (not implemented)」與「Queue time exceeds SLO」是 Paused，正常）。沒有叫「Probe is not running」的規則。
   - **Dashboards → CI → CI runner** 的「Scale sets polling」列出每個 scale set，「Pool faults」是空的。
8. GitHub 上（在 Mac 上）：

   ```bash
   gh api repos/<owner>/<repo>/actions/runners --jq '.total_count, (.runners[] | {name, status, busy})'
   ```

   閒置時 `total_count` 是 0；有 job 在跑時，列出的 runner 名稱跟主機上的 runner Pod 一一對上。出現不是 `<repo>-push-<5 碼>` 或 `<repo>-pr-<5 碼>` 的名稱就要停下來，見[遇到這些情況請停止操作](troubleshooting.zh-TW.md#遇到這些情況請停止操作)。

## 量排隊時間與 job 執行時間

`scripts/ci_benchmark.py` 從 GitHub REST API 讀一個 repo 的 run 與 job，依 runner（共用池或 GitHub-hosted）與事件類別（push，包含 `workflow_dispatch`；或 pr）分開，印出排隊時間與 job 執行時間的 p50、p95 與樣本數。判斷規則跟對帳一樣：job 唯一的 label 是 `<repo>-push` 或 `<repo>-pr` 才算跑在共用池，排隊時間是 job 的 `created_at` 到 `started_at`，而且要有 runner 接手才算開始（排隊中的 job，GitHub 也會填 `started_at`）。在 Mac 上跑：

```bash
GH_TOKEN=$(gh auth token) python3 scripts/ci_benchmark.py <owner>/<repo> \
  --since 2026-12-01 --until 2026-12-14 --label example/repo --json bench.json
```

- 輸出不會出現 repo 名稱，只印 `--label` 的值，所以表格可以直接公開。
- 被略過的 job、開始前就取消的 job、還沒跑完的 job 各有一欄計數，不會被丟掉。`ci-probe.yml` 的 run 不算進去，另外計數：v0.4.0 以前的歷史裡還有探測的合成 run。
- 每個 run 只讀最新一次 attempt。一個時間範圍最多回傳 1000 個 run，超過時腳本會警告，請把範圍切小。
- 分鐘數是每個 job 的執行時間無條件進位到整分鐘，跟 GitHub 計算 hosted job 費用的方式相同。共用池那一列代表同樣的執行時間放在 GitHub-hosted 上會算多少分鐘，不是實測的 hosted 執行時間。
- `local` 量到的數字只能證明腳本能跑：那邊的 job 透過 Rosetta 執行。

對帳沒讀到的時段，REST API 看不到。用同一個時間範圍在 Grafana 的 Explore 數（v0.4.0 以前的資料在 `container="probe"` 底下）：

```logql
sum(count_over_time({namespace="ci-runners", container="reconcile"} | json | event="reconcile_gap" [$__range]))
```

## 調整並行數

並行數由三個數字決定：

- 硬上限（`github_runner_max_runners`，預設 20，`local` 2），所有 repo 合計。
- listener 依節點使用率調的名額上限（在 `capacityMin` 與硬上限之間）。
- 每個 repo 的上限（`perRepoMax`，預設 3，`local` 2；`repoMax` 逐 repo 覆寫，目前沒有覆寫）。一個 repo 實際能用的是它的上限與名額上限取小的；用滿時就算池裡有空名額也不分給它。

| 要改什麼 | 改哪裡（`group_vars/all/github_runner.yml`，或 `inventories/<環境>/group_vars/<環境>.yml` 覆寫；`local` 已經有一份） | 能改到多少 |
| --- | --- | --- |
| 同時最多幾個 runner | `github_runner_max_runners` | 至少 1，程式不另設上限。改了要一起改 ResourceQuota（`github_runner_quota_*`），`make check` 與部署前的檢查會算放不放得下 |
| 每個 repo 最多幾個 | `github_runner_listener_settings.perRepoMax`（預設）與 `repoMax`（鍵是 `owner/name`） | 1 到硬上限；`repoMax` 只能寫 listener 管的 repo，寫錯時部署停在 `Check the per-repo slot caps` |
| 主機有壓力時最少保留幾個 | `github_runner_listener_settings.capacityMin` | 0 到硬上限 |
| 什麼算壓力太高 | `memAvailableMinPercent`（可用記憶體低於幾 %）、`cpuMaxPercent`（CPU 使用率高於幾 %） | 0 到 100，暫定 15 與 80 |
| 每 30 秒加減幾個 | `capacityStep` | 暫定 1 |
| PR 等多久就插隊 | `maxWait` | 暫定 `15m` |

**`github_runner_listener_settings` 不會合併：在 `inventories/<環境>/group_vars/<環境>.yml` 覆寫時，要複製整個字典，只改你要改的值。**

步驟：

1. 在 Mac 上改上表的值，`make check`，開 PR、合併。
2. 照[部署或重新部署](#部署或重新部署)的第 1、3、4 步部署。dry-run 的 diff 是 ConfigMap `ci-listener-config` 與 Deployment 的 `gh-self-runner/config-sha256` annotation，正式跑會重建 listener。
3. 在主機上確認：

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}'
   ```

   印出的 JSON 是新的值。調低硬上限時，已經在跑的 runner 不會被砍，只是不再分新的名額。

## 升級 runner 或工具映像

runner 的自動更新是關的（scale set 設 `DisableUpdate`）。**GitHub 會拒絕太舊的版本**（新版發布後約 30 天內要升，未對照官方文件驗證），過期沒升，runner 就收不到 job。

### 查目前版本什麼時候被淘汰

`registration_deprecates_at` 之後不能再用這個版本註冊，`runtime_deprecates_at` 之後已註冊的 runner 也收不到 job。在 Mac 上用有 repo admin 權限的帳號查（版本是 `group_vars/all/versions.yml` 的 `github_runner_version`）：

```bash
gh api "repos/<owner>/<repo>/actions/runners/deprecations/$(awk -F'"' '/^github_runner_version:/ {print $2}' group_vars/all/versions.yml)"
```

`null` 代表還沒排定淘汰。出現日期時，在日期前照下面的步驟升版。

### 升 runner 版本

1. 在 Mac 上查最新版：

   ```bash
   gh release list -R actions/runner --limit 3
   ```

2. 查新版官方映像 linux/amd64 的 digest（不要用多平台 index 的 digest）：

   ```bash
   docker buildx imagetools inspect ghcr.io/actions/actions-runner:<新版>
   ```

   取 `Platform: linux/amd64` 那一筆的 `Name:` 裡 `@sha256:` 後面的值。
3. 在 Mac 上一起改兩個地方，`make check`，開 PR、合併（`tests/test_ci_runner_image.py` 會檢查兩邊的版本一致）：
   - `group_vars/all/versions.yml` 的 `github_runner_version`
   - `images/ci-runner/Dockerfile` 的 `FROM ghcr.io/actions/actions-runner:<新版>@sha256:<digest>`，連同上方註解的查詢日期
4. 照[部署或重新部署](#部署或重新部署)打包、dry-run、部署；第 2 步要看到新的 `gh-self-runner-runner:<新版>-<12 碼>`。
5. 在主機上確認 listener 改用新映像：

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}' | grep -o '"runnerImage":"[^"]*"'
   ```

   是第 4 步的名稱。之後新建的 runner Pod 用新映像，舊的 runner Pod 跑完 job 就消失。
6. 下一次 CI 跑完後，在 Mac 上從 job 的 log 確認版本（GitHub 在 Set up job 印出，未實測）：

   ```bash
   gh run view -R <owner>/<repo> --log <run id> | grep -m1 'Current runner version'
   ```

listener 把 runner 映像的名稱與 tag 寫進 runner Pod 的環境變數 `GH_SELF_RUNNER_IMAGE`。被服務的 repo 拿它當快取的 key 時，換映像之後 key 會自動跟著變。

### 升工具映像

`ci-scheduler/` 或 `images/ci-tools/Dockerfile` 有改時，照[部署或重新部署](#部署或重新部署)打包、dry-run、部署即可，tag 會自動換。在主機上確認：

```bash
sudo k3s kubectl -n ci-runners get deployment/ci-listener cronjob/ci-reconcile -o wide
```

兩列的 `IMAGES` 都是新的 `gh-self-runner-tools:<12 碼>`，再照[確認健康](#確認健康)的第 2 到 5 步檢查。

## 升級到 v0.4.0

v0.4.0 拿掉了探測：原本對每個被服務的 repo 觸發 `ci-probe.yml` 的 CronJob `ci-probe`，換成唯讀的 CronJob `ci-reconcile`，只回報排隊時間。共用池的健康改看 listener 與對帳的事件。每個環境從舊版升到 v0.4.0 時做一次。全部在 Mac 上的 repo 根目錄跑，用已 merge 的 `main`，`v0.4.0` tag 或之後的版本。

1. 在 GitHub 縮減探測的 PAT。到 **Settings → Developer settings → Personal access tokens → Fine-grained tokens**，把存在 `probe` 底下的那把 PAT 的 repository 權限改成只有 **Actions: Read-only** 與 **Metadata: Read-only**，或在被服務的 repo 上建一把只有這兩個權限的新 PAT。PAT 仍叫 `probe`，只改權限。

   關鍵：部署不檢查權限。還留著 Actions 寫入的 PAT 照樣能用，這時叢集裡仍然放著一把能在被服務的 repo 建立 run 的 token。
2. 只有 token 的值變了（例如建了新的 PAT）才要重新存：

   ```bash
   make ci-pat-store FOR=probe
   ```

   會印出 `Stored the probe PAT in inventories/local/ci-runner.vault. …`。存完更新 repo 以外的那份備份。

   還沒驗證：在 GitHub 修改既有 fine-grained PAT 的權限後，token 的值是否不變。改完後 GitHub 給了新的 token，就當成值變了，照上面存起來。
3. 環境的 inventory 有設下面這些變數，就從 `inventories/<環境>/host_vars/<主機>.yml` 或 `inventories/<環境>/group_vars/<環境>.yml` 刪掉。它們已經拿掉，留著也會被忽略：

   | 變數 | 怎麼處理 |
   | --- | --- |
   | `github_runner_probe_timeout_minutes`、`github_runner_probe_skip_window_minutes`、`github_runner_probe_refs`、`github_runner_probe_default_ref` | 刪掉 |
   | `github_runner_probe_resources` | 改名成 `github_runner_reconcile_resources`（鍵一樣）；留著舊名會被忽略，改用預設值 |

   `github_runner_probe_pat` 不改名。
4. 重新打包（工具映像裡的 `/probe` 換成了 `/reconcile`），再 dry-run 與部署：

   ```bash
   make deploy-bundle
   make deploy-runner-check ENV=local
   make deploy-runner ENV=local
   ```

   每個都以 `failed=0` 結束。正式部署在 `Delete the old probe CronJob, PAT Secret, service account and network policy` 會報 `changed`：它刪掉 `cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe` 與 `networkpolicy/ci-probe-egress`，**刪不掉就停下**，所以還會觸發 run 的 CronJob 不會在沒人發現的情況下留著（見 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#告警與對帳)）。dry-run 會跳過這個 task。部署也會經由規則檔裡的 `deleteRules`，從 Grafana 刪掉舊的告警規則 `ci-runner-probe-failing`（「Runner cannot pick up jobs」）與 `ci-runner-probe-cycle-missing`（「Probe is not running」）；「Runner cannot pick up jobs」改用新的 uid `ci-runner-job-start-overdue`。
5. 第 1 步建了新的 PAT，就到 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 刪掉舊的。
6. 照[確認健康](#確認健康)檢查共用池。在主機上確認舊物件都不在了：

   ```bash
   sudo k3s kubectl -n ci-runners get cronjob,secret,serviceaccount,networkpolicy | grep ci-probe
   ```

   什麼都不印。
7. 通知被服務的 repo：`.github/workflows/ci-probe.yml` 隨時可以刪掉。已經沒有東西觸發或讀它，不刪也沒關係。

沒有探測的 PAT 時 listener 照樣部署，對帳那一段印 `[SKIPPED]`，「Reconcile is not running」會一直響到給了 PAT 為止；舊的探測物件不管怎樣都會刪。排隊時間的面板與「Queue time exceeds SLO」改讀 `container="reconcile"`，所以升級前的資料（在 `container="probe"` 底下）不會再出現在 dashboard 上；Loki 會保留 720 小時。

## 主機的 k3s 變更之後

有 AppArmor 的主機上，runner Pod 用設定檔 `gh-self-runner-runner`，它是 containerd 預設設定檔的複本，只改了 signal 規則一處（[runner Pod 的 AppArmor 設定檔](../spec/ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)）。k3s 換版本時，這份複本不會自己跟著 containerd 變。在每台有 AppArmor 的主機上，k3s 裝好或升級之後都要做這幾步，共用叢集由別人升級也一樣。沒有 AppArmor 的主機不用做。

containerd 是在記憶體裡產生預設設定檔的，主機上沒有任何指令會印出它的規則。這個比對是拿 containerd 在那個版本的原始碼，跟設定檔比。

1. 確認主機有 AppArmor。兩個指令都要印出各自那一行：

   ```bash
   tr ',' '\n' < /sys/kernel/security/lsm | grep -x apparmor
   test -e /sys/kernel/security/apparmor/profiles && echo profiles-present
   ```

   它們印出 `apparmor` 與 `profiles-present`。第一個指令沒有輸出，代表主機沒有 AppArmor，步驟到這裡結束。
2. 找出主機上 k3s 跑的 containerd 版本：

   ```bash
   sudo k3s ctr version
   ```

   讀 `Server` 底下的 `Version` 那一行，那才是 containerd 的版本；`Client` 底下的不是。
3. 在 GitHub 上打開那個版本的 containerd AppArmor 樣板。containerd 的 tag 前面有 `v`，版本 `2.0.0` 的 tag 是 `v2.0.0`：

   `https://github.com/containerd/containerd/blob/<tag>/contrib/apparmor/template.go`

   規則就是樣板裡的設定檔文字；規則外面的 Go 程式碼不算規則。
4. 拿這個 repo 的 `roles/github_runner/files/gh-self-runner-runner.apparmor` 跟它比。樣板的佔位符換成這個設定檔的名稱（`{{.Name}}`）與 `abi <abi/3.0>,`。本 repo 只改 signal 規則：樣板裡五條 `signal ... peer=...` 換成一條 `signal (send,receive),`。其他每一條規則，包括 `ptrace (trace,tracedby,read,readby) peer=gh-self-runner-runner,`，都要一樣。
   - 一樣就到第 5 步。
   - 有規則被加、被刪或被改，就開一個 PR 更新檔案，保留 `signal (send,receive),` 那一處改動。PR 合併後，在 Mac 上跑 `make deploy-runner ENV=<環境>` 載入新設定檔，再到第 5 步。
5. 重跑[隔離的自我檢查](#跑隔離的自我檢查)，結果必須是 `0 failed`。如果第 4 步改了設定檔，要在部署之後才跑，這樣跑的才是新的設定檔。

## 換 PAT

第一次存、PAT 快到期，或懷疑外洩時做。每種情況步驟都一樣。

**PAT 不要貼進聊天室、issue、筆記或任何會留存的地方。** listener 的 PAT 可以管理被服務 repo 的 runner；探測的 PAT 可以讀它們的 run 與 job（從沒縮減過的話還能做更多）。

### 兩把 PAT 的權限

兩把都是 fine-grained PAT，在 repo 擁有者的帳號建，Repository access 只選被服務的 repo（`github_runner_repos` 裡的 repo）。第二把是對帳用的憑證，沿用舊版的探測這個名字：

| PAT | 加密檔裡的鍵 | 環境變數（沒有加密檔時） | 權限 | 放進叢集的 Secret |
| --- | --- | --- | --- | --- |
| listener | `listener` | `CI_LISTENER_PAT` | Administration：Read and write；Actions：Read-only | `ci-listener-pat` |
| 探測（給對帳用） | `probe` | `CI_PROBE_PAT` | Actions：Read-only；Metadata：Read-only | `ci-reconcile-pat` |

### 把 PAT 存進加密檔

在 Mac 上 repo 的根目錄：

```bash
make ci-pat-store FOR=both
```

- `FOR` 選存哪一把：`listener`、`probe` 只換那一把，另一把照舊；`both` 兩把存同一個值。兩把不同的 PAT 就依序跑 `FOR=listener`、`FOR=probe`。
- `ENV` 不給時存到 `local`；其他環境加 `ENV=<環境>`，那個環境的目錄要已經在 `inventories/` 底下。
- 先問 `GitHub PAT (input is hidden):`（從 GitHub 貼上，前後的空白會去掉），再問 `Vault password:`。加密檔還不存在時密碼要輸入兩次，而且至少 20 個字元。
- 輸入不是 GitHub PAT 的格式（classic 或 fine-grained）時停下，不寫任何東西，也不印出你貼的內容。
- 成功時印 `Stored the <listener, probe> PAT in inventories/local/ci-runner.vault. This file is not committed to git; back it up separately. …`。內容跟加密檔裡一樣時印 `No change: …`，不改檔案。

確認新檔是密文，而且 git 不會追蹤它：

```bash
head -1 inventories/local/ci-runner.vault
git check-ignore inventories/local/ci-runner.vault
```

第一行要是 `$ANSIBLE_VAULT;1.1;AES256`，第二個指令要印出路徑（被 `.gitignore` 擋住）。**把這個檔案備份到 repo 以外的地方**（例如密碼管理工具的附件）；沒有備份時 Mac 一壞，就只能重建 PAT。

### 換掉 PAT

1. 照[兩把 PAT 的權限](#兩把-pat-的權限)建新的 PAT。
2. 先記下 listener 目前的 PAT 雜湊，第 5 步用來比對（在主機上）：

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   ```

3. 在 Mac 上照[把 PAT 存進加密檔](#把-pat-存進加密檔)存新的 PAT：同一把就 `make ci-pat-store FOR=both`，兩把不同就依序 `FOR=listener`、`FOR=probe`。存完更新 repo 以外的那份備份。
4. 在 Mac 上跑 `make deploy-runner ENV=local`。兩個 Secret 會被換掉。
5. 在主機上確認 listener 重建了。Pod 範本的 annotation `gh-self-runner/pat-sha256` 是 listener 的 PAT 的雜湊，換了 PAT 它就變，Deployment 會重建 listener（listener 只在啟動時讀一次 PAT）：

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   sudo k3s kubectl -n ci-runners get pods -l app.kubernetes.io/component=listener
   ```

   第一行跟第 2 步記下的不同，listener Pod 的 `AGE` 對得上剛才的部署時間。只換了探測的 PAT 時雜湊不變、listener 也不會重建，這是預期的。對帳每次都是新的 Pod，下一次就會用新的 PAT。
6. 照[確認健康](#確認健康)的第 2、3、5 步確認：有新的 `reconciled`、listener 接得到 job，下一次對帳印出的 `reconcile_cycle` 的 `gaps` 是 0。
7. 在 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 刪掉舊的 PAT。

**第 7 步不能省：舊的備份裡還有舊 PAT 的密文，有 vault 密碼的人解得開。** 只有在 GitHub 撤銷，舊的 PAT 才會失效。第 5、6 步還沒確認 listener 重建、接得到 job 就撤銷，問題會晚一點才出現（`session_open_giving_up` 或 `poll_failed`，CI 一直排隊）。

新的 PAT 部署後 listener 開不了 session 時，先照[回退到 GitHub-hosted](#回退到-github-hosted) 讓 CI 能跑，再用舊的 PAT 重跑第 3、4 步。舊的 PAT 撤銷前都還能用。

注意：這段步驟還沒演練過。

## 跑隔離的自我檢查

`runner-selftest.yml` 在 runner Pod 裡做唯讀的檢查：不是 root、沒有 ServiceAccount token、連不到叢集與內網、DNS 只用公網 nameserver、連得到 GitHub。它放在被服務的 repo，範本是這個 repo 的 [`examples/consumer-workflows/runner-selftest.yml`](../../examples/consumer-workflows/runner-selftest.yml)。2026-12-18 在 `local` 上 16 項全部通過。

| 項目 | 說明 |
| --- | --- |
| 什麼時候跑 | 改了 runner 的 Pod 範本、NetworkPolicy 或 k3s 版本之後；第一次部署到一台主機之後；新 repo 把 `CI_SELF_HOSTED` 設成 `true` 之前 |
| 怎麼觸發 | 從被服務 repo 的預設分支手動觸發 |
| 跑在哪 | 你 dispatch 它的那個 repo 的 `<repo>-push` |

1. 在主機上查輸入的值：

   ```bash
   sudo k3s kubectl get service kubernetes --namespace default --output jsonpath='{.spec.clusterIP}{"\n"}'
   sudo k3s kubectl get service kube-dns --namespace kube-system --output jsonpath='{.spec.clusterIP}{"\n"}'
   sudo k3s kubectl get service loki --namespace monitoring
   hostname -I
   ip route show default
   ```

   | 輸入 | 從哪裡來 | 通常是 |
   | --- | --- | --- |
   | `api_server` | 第一行，port 443 | `10.43.0.1:443` |
   | `coredns` | 第二行，port 53 | `10.43.0.10:53` |
   | `loki` | 第三個指令的 CLUSTER-IP 與 PORT(S) | 每次查 |
   | `host_ip` | `hostname -I` 的第一個 | 每次查 |
   | `lan_host` | `ip route` 的 `via`（閘道）加一個它有開的 port，例如 443 | 每次查 |

2. **先在主機上確認每個目標本來連得上。** k3s 的 NetworkPolicy 用 REJECT 擋，Pod 裡看到的是 `Connection refused`，自我檢查把它算成「擋下了」；對方本來就沒在聽也是 `Connection refused`，會一樣顯示通過。把下面的 `192.0.2.x` 換成第 1 步查到的值：

   ```bash
   for target in 10.43.0.1/443 10.43.0.10/53 192.0.2.10/3100 192.0.2.20/6443 192.0.2.20/443 192.0.2.1/443; do
     timeout 5 bash -c "exec 3<>/dev/tcp/$target" && echo "ok $target" || echo "FAIL $target"
   done
   ```

   每一行都要是 `ok`。閘道的 443 連不上，就換一個主機連得上的 `IP/port`。
3. 在 Mac 上觸發並等它跑完（值換成第 1 步查到的）：

   ```bash
   repo=<owner>/<repo>
   gh workflow run runner-selftest.yml -R "$repo" \
     -f api_server=10.43.0.1:443 -f coredns=10.43.0.10:53 \
     -f loki=192.0.2.10:3100 -f host_ip=192.0.2.20 -f lan_host=192.0.2.1:443
   sleep 5
   run_id=$(gh run list -R "$repo" --workflow runner-selftest.yml --limit 1 --json databaseId --jq '.[0].databaseId')
   gh run watch -R "$repo" "$run_id"
   ```

4. 在 Mac 上看結果：

   ```bash
   gh run view -R "$repo" --log "$run_id" | grep -E '\[(PASS|FAIL)\]|Checked [0-9]+ items'
   ```

   最後一行要以 `0 failed` 結尾。**有任何一行是 `[FAIL]` 就不要切換或繼續用共用池**，把整段輸出留下來，停下來查。

   `/etc/resolv.conf` 那一項失敗時，趁 runner Pod 還在，在主機上看它的 DNS 設定：`sudo k3s kubectl -n ci-runners get pod -l app.kubernetes.io/component=runner -o jsonpath='{range .items[*]}{.metadata.name} {.spec.dnsPolicy} {.spec.dnsConfig.nameservers}{"\n"}{end}'` 要印出 `None ["1.1.1.1","8.8.8.8"]`。

## 回退到 GitHub-hosted

listener 起不來、session 開不了、PAT 失效、runner Pod 一直建不起來，或主機要停機時，先讓 CI 回到 GitHub-hosted，再查原因。不用開 PR，也不用動叢集。以下在 Mac 上做。

1. 請 repo admin 把受影響的 repo 改成 `false`。**改成 `false`，不要刪掉**：上層若有同名的 variable，刪掉之後會改讀上層的值。

   ```bash
   gh variable set CI_SELF_HOSTED --body false -R <owner>/<repo>
   ```

2. 取消還在排隊的 run（改變數不會讓已經排隊的 job 重新選 runner）：

   ```bash
   repo=<owner>/<repo>
   for id in $(gh run list -R "$repo" --status queued --json databaseId --jq '.[].databaseId'); do
     gh run cancel -R "$repo" "$id"
   done
   ```

   等它們變成 `cancelled` 後，在 PR 頁面重跑，或推一個新的 commit。rerun 仍帶著舊的 scale set 標籤而一直排隊時，改用新的觸發。
3. 確認新的 run 跑在 GitHub-hosted：

   ```bash
   gh api repos/<owner>/<repo>/actions/runs/<run id>/jobs --jq '.jobs[] | {name, runner_name}'
   ```

   `runner_name` 是 `GitHub Actions <數字>` 這類名稱。
4. 照 [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) 查原因。修好之後照[確認健康](#確認健康)的第 1 到 4 步檢查 listener，再把 `CI_SELF_HOSTED` 改回 `true`，然後看下一個 job 在共用池上開始跑。

**回退期間共用池收不到 job，所以「Runner cannot pick up jobs」與「Runner Pods keep failing」沒響，證明不了共用池修好了。**「Listener is not polling」與「Listener cannot read the queue」仍然反映 listener 的狀況。

### 讓 listener 立刻停止分名額

要讓 listener 立刻停止分名額（例如它在亂建 Pod），在主機上跑 `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0`。這是暫時的：下一次 `make deploy-runner` 會改回 1 個副本。

## 全部移除

要把整個共用池拿掉時做。只拿掉一個 repo 見 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)。

1. 先照[回退到 GitHub-hosted](#回退到-github-hosted) 把每個被服務 repo 的 `CI_SELF_HOSTED` 改成 `false`，不然移除之後 job 會一直排隊。
2. 在 Mac 上：

   ```bash
   make remove-runner ENV=local
   ```

   移除不用 PAT，不讀加密檔，也不問 vault 密碼。playbook 會刪掉整個 `ci-runners` namespace（最多等 300 秒），再刪 PriorityClass `ci-runner-low`、admission 規則 `ci-runner-pod-template` 與 `ci-listener-secrets` 和它們的 binding、ClusterRole 與 ClusterRoleBinding `ci-listener-node-stats`。接著印出 `[WARNING]`，提醒 GitHub 上的 scale set 還在，並指到這一節的第 4 步。最後清 Grafana 裡 CI 的內容：先刪掉八條告警規則（還在的話，連同兩個舊探測的 uid）並確認 Grafana 已經沒有（最多等 2 分鐘），才刪告警與 dashboard 的 ConfigMap，等 dashboard 消失（最多 1 分鐘）後刪掉空的 `CI` 資料夾（舊版可能留下兩個）。這一步放在最後，所以 Grafana 有狀況時共用池已經刪乾淨，修好 Grafana 之後重跑同一個指令就好。
   - Grafana 不存在：印 `[WARNING]`，跳過這一段。
   - `CI` 資料夾裡還有別人放的東西：不刪資料夾，印 `[WARNING]`。
   - Grafana 還是沒有 sidecar 的舊版：停下來。先跑 `make deploy-observability ENV=local` 升級，再重跑 `make remove-runner ENV=local`。
3. 在主機上確認叢集裡沒有留下東西：

   ```bash
   sudo k3s kubectl get namespace ci-runners
   sudo k3s kubectl get priorityclass ci-runner-low
   sudo k3s kubectl get validatingadmissionpolicy ci-runner-pod-template ci-listener-secrets
   sudo k3s kubectl -n monitoring get configmap grafana-dashboard-ci-runner grafana-alert-ci-runner
   ```

   每個指令都回 `Error from server (NotFound)`。Grafana 裡也沒有 `CI` 資料夾與那八條規則（經 [`deploy.zh-TW.md`](deploy.zh-TW.md#grafana) 的 port-forward 看 Alerting → Alert rules）。namespace 停在 `Terminating` 超過幾分鐘就停下來查，**不要手動拿掉 finalizer**。
4. 刪 GitHub 上的 scale set：請 repo admin 到每個被服務 repo 的 **Settings → Actions → Runners**，刪掉 `<repo>-push` 與 `<repo>-pr`（這個畫面還沒實測，以 GitHub 實際的按鈕為準）。沒刪的 scale set 在沒有 listener 時不會收 job，只是留在清單上。
5. 在 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 刪掉兩把 PAT，再刪掉 Mac 上的 `inventories/local/ci-runner.vault` 與它的備份。**Secret 刪掉不代表 PAT 失效。**

之後要再裝，從[部署或重新部署](#部署或重新部署)開始，要 listener 的 PAT；listener 啟動時找不到 scale set 會自己建。

移除時也會卸載並刪掉 AppArmor 設定檔 `/etc/apparmor.d/gh-self-runner-runner`；舊版留在主機上的 `/etc/apparmor.d/ci-runner` 也會刪掉。每個設定檔在核心有 AppArmor 且已載入時先卸載，沒有 AppArmor 的主機就跳過卸載。要連 k3s 與觀測元件一起拿掉見 [`deploy.zh-TW.md`](deploy.zh-TW.md#移除)。

## 指令速查

操作當下照著貼的指令。前提、預期輸出與坑在「細節」欄指的那一節。

| 做什麼 | 在哪 | 指令 | 細節 |
| --- | --- | --- | --- |
| 打包 | Mac | `make deploy-bundle && cat bundle/ci-runner-image bundle/ci-tools-image` | [部署或重新部署](#部署或重新部署) |
| dry-run | Mac | `make deploy-runner-check ENV=local` | [部署或重新部署](#部署或重新部署) |
| 把 PAT 存進加密檔 | Mac | `make ci-pat-store FOR=both`（或 `FOR=listener`、`FOR=probe`） | [換 PAT](#換-pat) |
| 部署 | Mac | `make deploy-runner ENV=local` | [部署或重新部署](#部署或重新部署) |
| 進主機 | Mac | `ssh gh-self-runner-arm64@orb` | [CI runner 共用池維運手冊](#ci-runner-共用池維運手冊) |
| 看 listener 的 PAT 雜湊 | 主機 | `sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'` | [換 PAT](#換-pat) |
| 看 Pod 與 CronJob | 主機 | `sudo k3s kubectl -n ci-runners get deploy,cronjob,pods` | [確認健康](#確認健康) |
| 看 listener 最近一小時的事件 | 主機 | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h \| grep -o '"event":"[a-z_]*"' \| sort \| uniq -c` | [確認健康](#確認健康) |
| 看 listener 最近的 log | 主機 | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100` | [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#從症狀找章節) |
| 重啟 listener | 主機 | `sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` | [`troubleshooting.zh-TW.md`](troubleshooting.zh-TW.md#runner-pod-建不起來或卡住) |
| 回退到 GitHub-hosted | Mac | `gh variable set CI_SELF_HOSTED --body false -R <owner>/<repo>` | [回退到 GitHub-hosted](#回退到-github-hosted) |
| 讓 listener 立刻停止分名額 | 主機 | `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0` | [回退到 GitHub-hosted](#回退到-github-hosted) |
| 移除共用池 | Mac | `make remove-runner ENV=local` | [全部移除](#全部移除) |
