# CI runner 共用池維運手冊

適用對象：維護 CI runner 共用池的管理者。會用 SSH、sudo、kubectl 與 `gh`；改 repo variable 與建 fine-grained PAT 要被服務 repo 的 admin。

什麼時候看：部署或升版共用池、準備或更換 GitHub PAT、Grafana 的 CI 告警響了、CI 一直排隊、要調整並行數、要把 CI 暫時退回 GitHub-hosted，或要把整個共用池拿掉時。

加一個 repo 與拿掉一個 repo 見 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)；k3s、觀測元件與打包見 [`deploy.zh-TW.md`](deploy.zh-TW.md)；系統怎麼運作見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

**目前只有 `local` 環境（Mac 上 OrbStack 的 arm64 機器），而且這份手冊的部署步驟還沒在 `local` 上從頭跑通過**：程式與設定已經照 OrbStack 的機器改過，部署驗證排在之後的本機驗收，跑過之後把結果補進這份手冊。

---

## 先看這裡

### 你遇到什麼、照哪一節

| 你遇到什麼或要做什麼 | 照這一節 |
| --- | --- |
| 部署之後確認，或例行巡檢 | 5〈確認健康〉 |
| 改了 `group_vars`、`images/` 或 `ci-scheduler/`，PR 已經合併 | 4〈部署或重新部署〉 |
| 第一次準備 PAT，或要知道 PAT 怎麼交給 playbook | 3〈準備 GitHub token〉 |
| PAT 快到期，或懷疑 PAT 外洩 | 8〈換 token〉；外洩時也看 13 |
| listener 起不來、session 開不了、PAT 失效、runner Pod 一直建不起來，或主機要停機 | 先做 10〈回退到 GitHub-hosted〉讓 CI 能跑，再查 12〈常見故障〉 |
| CI 排隊比平常久，但 listener 還在 | 12〈常見故障〉的〈CI 排隊或並行數不對〉 |
| Grafana 告警「Runner cannot pick up jobs」或「Probe is not running」 | 12〈常見故障〉的〈告警與探測〉 |
| 要同時多跑幾個 job，或主機有壓力時少跑幾個 | 6〈調整並行數〉 |
| runner 版本快被 GitHub 淘汰，或要升 listener 與探測的映像 | 7〈升級 runner 或工具映像〉 |
| 改了 runner 的 Pod 範本、NetworkPolicy 或 k3s 版本，或部署到新的主機 | 9〈跑隔離的自我檢查〉 |
| 把整個共用池拿掉 | 11〈全部移除〉 |

### 共用池怎麼運作

```text
          GitHub（libterty/floci-bedrock-cli-demo-ci 的兩個 scale set：
                  floci-bedrock-cli-demo-ci-push、floci-bedrock-cli-demo-ci-pr）
                    ^                                   ^
   session、long-poll、job 指派             每 5 分鐘對每個 repo 觸發一次 ci-probe.yml
                    |                                   |
ci-listener（Deployment，1 個副本）                ci-probe（CronJob）
                    |
               有 job 才建
                    v
runner Pod（跑完一個 job 就刪，同時最多 20 個）
```

探測觸發的 `ci-probe.yml` 跟一般的 job 一樣排進 scale set，由 listener 建 runner Pod 來跑，所以量得到 runner 接不接得到 job。

被服務的 repo 用 repo variable `CI_SELF_HOSTED` 決定 job 跑在共用池還是 GitHub-hosted。改它不用動叢集，所以回退只要改變數。

### 要先取得同意的動作

| 動作 | 要誰 | 細節 |
| --- | --- | --- |
| 部署到正式主機 | 正式主機還沒到，規則等主機到了再定 | 第 2 節 |
| 改 `CI_SELF_HOSTED`、建或改 PAT | 被服務 repo 的 admin | 第 3、8、10 節 |
| 把共用池服務的 repo 改成 public | 先從共用池拿掉那個 repo | 第 13 節 |

---

## 1. 這件事做什麼

k3s 裡的 namespace `ci-runners` 有一個共用的 runner 池。listener 連著每個被服務 repo 的兩個 scale set（`<repo>-push`、`<repo>-pr`），GitHub 指派 job 之後才建一個 runner Pod，跑完一個 job 就刪。

| 項目 | 說明 |
| --- | --- |
| 服務的 repo | `libterty/floci-bedrock-cli-demo-ci`（private） |
| listener | Deployment `ci-listener`，1 個副本，映像 `gh-self-runner-tools:<12 碼>` |
| runner | 每個 job 一個 Pod，名稱 `<scale set>-<5 碼>`（例如 `floci-bedrock-cli-demo-ci-push-<5 碼>`），映像 `gh-self-runner-runner:<runner 版本>-<12 碼>`；同時最多 20 個，每個 repo 另有上限（預設 3），push 的 job 先拿到名額 |
| 探測 | CronJob `ci-probe`，每 5 分鐘對每個 repo 觸發一次 `ci-probe.yml`，量 runner 接不接得到 job，並對帳真實 job 的排隊時間 |
| 告警與 dashboard | Grafana 的 `CI` 資料夾：告警「Runner cannot pick up jobs」「Probe is not running」「Runner Pod cannot be scheduled」，dashboard「CI runner」。內容由 `make deploy-runner` 放進 `monitoring` 的 ConfigMap，Grafana 的 sidecar 收進去；部署前 Grafana 要先帶 sidecar（`make deploy-observability`） |
| 設定在哪 | `group_vars/all/github_runner.yml`（repo 清單、硬上限、quota、listener 的設定、探測的逾時）；runner 版本在 `group_vars/all/versions.yml` |
| 入口 | 在 Mac 上：部署 `make deploy-runner ENV=local`，dry-run `make deploy-runner-check ENV=local`（不要 PAT） |
| PAT 放在哪 | 叢集的 Secret `ci-listener-pat`、`ci-probe-pat`；Mac 上的 `inventories/local/ci-runner.vault`（ansible-vault 加密，不進版控，要另外備份） |
| 是否可逆 | 可以：回退只要改 repo variable；全部移除照〈全部移除〉 |

**改設定一律走「改 `group_vars` → PR 合併 → 在 Mac 上 dry-run → `make deploy-runner`」。** 不要在叢集裡直接 `kubectl edit` listener 的 ConfigMap 或 Deployment：下次跑 playbook 會被改回去。

---

## 2. 操作的對象

| 做什麼 | 在哪裡 | 誰 |
| --- | --- | --- |
| 改 `group_vars`、開 PR | Mac 上的 clone | 任何人，PR 照一般流程合併 |
| `make deploy-bundle`、`make ci-pat-store`、`make deploy-runner`、`make deploy-runner-check` | Mac 上的 clone（Ansible 經 SSH 連主機） | 有 vault 密碼的管理者 |
| `sudo k3s kubectl` | 主機上：`ssh gh-self-runner-arm64@orb`（`local` 的 OrbStack 機器，看 `inventories/local/hosts.yml` 的 `ansible_user` 與 `ansible_host`） | 主機上有 sudo 的管理者 |
| 建 fine-grained PAT、改 repo variable | GitHub 網頁、Mac 上的 `gh` | 被服務 repo 的 admin |

共用池只部署在 `group_vars/all/github_runner.yml` 的 `github_runner_environments` 列的環境（目前只有 `local`），`deploy_runner.yml` 遇到其他環境會停下。

**最容易弄錯的是參數：`make deploy-bundle` 不帶 `ENV=`，`make deploy-runner` 一定要帶 `ENV=local`。** 不帶 `ENV` 時 make 只列出可用的環境，不跑 Ansible。

---

## 3. 準備 GitHub token

### 要哪兩把

兩把都是 fine-grained PAT，在 repo 擁有者的帳號建，Repository access 只選被服務的 repo（目前是 `floci-bedrock-cli-demo-ci`）：

| token | 加密檔裡的鍵 | 環境變數（沒有加密檔時） | 權限 | 放進叢集的 Secret |
| --- | --- | --- | --- | --- |
| listener | `listener` | `CI_LISTENER_PAT` | Administration：Read and write；Actions：Read-only | `ci-listener-pat` |
| 探測 | `probe` | `CI_PROBE_PAT` | Actions：Read and write；Metadata：Read-only | `ci-probe-pat` |

注意：`actions/scaleset` 接不接受 fine-grained PAT 還沒實測，第一次部署時確認 listener 印出 `reconciled`。

### 把 token 交給 playbook

PAT 存在 Mac 上的加密檔 `inventories/<環境>/ci-runner.vault`。部署時 `deploy_runner.yml` 在 Mac 上解密，經 Ansible 的 SSH 連線送到主機，經 stdin 交給 kubectl 建 Secret，不上命令列、不寫成主機上的檔案。

**PAT 不要貼進聊天室、issue、筆記或任何會留存的地方。** 探測的 PAT 可以觸發與取消被服務 repo 的任何 workflow；listener 的 PAT 可以管理那些 repo 的 runner。

**把 PAT 存進加密檔**（第一次、或換 PAT 時），在 Mac 上 repo 的根目錄：

```bash
make ci-pat-store FOR=both
```

- `FOR` 選存哪一把：`listener`、`probe` 只換那一把，另一把照舊；`both` 兩把存同一個值。兩把不同的 fine-grained PAT 就依序跑 `FOR=listener`、`FOR=probe`。
- `ENV` 不給時存到 `local`；其他環境加 `ENV=<環境>`，那個環境的目錄要已經在 `inventories/` 底下。
- 先問 `GitHub PAT (input is hidden):`，從 GitHub 貼上，前後的空白會去掉；再問 vault 密碼。加密檔還不存在時會再問一次確認，密碼至少 20 個字元。
- 輸入不是 GitHub PAT 的格式（classic 或 fine-grained）時停下，不寫任何東西，也不印出你貼的內容。
- 成功時印 `Stored the <listener, probe> PAT in inventories/local/ci-runner.vault. This file is not committed to git; back it up separately. …`。內容跟加密檔裡一樣時印 `No change: …`，不改檔案。

確認新檔是密文，而且 git 不會追蹤它：

```bash
head -1 inventories/local/ci-runner.vault
git check-ignore inventories/local/ci-runner.vault
```

第一行要是 `$ANSIBLE_VAULT;1.1;AES256`，第二個指令要印出路徑（被 `.gitignore` 擋住）。**把這個檔案備份到 repo 以外的地方**（例如密碼管理工具的附件）；Mac 壞掉時沒有備份，就只能重建 PAT。

**用加密檔裡的 PAT 部署**：

```bash
make deploy-runner ENV=local
```

- 加密檔存在時 make 會加 `--ask-vault-pass`，一開始就問 `Vault password:`。結尾 `failed=0`。設定沒變而重跑時，兩個 Secret 的 server-side apply 每次都算 changed。
- 沒有加密檔、或加密檔裡沒有那一把時，退回環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT`，再沒有就在那一段提示輸入（不回顯）。
- 沒有 listener 的 PAT 就停下，什麼都不改。沒有探測的 PAT 時照常部署 listener，探測那一段印 `[SKIPPED]`，叢集裡已有的探測維持原狀。
- 主機的 sudo 要密碼時加 `ANSIBLE_ARGS=-K`。

---

## 4. 部署或重新部署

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
   | 停在 `Stop when the pool does not fit in the quota` 或 `Stop when the pool exceeds the Pod count of the quota` | 硬上限加 listener 與探測放不進 quota |
   | 停在 `Stop when this inventory is not an allowed environment` | `ENV` 不在 `github_runner_environments` |

   停下來時照訊息處理，不要繞過。
4. 正式跑：`make deploy-runner ENV=local`，細節見〈把 token 交給 playbook〉。結尾 `failed=0`。
5. 照〈確認健康〉檢查。

**listener 重建時，新的 job 會在 GitHub 排隊一段時間。** Deployment 用 `Recreate`，舊的 listener 先收到 SIGTERM、關掉 session，新的再起來，到新的 listener 印出每個 scale set 一筆 `reconciled` 之前，新的 job 留在 GitHub 排隊（要多久沒量過）。已經在跑的 runner Pod 不受影響。

要連 k3s 與觀測元件一起部署時，改跑 `make deploy-site ENV=local`，見 [`deploy.zh-TW.md`](deploy.zh-TW.md)〈部署〉。

---

## 5. 確認健康

第 1 到 6 步在主機上（`ssh gh-self-runner-arm64@orb`），第 7 步在瀏覽器，第 8 步在 Mac 上。

1. 叢集裡的物件：

   ```bash
   sudo k3s kubectl -n ci-runners get deploy,cronjob,pods
   ```

   - `deployment.apps/ci-listener` 是 `1/1`。
   - `cronjob.batch/ci-probe` 的 `SUSPEND` 是 `False`、`LAST SCHEDULE` 在 5 分鐘內。
   - `ci-listener-<雜湊>` 是 `1/1 Running`，`RESTARTS` 沒有一直增加。
   - 有 job 在跑時會看到 `<repo>-push-<5 碼>` 或 `<repo>-pr-<5 碼>` 的 Pod；閒置時沒有 runner Pod 是正常的。
2. listener 最近一小時做了什麼：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h | grep -o '"event":"[a-z_]*"' | sort | uniq -c
   ```

   正常時只有 `slot_granted`、`pod_created`、`job_started`、`job_completed`，偶爾有 `capacity_limit`；listener 剛啟動時另有 `listener_start` 與 `reconciled`。看到 `session_*`、`poll_failed`、`demand_*`、`pod_create_failed`、`pod_*_reclaimed`、`pod_retries_exhausted`，照〈常見故障〉處理。每個事件的意思見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈stdout 事件〉。
3. 每個 scale set 都連上了（listener 啟動時每個印一筆 `reconciled`）：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"reconciled"'
   ```

   要有兩行，`scale_set` 是 `floci-bedrock-cli-demo-ci-push`、`floci-bedrock-cli-demo-ci-pr`。
4. 名額上限有沒有被壓住：

   ```bash
   sudo k3s kubectl -n ci-runners logs deploy/ci-listener | grep '"event":"capacity_limit"' | tail -3
   ```

   最後一行的 `usage_ok` 是 `true`，`to` 在 `capacityMin`（2）與硬上限（20）之間。`to` 停在 2 而且 `usage_ok` 是 `false`，代表 listener 讀不到節點使用率，見〈常見故障〉。
5. 最近一輪探測：

   ```bash
   job=$(sudo k3s kubectl -n ci-runners get jobs --sort-by=.metadata.creationTimestamp -o name | grep ci-probe | tail -1)
   sudo k3s kubectl -n ci-runners logs "$job" | grep -E '"event":"probe_(sample|cycle)"'
   ```

   每個 repo 一筆 `probe_sample`，`result` 是 `success`（`queue_seconds` 在幾十秒內）或 `covered`（最近 10 分鐘內那個 repo 已經有真實 job 在共用池上跑過，這一輪沒探測）；最後一行 `probe_cycle` 的 `failed` 是 0。成功的探測 run 印完樣本就會被刪掉（`probe_run_deleted`），GitHub 的 Actions 列表上看不到是正常的；有 `probe_delete_failed` 只是沒刪成，不影響健康。這一輪還在跑時 log 可能還沒有 `probe_cycle`，等幾分鐘再看。
6. quota 用了多少：

   ```bash
   sudo k3s kubectl -n ci-runners describe resourcequota ci-runners
   ```

   `pods` 的 Used 是「listener 1 個 + 探測 0 或 1 個 + 正在跑或 Pending 的 runner」，不會超過 Hard（預設 22，看 inventory 有沒有覆寫 `github_runner_quota_pods`）。
7. Grafana：照 [`deploy.zh-TW.md`](deploy.zh-TW.md)〈確認已生效〉開 Grafana。
   - **Alerting → Alert rules** 的 `CI` 資料夾裡「Runner cannot pick up jobs」「Probe is not running」「Runner Pod cannot be scheduled」是 Normal（「Job may be stuck (not implemented)」與「Queue time exceeds SLO」是 Paused，正常）。
   - **Dashboards → CI → CI runner** 的「Probe success rate」是 100%。
8. GitHub 上（在 Mac 上）：

   ```bash
   gh api repos/libterty/floci-bedrock-cli-demo-ci/actions/runners --jq '.total_count, (.runners[] | {name, status, busy})'
   ```

   閒置時 `total_count` 是 0；有 job 在跑時列出的 runner 名稱跟主機上的 runner Pod 一一對上。出現不是 `<repo>-push-<5 碼>` 或 `<repo>-pr-<5 碼>` 的名稱，見〈遇到這些情況請停止操作〉。

---

## 6. 調整並行數

並行數由三個數字決定：

- 硬上限（`github_runner_max_runners`，預設 20），所有 repo 合計。
- listener 依節點使用率調的名額上限（在 `capacityMin` 與硬上限之間）。
- 每個 repo 的上限（`perRepoMax` 預設 3，`repoMax` 逐 repo 覆寫，目前沒有覆寫）。一個 repo 實際能用的是它的上限與名額上限取小的；用滿時就算池裡有空名額也不分給它。

| 要改什麼 | 改哪裡（`group_vars/all/github_runner.yml`，或 `inventories/<環境>/group_vars/<環境>.yml` 覆寫；`local` 的覆寫已經有一份） | 能改到多少 |
| --- | --- | --- |
| 同時最多幾個 runner | `github_runner_max_runners` | 至少 1，程式不另設上限。改了要一起改 ResourceQuota（`github_runner_quota_*`），`make check` 與部署前的檢查會算放不放得下 |
| 每個 repo 最多幾個 | `github_runner_listener_settings.perRepoMax`（預設）與 `repoMax`（鍵是 `owner/name`） | 1 到硬上限；`repoMax` 只能寫 listener 管的 repo，寫錯時部署停在 `Check the per-repo slot caps` |
| 主機有壓力時最少保留幾個 | `github_runner_listener_settings.capacityMin` | 0 到硬上限 |
| 什麼算壓力太高 | `memAvailableMinPercent`（可用記憶體低於幾 %）、`cpuMaxPercent`（CPU 使用率高於幾 %） | 0 到 100，暫定 15 與 80 |
| 每 30 秒加減幾個 | `capacityStep` | 暫定 1 |
| PR 等多久就插隊 | `maxWait` | 暫定 `15m` |

步驟：

1. 在 Mac 上改上表的值，`make check`，開 PR、合併。
2. 照〈部署或重新部署〉的第 1、3、4 步部署。dry-run 的 diff 是 ConfigMap `ci-listener-config` 與 Deployment 的 `gh-self-runner/config-sha256` annotation，正式跑會重建 listener。
3. 在主機上確認：

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}'
   ```

   印出的 JSON 是新的值。調低硬上限時，已經在跑的 runner 不會被砍，只是不再分新的名額。

**`local` 的機器資源比預設小。** 預設的 20 個 runner 與 quota 是照一台大主機算的；在 OrbStack 機器上，放不下的 runner Pod 會停在 Pending。計畫在 `local` 的 inventory 覆寫成 2 個 runner 並重算 quota，目前還沒做。

---

## 7. 升級 runner 或工具映像

runner 的自動更新是關的（scale set 設 `DisableUpdate`）。**GitHub 會拒絕太舊的版本**（新版發布後約 30 天內要升，未對照官方文件驗證），過期沒升 runner 就收不到 job。

### 查目前版本什麼時候被淘汰

`registration_deprecates_at` 之後不能再用這個版本註冊，`runtime_deprecates_at` 之後已註冊的 runner 也收不到 job。在 Mac 上用有 repo admin 權限的帳號查（版本是 `group_vars/all/versions.yml` 的 `github_runner_version`）：

```bash
gh api "repos/libterty/floci-bedrock-cli-demo-ci/actions/runners/deprecations/$(awk -F'"' '/^github_runner_version:/ {print $2}' group_vars/all/versions.yml)"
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
4. 照〈部署或重新部署〉打包（第 2 步要看到新的 `gh-self-runner-runner:<新版>-<12 碼>`）、dry-run、部署。
5. 在主機上確認 listener 改用新映像：

   ```bash
   sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}{"\n"}' | grep -o '"runnerImage":"[^"]*"'
   ```

   是第 4 步的名稱。之後新建的 runner Pod 用新映像，舊的 runner Pod 跑完就消失。
6. 下一次 CI 跑完後，在 Mac 上從 job 的 log 確認版本（GitHub 在 Set up job 印出，未實測）：

   ```bash
   gh run view -R libterty/floci-bedrock-cli-demo-ci --log <run id> | grep -m1 'Current runner version'
   ```

listener 把 runner 映像的名稱與 tag 寫進 runner Pod 的環境變數 `GH_SELF_RUNNER_IMAGE`。被服務的 repo 若拿它當快取的 key，換映像之後 key 自動跟著變，不用另外設什麼。

### 升工具映像（listener 與探測）

`ci-scheduler/` 或 `images/ci-tools/Dockerfile` 有改時，照〈部署或重新部署〉打包、dry-run、部署即可，tag 會自動換。在主機上確認：

```bash
sudo k3s kubectl -n ci-runners get deployment/ci-listener cronjob/ci-probe -o wide
```

兩列的 `IMAGES` 都是新的 `gh-self-runner-tools:<12 碼>`，再照〈確認健康〉的第 2 到 5 步檢查。

---

## 8. 換 token

PAT 快到期、或懷疑外洩時做。兩種情況步驟一樣。

1. 準備新的 PAT：照〈要哪兩把〉建。
2. 先記下 listener 目前的 PAT 雜湊，第 5 步用來比對（在主機上）：

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   ```

3. 在 Mac 上照〈把 token 交給 playbook〉把新的 PAT 存進加密檔：同一把就 `make ci-pat-store FOR=both`；兩把不同就依序 `FOR=listener`、`FOR=probe`。存完更新 repo 以外的那份備份。
4. 在 Mac 上 `make deploy-runner ENV=local`。兩個 Secret 會被換掉。
5. 在主機上確認 listener 重建了。Pod 範本的 annotation `gh-self-runner/pat-sha256` 是 listener 的 PAT 的雜湊，換了 PAT 它就變，Deployment 會自動重建 listener（listener 只在啟動時讀一次 PAT）：

   ```bash
   sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'
   sudo k3s kubectl -n ci-runners get pods -l app.kubernetes.io/component=listener
   ```

   第一行跟第 2 步記下的不同，listener Pod 的 `AGE` 是剛才部署的時間。只換了探測的 PAT 時雜湊不變、listener 也不會重建，這是預期的。探測每一輪都是新的 Pod，下一輪就會用新的 PAT。
6. 照〈確認健康〉的第 2、3、5 步確認：有新的 `reconciled`、listener 接得到 job，下一輪探測都是 `success`。
7. 在 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 刪掉舊的 PAT。

**第 7 步不能省：舊的備份裡還有舊 PAT 的密文，有 vault 密碼的人解得開。** 只有在 GitHub 撤銷，舊的 PAT 才會失效。第 5、6 步沒確認 listener 重建、接得到 job 就撤銷，問題會晚一點才出現（`session_open_giving_up` 或 `poll_failed`，CI 一直排隊）。

新的 PAT 部署後 listener 開不了 session 時，先照〈回退到 GitHub-hosted〉讓 CI 能跑，再用舊的 PAT 重跑第 3、4 步。舊的 PAT 撤銷前都還能用。

注意：換 token 這一節還沒演練過。

---

## 9. 跑隔離的自我檢查

`runner-selftest.yml` 在 runner Pod 裡做唯讀的檢查：不是 root、沒有 ServiceAccount token、連不到叢集與內網、DNS 只用公網 nameserver、連得到 GitHub。它放在被服務的 repo，範本是這個 repo 的 [`examples/consumer-workflows/runner-selftest.yml`](../../examples/consumer-workflows/runner-selftest.yml)。

| 項目 | 說明 |
| --- | --- |
| 什麼時候跑 | 改了 runner 的 Pod 範本、NetworkPolicy 或 k3s 版本之後、第一次部署到一台主機之後，以及新 repo 把 `CI_SELF_HOSTED` 設成 `true` 之前 |
| 怎麼觸發 | 從被服務 repo 的預設分支手動觸發 |
| 跑在哪 | `<repo>-push`，例如 `floci-bedrock-cli-demo-ci-push` |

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

   每一行都要是 `ok`。閘道的 443 連不上就換一台主機上連得上的 `IP/port`。
3. 在 Mac 上觸發並等它跑完（值換成第 1 步查到的）：

   ```bash
   repo=libterty/floci-bedrock-cli-demo-ci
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

   最後一行要是 `0 failed`。**有任何 `[FAIL]` 就不要切換或繼續用**，把整段輸出留下來，停下來查。

   `/etc/resolv.conf` 那一項失敗時，趁 runner Pod 還在，在主機上看它的 DNS 設定：`sudo k3s kubectl -n ci-runners get pod -l app.kubernetes.io/component=runner -o jsonpath='{range .items[*]}{.metadata.name} {.spec.dnsPolicy} {.spec.dnsConfig.nameservers}{"\n"}{end}'`，要印出 `None ["1.1.1.1","8.8.8.8"]`。

這個 repo 的共用池還沒跑過自我檢查，第一次跑時把結果補進來。

---

## 10. 回退到 GitHub-hosted

listener 起不來、session 開不了、PAT 失效、runner Pod 一直建不起來，或主機要停機時，先讓 CI 回到 GitHub-hosted，再查原因。不用開 PR，也不用動叢集。以下在 Mac 上做。

1. 請 repo admin 把受影響的 repo 改成 `false`。**改成 `false`，不要刪掉**：上層若有同名的 variable，刪掉之後會改讀上層的值。

   ```bash
   gh variable set CI_SELF_HOSTED --body false -R libterty/floci-bedrock-cli-demo-ci
   ```

2. 取消還在排隊的 run（改變數不會讓已經排隊的 job 重新選 runner）：

   ```bash
   repo=libterty/floci-bedrock-cli-demo-ci
   for id in $(gh run list -R "$repo" --status queued --json databaseId --jq '.[].databaseId'); do
     gh run cancel -R "$repo" "$id"
   done
   ```

   等它們變成 `cancelled` 後，在 PR 頁面重跑，或推一個新的 commit。rerun 仍帶著舊的 scale set 標籤而一直排隊時，改用新的觸發。
3. 確認新的 run 跑在 GitHub-hosted：

   ```bash
   gh api repos/libterty/floci-bedrock-cli-demo-ci/actions/runs/<run id>/jobs --jq '.jobs[] | {name, runner_name}'
   ```

   `runner_name` 是 `GitHub Actions <數字>` 這類名稱。
4. 照〈常見故障〉查原因。修好之後照〈確認健康〉的第 1 到 4 步檢查 listener，再把 `CI_SELF_HOSTED` 改回 `true`，然後看下一輪探測。

**回退期間探測也跑在 `ubuntu-latest`，它的 `success` 證明不了共用池修好了**，「Runner cannot pick up jobs」告警在回退期間也不會響；探測每輪還會花 GitHub-hosted 的分鐘數。

### 讓 listener 立刻停止分名額

要讓 listener 立刻停止分名額（例如它在亂建 Pod），在主機上 `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0`。這是暫時的：下一次 `make deploy-runner` 會改回 1 個副本。

---

## 11. 全部移除

要把整個共用池拿掉時做。只拿掉一個 repo 見 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md)。

1. 先照〈回退到 GitHub-hosted〉把每個被服務 repo 的 `CI_SELF_HOSTED` 改成 `false`，不然移除之後 job 會一直排隊。
2. 在 Mac 上：

   ```bash
   make remove-runner ENV=local
   ```

   移除不用 PAT，不讀加密檔，也不問 vault 密碼。playbook 會刪掉整個 `ci-runners` namespace（最多等 300 秒），再刪 PriorityClass `ci-runner-low`、admission 規則 `ci-runner-pod-template` 與 `ci-listener-secrets` 和它們的 binding、ClusterRole 與 ClusterRoleBinding `ci-listener-node-stats`。接著印出 `[WARNING]`，提醒 GitHub 上的 scale set 還在，並指到這一節的第 4 步。最後清 Grafana 裡 CI 的內容：先把五條告警規則刪掉並確認 Grafana 已經沒有（最多等 2 分鐘），才刪告警與 dashboard 的 ConfigMap，等 dashboard 消失（最多 1 分鐘）後刪空的 `CI` 資料夾。這一步在最後做，Grafana 有狀況時共用池已經刪乾淨，修好之後重跑同一個指令就好。Grafana 不存在時只印 `[WARNING]` 跳過；`CI` 資料夾裡還有別人放的東西時不刪，只印 `[WARNING]`；Grafana 還是沒有 sidecar 的舊版時停下，先跑 `make deploy-observability ENV=local` 升級，再重跑 `make remove-runner ENV=local`。
3. 在主機上確認叢集裡沒有留下東西：

   ```bash
   sudo k3s kubectl get namespace ci-runners
   sudo k3s kubectl get priorityclass ci-runner-low
   sudo k3s kubectl get validatingadmissionpolicy ci-runner-pod-template ci-listener-secrets
   sudo k3s kubectl -n monitoring get configmap grafana-dashboard-ci-runner grafana-alert-ci-runner
   ```

   每一行都是 `Error from server (NotFound)`。Grafana 裡也沒有 `CI` 資料夾與那五條規則（port-forward 看 Alerting → Alert rules，做法見 [`deploy.zh-TW.md`](deploy.zh-TW.md)〈Grafana〉）。namespace 停在 `Terminating` 超過幾分鐘就停下來查，**不要手動拿掉 finalizer**。
4. 刪 GitHub 上的 scale set：請 repo admin 到每個被服務 repo 的 **Settings → Actions → Runners**，刪掉 `<repo>-push` 與 `<repo>-pr`（這個畫面還沒實測，以 GitHub 實際的按鈕為準）。沒刪的 scale set 在沒有 listener 時不會收 job，只是留在清單上。
5. 在 GitHub 的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 刪掉兩把 PAT，再刪掉 Mac 上的 `inventories/local/ci-runner.vault` 與它的備份。**Secret 刪掉不代表 PAT 失效。**

之後要再裝，從〈部署或重新部署〉開始，要 listener 的 PAT；listener 啟動時找不到 scale set 會自己建。

主機上有舊版留下的 AppArmor 設定檔 `/etc/apparmor.d/ci-runner` 時，`absent` 會一起刪掉（核心裡載入過就先卸載）。要連 k3s 與觀測元件一起拿掉見 [`deploy.zh-TW.md`](deploy.zh-TW.md)〈移除〉。

---

## 12. 常見故障

先在主機上看 listener 的 log 與 Pod 的狀態：

```bash
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --previous --tail=50
sudo k3s kubectl -n ci-runners get events --sort-by=.lastTimestamp | tail -20
```

第二行是 listener 重啟過時，看上一次為什麼結束。再依症狀找下面哪一張表：

| 你看到的 | 去哪一張表 |
| --- | --- |
| listener 在 `CrashLoopBackOff`、一直重啟，或重啟後不接 job | 〈listener 起不來或一直重啟〉 |
| CI 排隊比平常久、某個 repo 一直排隊、只開得出 2 個 runner | 〈CI 排隊或並行數不對〉 |
| runner Pod 停在 `Pending`、`Terminating`、`ErrImageNeverPull`，或 log 有 `pod_create_failed` | 〈runner Pod 建不起來或卡住〉 |
| Grafana 告警響了、探測失敗 | 〈告警與探測〉 |
| job 在 runner 上失敗、在 GitHub-hosted 成功 | 〈job 在 runner 上失敗〉 |

### listener 起不來或一直重啟

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| listener 重啟後一兩分鐘內沒有接 job，log 有 `session_conflict_retry` | 上一個 listener 沒關 session 就結束（OOM kill、節點重開、強制刪 Pod），GitHub 約 75 秒內拒絕同一個 scale set 開新的 session（409） | 等。listener 從 5 秒開始加倍重試、最長間隔 30 秒，通常 75 秒左右就會出現 `reconciled`。超過 5 分鐘還在 `session_conflict_retry`，照〈回退到 GitHub-hosted〉並留下 log |
| listener 在 `CrashLoopBackOff`，`--previous` 的 log 有 `session_open_giving_up`，或最後一行是 `listener: open session for ...` | 409 以外的開 session 錯誤：PAT 無效、過期、被撤銷，或少了 Administration 寫入 | 錯誤訊息裡有 GitHub 回的狀態碼。401 是 PAT 失效、403 是權限不夠：照〈換 token〉換一把對的 |
| listener 在 `CrashLoopBackOff`，`--previous` 的最後一行是 `listener: get scale set ...` 或 `listener: create scale set ...` | 啟動時找或建 scale set 失敗，最常見是 PAT 在某個 repo 沒有 Administration 寫入（例如剛加的 repo）。這種失敗不會印 `session_open_giving_up` | 看錯誤裡的 scale set 名稱與狀態碼，照〈要哪兩把〉補權限或 repo，再〈換 token〉 |
| listener 在 `CrashLoopBackOff`，`--previous` 的最後一行是 `listener: token file /run/ci-listener-pat/token is empty`、`listener: read token: ...` 或 `listener: parse config ...` | Secret `ci-listener-pat` 是空的或掛不進來，或 ConfigMap 有程式不認得的鍵 | PAT：照〈把 token 交給 playbook〉重跑 `make deploy-runner ENV=local`。ConfigMap：確認 `github_runner_listener_settings` 只有 spec 列的那幾個鍵 |
| log 一直有 `poll_failed`，最後一筆 `fatal: true`，listener 重啟 | 同一個 session 的 long-poll 連續失敗 6 次（GitHub 或網路出問題、session 被 GitHub 丟掉） | 重啟本身就是修法。一直重複時在主機上 `curl -sS -o /dev/null -w '%{http_code}\n' https://api.github.com` 確認連得到 GitHub，再看 [GitHub Status](https://www.githubstatus.com/) |

### CI 排隊或並行數不對

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| job 排隊比平常久，log 有 `demand_rate_limited` | REST 額度剩不到 100，或 GitHub 回 429、帶 rate limit 訊號的 403；listener 暫停查詢到重設時間（最長 1 小時）。fine-grained PAT 的額度算在建立者帳號的每小時 5000 次裡，跟他自己呼叫 GitHub API 共用 | 在 Mac 上用同一個帳號查 `gh api rate_limit --jq .resources.core`，`remaining` 很低就是這個原因，`reset` 是恢復的 Unix 時間。暫停超過 5 分鐘後，連已經分出、GitHub 還沒指派的名額也會收回（`demand_snapshot_expired`）。要獨立的額度只能改用 GitHub App |
| log 一直有 `demand_read_failed`，CI 一直排隊，listener 沒有停 | PAT 少了 Actions 讀取，或 Repository access 沒選到那個 repo（REST 回 403 或 404） | 看 `error` 欄的狀態碼與 `repo`。照〈要哪兩把〉補權限或 repo，〈換 token〉 |
| `capacity_limit` 停在 `to: 2`、`usage_ok: false`，只開得出 2 個 runner | listener 讀不到節點使用率：主機換了 IP（NetworkPolicy 與 `kubeletUrl` 還是舊的 IP）、kubelet 的 10250 不通，或讀不到 Node 物件（ClusterRole `ci-listener-node-stats` 少了 nodes 的 `get`） | `sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}'` 的 `kubeletUrl`，跟 `hostname -I` 的第一個比。不同就重跑 `make deploy-runner ENV=local` |
| `capacity_limit` 在 `to: 2` 與更高之間來回，`usage_ok: true` | 節點的可用記憶體低於 15% 或 CPU 使用率高於 80%，listener 照設計讓路 | 不是故障。要調門檻照〈調整並行數〉 |
| listener 健康、`slot_granted` 也有，但某個 repo 的 job 一直排隊 | 那個 repo 的 workflow 的 `runs-on` 寫錯（不是 `<repo>-push` 或 `<repo>-pr`），或那個 repo 不在 listener 的設定裡 | 看排隊中 job 的 `labels`：`gh api repos/libterty/<repo>/actions/runs/<run id>/jobs --jq '.jobs[] \| {name, status, labels}'`，跟 `reconciled` 的 `scale_set` 比 |
| PR 的 job 比 push 的等很久 | listener 照設計先給 push；PR 等超過 `maxWait`（15 分鐘）才會插隊 | 不是故障。`slot_granted` 的 `priority` 0 是 push、1 是 PR |
| 某個 repo 的 job 一直排隊，池裡卻還有空名額，log 有 `slot_repo_capped` | 那個 repo 已經用滿自己的上限（預設 3），照設計不再分給它 | 不是故障。CI dashboard〈Slots per repo (held and cap)〉看佔用與上限。要調上限照〈調整並行數〉 |

### runner Pod 建不起來或卡住

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| runner Pod 停在 `Pending`，10 分鐘後被刪，log 有 `pod_pending_reclaimed` | Pod 已經排上節點，但起不來：通常是 `jit-<Pod>` 的 Secret 沒建成，或映像不在 | `sudo k3s kubectl -n ci-runners describe pod <Pod>` 的 Events |
| runner Pod 停在 `Pending` 不會被刪，Events 是 `FailedScheduling`、`Insufficient memory` 或 `Insufficient cpu`；超過 30 分鐘時 log 有 `pod_unschedulable`，告警「Runner Pod cannot be scheduled」Firing | 節點的 requests 放不下。listener 不回收這種 Pod，它等到有空間就自己排上去。`local` 的機器小，預設的 20 個名額本來就放不下 | 偶爾出現不用處理。同一個 Pod 一直排不上、或節點明明有空間：`describe pod` 看 `FailedScheduling` 的原因，不是資源不足就是範本出錯，停下來查。要讓它馬上消失就刪掉那個 Pod，GitHub 那邊的 job 會等下一個 runner |
| log 有 `pod_retries_exhausted`，那個 scale set 不再建 Pod | 那個 scale set 連續 3 個 Pod 是 Failed 或卡在 Pending | 先從這張表找出 Pod 失敗的原因並修好。修好後重啟 listener 會清掉這個計數：`sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` |
| log 有 `pod_create_failed`，`error` 是 `create secret jit-...` 加上 admission 的訊息（`The listener may only ...`） | listener 要寫的 Secret 不符合 `ci-listener-secrets`（名稱不是 `jit-` 開頭或型別不是 `Opaque`）。正常的 listener 不會這樣 | 停下來查：代表 `ci-scheduler/internal/kube/pod.go` 跟 admission 規則不一致，或有東西用 listener 的身分在寫 Secret |
| log 有 `pod_create_failed`，`error` 是 admission 的訊息（`Pods created by the listener ...` 或 `The ... of Pods created by the listener ...`） | listener 要建的 Pod 不符合 admission 規則。最常見是 `The image of Pods created by the listener must be the runner image ...`：打包後只部署了一半，listener 的 `runnerImage` 跟 admission 規則的映像不一樣 | 重跑 `make deploy-runner ENV=local`，兩邊會一起換成 `bundle/ci-runner-image` 的值。其他訊息代表 `pod.go` 的範本跟 admission 規則不一致，停下來查 |
| log 有 `pod_create_failed` 帶 `quota_rejected: true` | ResourceQuota 滿了。正常情況硬上限加 listener 與探測剛好放得下，滿了代表 namespace 裡有多出來的 Pod（例如卡在 Terminating 的 runner） | `sudo k3s kubectl -n ci-runners describe resourcequota ci-runners` 與 `get pods`。卡在 `Terminating` 的見下一列 |
| runner Pod 卡在 `Terminating` 很久，佔著名額 | listener 不會強制刪除 Terminating 的 Pod，它一直算佔用 | 先確認那個 job 在 GitHub 上已經結束（`gh run view`）。結束了才在主機上 `sudo k3s kubectl -n ci-runners delete pod <Pod> --grace-period=0 --force` |
| runner Pod 是 `ErrImageNeverPull` | runner 映像不在 containerd 裡：打包後沒有跑 `make deploy-runner` 匯入 | `sudo k3s crictl images \| grep gh-self-runner-runner` 有沒有 `bundle/ci-runner-image` 那個 tag。重跑 `make deploy-runner ENV=local` |

### 告警與探測

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 告警「Runner cannot pick up jobs」Firing，探測的 `result` 是 `timeout` | runner 接不到探測 job：listener 有問題，或 job 在排隊 | 照〈listener 起不來或一直重啟〉與〈CI 排隊或並行數不對〉查 listener。探測 job 走 push 那一級，只有名額全被佔滿 15 分鐘以上才會因為排隊而逾時 |
| 告警「Probe is not running」Firing | 20 分鐘內沒有 `probe_cycle`：CronJob 不在（部署時沒給探測的 PAT，playbook 印了 `[SKIPPED]`）、Pod 起不來、log 沒進 Loki，或探測一輪還沒跑完（每個 repo 最多等 15 分鐘） | 「Runner cannot pick up jobs」也在響時，先照那一列查 listener。只有這條在響時，`sudo k3s kubectl -n ci-runners get cronjob/ci-probe` 與 `sudo k3s kubectl -n ci-runners get pods -l app.kubernetes.io/component=probe`。沒有 CronJob 就確認加密檔裡有探測的 PAT（沒有就 `make ci-pat-store FOR=probe`），再重跑 `make deploy-runner ENV=local`；Pod 有在跑就看 Alloy |
| 探測的 `result` 是 `dispatch_failed`，`http_status` 是 404 或 422 | 那個 repo 的預設分支上沒有 `ci-probe.yml`，或 `github_runner_probe_refs` 指到不存在的分支 | `gh api 'repos/libterty/floci-bedrock-cli-demo-ci/contents/.github/workflows/ci-probe.yml?ref=main' --jq .name`。沒有就照 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) 補上 |
| 探測的 `result` 是 `dispatch_failed`，`http_status` 是 401 或 403 | 探測的 PAT 失效或少了 Actions 寫入 | 照〈換 token〉換掉（探測不用重啟） |

### job 在 runner 上失敗

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 某個 job 在 runner 上紅、在 GitHub-hosted 綠 | runner 映像缺了 `ubuntu-latest` 預裝的工具，或工具版本不同；runner Pod 裡也沒有 docker | 看 log 找 `command not found`。照 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) 補上；要 `docker run` 的 job 留在 `ubuntu-latest` |
| job 被 OOM kill 而失敗 | 那個 job 用超過 2Gi。Memory QoS 會先在約 1.9Gi 拖慢它，但超過 `memory.max` 仍會被殺 | 重跑。常發生就評估調高每個 Pod 的上限，要一起改 `pod.go` 與 `github_runner_pod_resources`，同樣受 quota 總額限制 |
| job 在 runner 上查不到 DNS | runner Pod 只用 `1.1.1.1`、`8.8.8.8`，主機連不到這兩個的 53 | 在主機上 `dig @1.1.1.1 github.com` 與 `dig @8.8.8.8 github.com`。都查不到是網路擋了對外的 DNS |
| job 查不到內網的主機名稱或叢集的 Service | runner 用公網 DNS、NetworkPolicy 擋掉所有私有網段，這是設計 | 不用修。CI 的 job 不該連內網或叢集裡的服務 |

---

## 13. 遇到這些情況請停止操作

- 有人要把共用池服務的 repo 改成 public。先照 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) 從共用池拿掉，再改。部署時的 private 檢查只在跑 `make deploy-runner` 那一刻有效，之後才改成 public 不會被擋。
- 隔離的自我檢查有任何一項 `[FAIL]`，卻有人要繼續用共用池或把 `CI_SELF_HOSTED` 設成 `true`。
- 有人要讓 runner 上的 job 用 secret、`write` 權限、docker 或跑部署。
- PAT 被貼到聊天室、issue 或其他留存的地方。立刻在 GitHub 撤銷那把 PAT，照〈換 token〉換新，並請 repo admin 到 **Settings → Actions → Runners** 確認沒有多出不認得的 runner 或 scale set。
- `ci-runner.vault` 出現在 `git status` 的待 commit 清單，或有人要把它 `git add -f` 進來。
- GitHub 上出現不是 `<repo>-push-<5 碼>`、`<repo>-pr-<5 碼>` 的 runner，或主機上沒有對應 Pod 的 runner 是 `online`。
- `ci-runners` 裡出現 `ci-listener-pat`、`ci-probe-pat`、`jit-<runner Pod>` 以外的 Secret。
- 要手動拿掉 namespace 的 finalizer，或手動改 admission 規則。

停下來後把指令、完整輸出與 `git log --oneline -1` 留下來，開一個 Bug issue。

---

## 14. 指令速查

操作當下照著貼的指令。前提、預期輸出與坑在各節，「細節」欄指過去。

| 做什麼 | 在哪 | 指令 | 細節 |
| --- | --- | --- | --- |
| 打包 | Mac | `make deploy-bundle && cat bundle/ci-runner-image bundle/ci-tools-image` | 第 4 節 |
| dry-run | Mac | `make deploy-runner-check ENV=local` | 第 4 節 |
| 把 PAT 存進加密檔 | Mac | `make ci-pat-store FOR=both`（或 `FOR=listener`、`FOR=probe`） | 第 3、8 節 |
| 部署 | Mac | `make deploy-runner ENV=local` | 第 3、4 節 |
| 進主機 | Mac | `ssh gh-self-runner-arm64@orb` | 第 2 節 |
| 看 listener 的 PAT 雜湊 | 主機 | `sudo k3s kubectl -n ci-runners get deployment ci-listener -o jsonpath='{.spec.template.metadata.annotations.gh-self-runner/pat-sha256}{"\n"}'` | 第 8 節 |
| 看 Pod 與 CronJob | 主機 | `sudo k3s kubectl -n ci-runners get deploy,cronjob,pods` | 第 5 節 |
| 看 listener 最近一小時的事件 | 主機 | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=1h \| grep -o '"event":"[a-z_]*"' \| sort \| uniq -c` | 第 5 節 |
| 看 listener 最近的 log | 主機 | `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100` | 第 12 節 |
| 重啟 listener | 主機 | `sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` | 第 12 節 |
| 回退到 GitHub-hosted | Mac | `gh variable set CI_SELF_HOSTED --body false -R libterty/floci-bedrock-cli-demo-ci` | 第 10 節 |
| 讓 listener 立刻停止分名額 | 主機 | `sudo k3s kubectl -n ci-runners scale deployment/ci-listener --replicas=0` | 第 10 節 |
| 移除共用池 | Mac | `make remove-runner ENV=local` | 第 11 節 |
