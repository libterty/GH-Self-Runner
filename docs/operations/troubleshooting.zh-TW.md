[English](./troubleshooting.md) | **繁體中文**

# 疑難排解

適用對象：部署停下來、結果不對，或共用池出狀況的管理者。表格每一列是一個症狀、真正的原因，以及怎麼確認與怎麼修。

修法指到的步驟在 [`deploy.zh-TW.md`](deploy.zh-TW.md) 與 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md)。查原因的這段時間 CI 被卡住時，先照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#回退到-github-hosted) 把 CI 退回 GitHub-hosted。碰到[遇到這些情況請停止操作](#遇到這些情況請停止操作)列的情況，先停下來。

## 從症狀找章節

共用池的問題，先在主機上（`ssh gh-self-runner-arm64@orb`）看 listener 的 log 與 Pod 的狀態：

```bash
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --tail=100
sudo k3s kubectl -n ci-runners logs deploy/ci-listener --previous --tail=50
sudo k3s kubectl -n ci-runners get events --sort-by=.lastTimestamp | tail -20
```

第二個指令在 listener 重啟過時，看上一次為什麼結束。再依症狀找下面哪一節：

| 症狀 | 哪一節 |
| --- | --- |
| `make deploy-site` 在動主機之前就停下 | [preflight](#preflight) |
| `make deploy-bundle` 停下、匯入映像停下，或 Pod 出現 `ErrImageNeverPull` | [打包與匯入映像](#打包與匯入映像) |
| k3s 起不來、拒絕降版，或第二次部署仍有變更 | [主機與 k3s](#主機與-k3s) |
| `deploy-observability` 拒絕某個 chart、CI dashboard 顯示 No data、`make deploy-runner` 停在舊的 `CI` 資料夾，或 `make remove-runner` 一直要求先升級 Grafana | [觀測元件](#觀測元件) |
| listener 在 `CrashLoopBackOff`、一直重啟，或重啟後不接 job | [listener 起不來或一直重啟](#listener-起不來或一直重啟) |
| CI 排隊比平常久、某個 repo 一直排隊，或開出來的 runner 比預期少 | [CI 排隊或並行數不對](#ci-排隊或並行數不對) |
| runner Pod 停在 `Pending`、`Terminating`、`ErrImageNeverPull`，或 log 有 `pod_create_failed` | [runner Pod 建不起來或卡住](#runner-pod-建不起來或卡住) |
| Grafana 告警響了、對帳回報缺漏，或 `make deploy-runner` 停在刪舊探測 | [告警與對帳](#告警與對帳) |
| `make deploy-runner` 停下來、訊息提到 AppArmor 或 `apparmor_parser`，或有 AppArmor 的主機重開機後 runner Pod 起不來 | [主機與 k3s](#主機與-k3s)、[runner Pod 建不起來或卡住](#runner-pod-建不起來或卡住) |
| job 在 runner 上失敗、在 GitHub-hosted 成功 | [job 在 runner 上失敗](#job-在-runner-上失敗) |

## preflight

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 停在 `Check that the inventory is inventories/<env>/ of this repository` | inventory 檔案不在這個 clone 的 `inventories/<環境>/` 底下：`ansible-playbook -i` 指到別處的複本，或 `inventories/<環境>` 是指向別的目錄的 symlink | 用 `make deploy-* ENV=<環境>` 跑，它用的是 `inventories/<環境>/hosts.yml`。訊息最後的 `Valid environments here:` 會列出找到的環境 |
| 停在 `Check that the environment name can be a group name` | 目錄名稱不符合 `^[a-z][a-z0-9_]*$`，例如有連字號或大寫字母 | 把目錄與它的 `group_vars/<環境>.yml` 改成以字母開頭、只有小寫字母、數字與 `_` 的名稱，`hosts.yml` 的 group 也跟著改 |
| 停在 `Check that the environment has its group_vars file` | 缺 `inventories/<環境>/group_vars/<環境>.yml`：複製來的環境裡這個檔案還是舊名稱（例如 `server.yml`），或 `ansible-playbook -i` 指到沒有這個檔案的目錄。`ENV=` 打錯會更早在 Makefile 就停下 | 拿這個目錄跟訊息裡的 `Valid environments here:` 對照。新環境照[加一個環境](deploy.zh-TW.md#加一個環境)做 |
| 停在 `Check that the host is in the group named after its environment` | `hosts.yml` 的主機直接放在 `all.hosts`，或放在別的 group（例如複製來的環境還是 `server`），所以 `group_vars/<環境>.yml` 沒有載入 | 照 `hosts.example.yml` 把主機移到 `all.children.<環境>.hosts` 底下 |
| `deploy_runner.yml` 停在 `Check each repo in the list` | `github_runner_repos` 是空的（`group_vars/all/github_runner.yml` 的預設值是 `[]`），或有一筆的 `name`、`url` 不合格。清單只設在不進版控的 `inventories/<環境>/host_vars/<主機>.yml` | 照 [repo 清單](../configuration/inventory.zh-TW.md#repo-清單) 把被服務的 repo 加進那個檔案 |
| 停在 `Check the values every host must set` | `host_arch` 不是 `bundle_host_archs` 裡的值、`image_arch` 不是 `amd64` 或 `arm64`，或 `lgtm_min_free_gb` 不是數字 | 看 `group_vars/<環境>.yml`、`host_vars` 與 `-e` 傳的值 |
| 停在 `Check that the host has the CPU architecture host_arch says` | 主機實際的架構跟 `host_arch` 不符：`group_vars/<環境>.yml` 寫錯，或連到了別台主機 | 在主機上跑 `uname -m`（`aarch64` 是 arm64、`x86_64` 是 amd64），跟訊息裡的 `host_arch` 比 |
| 停在 `Stop when there is not enough free disk space for the observability stack` | local-path 目錄 `/var/lib/rancher/k3s/storage` 所在的檔案系統剩不到 `lgtm_min_free_gb`（預設 25 GB）。這時什麼都還沒改 | 在主機上跑 `df -h /var/lib/rancher/k3s`。清出空間，或確認空間夠之後在 `group_vars/<環境>.yml` 調低 `lgtm_min_free_gb`（`local` 是 10） |

## 打包與匯入映像

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| `make deploy-bundle` 停在 `Check that the tools the bundle needs are installed` | Mac 上少了 skopeo、docker（含 buildx）或 helm | 跑 `make doctor`，照它印的指令裝 |
| 匯入停在「`<bundle_dir>` or the SHA256SUMS in it does not exist, or is writable by group or other」 | 沒打包，或有人改過 `bundle/` 的權限，或打包中途失敗 | 確認沒有別人動過 `bundle/`，`chmod -R go-w bundle` 後重跑 `make deploy-bundle` |
| 停在「The digest of `<映像>` in containerd is "…", but images.yml pins …」 | containerd 裡的映像不是釘的那一個。訊息說已經把它刪掉了 | 重跑同一支 playbook 會重新匯入。還是不符，就是 `images.yml` 的 digest 釘成多平台 index，要改成 amd64 的 manifest |
| Pod 停在 `ErrImageNeverPull` | 映像沒匯入（例如改了版本卻沒重新打包），或 containerd 少了 `repository@digest` 這筆名稱 | 跑 `sudo k3s crictl images --digests`，看有沒有那個映像、DIGEST 欄是不是 `<none>`。重跑 `make deploy-bundle` 與對應的 `make deploy-*` |

## 主機與 k3s

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| `deploy-k3s` 之後 k3s 起不來，或系統 Pod 停在 `CreateContainerError`，訊息有 `seccomp is not supported` | 裝到的是 amd64 的 k3s，在 arm64 的機器上被 Rosetta 轉譯執行。通常是單獨跑了 `make deploy-k3s`（沒有 preflight），而主機不在 `local` 這個 group，`host_arch` 停在預設的 `amd64` | 在主機上跑 `file /usr/local/bin/k3s`，是 x86-64 就是這個原因。照 `hosts.example.yml` 把主機放進 `local` 的 group，再跑 `make deploy-site ENV=local`，讓 preflight 先核對架構 |
| 停在 `Stop when the installed k3s is newer than the target` | 主機上的 k3s 比 `k3s_version` 新：k3s 只升不降 | 確認 `versions.yml` 的版本。真的要降版，先照 [`deploy.zh-TW.md`](deploy.zh-TW.md#移除) 拿掉 k3s |
| 部署等 node Ready 等到停下：在 `Wait until the node is Ready` 等了大約 5 分鐘，停在 `Stop because the node did not become Ready` | k3s 或它的 kubelet 起不來，或 node 註冊了卻一直 NotReady。括號裡是 kubectl wait 最後一次的訊息：`no matching resources found` 是 node 從沒註冊（通常是 kubelet 沒起來）；`timed out waiting for the condition` 是 node 註冊了但 NotReady；`connection to the server 127.0.0.1:6443 was refused` 是 k3s 的 API server 本身沒在跑，常是因為 k3s 在重啟 | 看失敗訊息正上方 `Show why the node did not become Ready` 的輸出。`SubState=auto-restart` 加上偏高的 `NRestarts` 代表 k3s 一直崩潰重啟，錯誤行通常會寫出原因（例如 `Failed to start ContainerManager`）。要看更多行，在主機上跑 `sudo journalctl -u k3s -n 500 --no-pager`。有開 Memory QoS 的話，先照 [`deploy.zh-TW.md`](deploy.zh-TW.md#開關-kubelet-的-memory-qos) 排除它 |
| `deploy-observability` 停在「k3s is not Ready yet, or … is missing」 | `deploy-k3s` 還沒跑過或沒跑完 | 先跑 `make deploy-k3s ENV=local`，或用 `make deploy-site ENV=local` 照順序全部跑 |
| 第二次 `deploy-site` 除了兩個 PAT 的 Secret 之外還有 `changed` | 某個 task 每次都改東西，或主機上有人手動改過 | 看哪些 task 是 `changed`。`kube` 套用的 manifest 會先 `kubectl diff`，有差才 apply，所以那裡有 changed 代表叢集裡的物件真的跟 render 出來的不同 |
| `make deploy-runner` 停下來，說要裝 `apparmor` 套件 | 主機的核心有 AppArmor（`/sys/kernel/security/lsm` 列有 `apparmor`），但沒有 `apparmor_parser`。部署在改動主機之前就停了 | 在主機上跑 `sudo apt-get install apparmor`，用 `command -v apparmor_parser` 確認，再重跑 `make deploy-runner ENV=<環境>` |
| `make deploy-runner` 停在載入設定檔，並印出 `apparmor_parser` 的輸出 | `apparmor_parser` 拒絕了 `/etc/apparmor.d/gh-self-runner-runner`：repo 裡的檔案有錯，或主機上的檔案被人手動改過。載入之後的步驟都還沒做（沒有改 listener 設定、admission 規則或 Pod） | 看訊息指到哪一行。主機上手動改過的檔案，下一次部署會換掉。repo 裡的檔案有錯就開 PR 修。k3s 升級後照[主機的 k3s 變更之後](runner-pool.zh-TW.md#主機的-k3s-變更之後)做。然後重跑 `make deploy-runner ENV=<環境>` |

**注意：不要對整個 `/var/lib/gh-self-runner/manifests` 目錄跑 `kubectl apply -f`。** 除了現行的檔案，目錄裡還留著先前 run 的過期檔案（例如只有 `deleteRules` 的告警 manifest、舊的 dashboard 檔），套用會蓋掉或刪掉叢集上的現行物件。要手動套用時，一次套用一個現行的檔案：`sudo k3s kubectl apply --server-side --force-conflicts --field-manager=gh-self-runner -f <檔案>`，旗標與 role 相同。

server-side apply 這次改動之後，第一次 `deploy-site` 或 `deploy-observability` 對物件還是 client-side apply 狀態的 manifest 會回報一次 `changed`，那是一次性的遷移，下一次 run 回報無變更。

## 觀測元件

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 停在「The existing `<release>` is …, which is newer than the target …; no downgrade」 | 叢集裡的 chart 比 `versions.yml` 的 `lgtm_charts` 新 | 確認 `versions.yml`。不會降版：要嘛把版本改回新的，要嘛照 [`deploy.zh-TW.md`](deploy.zh-TW.md#拿掉觀測元件) 拿掉觀測元件再裝 |
| 停在「Cannot read the version of the existing chart for `<release>`」 | `helm list` 回報的 chart 名稱不是 `<名稱>-<x.y.z>`，可能是別人裝的同名 release | 在主機上跑 `sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -n monitoring`，確認是誰裝的 |
| `make deploy-runner` 停在「Stop when Grafana has CI folders from an earlier version」，訊息是「Grafana already has N other top folders titled CI: <uids>」 | 從讓 Grafana 依標題建 `CI` 資料夾的版本升級上來，那時有時會建兩個（[#82](https://github.com/libterty/GH-Self-Runner/issues/82)）。共用池已經部署好，CI 的 dashboard 與規則沒動 | 每台主機做一次。1. 在主機上刪掉兩份 ConfigMap，讓 sidecar 拿掉舊檔案：`sudo k3s kubectl -n monitoring delete configmap grafana-dashboard-ci-runner grafana-alert-ci-runner`。dashboard 大約一分鐘內消失；規則會留著，因為檔案不見時 Grafana 不刪 provisioning 建的規則。2. 在 Grafana 裡（照 [`deploy.zh-TW.md`](deploy.zh-TW.md#grafana) 開 port-forward），到 **Dashboards** → 該資料夾 → **Folder actions** → **Delete**，連同裡面的告警規則刪掉訊息列出的每個資料夾。3. 重跑 `make deploy-runner ENV=<環境>`：它會建 `gh-self-runner-ci` 資料夾，把 dashboard 與規則放進去。還沒在實際部署上驗過 |
| CI dashboard 每一格都是 No data | listener 與對帳的 log 沒進 Loki：Alloy 沒在跑，或共用池還沒部署 | `sudo k3s kubectl -n monitoring get pods`；在 Explore 選 Loki 查 `{namespace="ci-runners"}` |
| `make remove-runner` 一直停在「Run make deploy-observability ENV=<env> to upgrade Grafana first」，但 `make deploy-observability` 回報 `changed=0` | 有人直接在線上的 Grafana Deployment 拿掉 sidecar（例如用 `kubectl patch`），沒動 helm release。role 比對 release 的 values 決定要不要升級，不看線上的 Deployment，所以不會補回來 | 重新套用**目前**的 release revision（直接跑 `helm rollback grafana` 會退回上一個 revision，那可能正是沒有 sidecar 的舊版）。在主機上跑：`REV=$(sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml status grafana -n monitoring -o json \| python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])') && sudo /var/lib/gh-self-runner/bin/helm --kubeconfig /etc/rancher/k3s/k3s.yaml rollback grafana "$REV" -n monitoring --wait --timeout 15m`。回滾到目前的 revision 會用那個 revision 的 manifest 重寫 Deployment，sidecar 就會回來（2026-12-19 在 `local` 驗證過）。再重跑 `make remove-runner ENV=<環境>` |

## listener 起不來或一直重啟

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| listener 重啟後一兩分鐘內沒有接 job，log 有 `session_conflict_retry` | 上一個 listener 沒關 session 就結束（OOM kill、節點重開、強制刪 Pod），GitHub 約 75 秒內拒絕同一個 scale set 開新的 session（409） | 等。listener 從 5 秒開始加倍重試、最長間隔 30 秒，通常 75 秒左右就會出現 `reconciled`。超過 5 分鐘還在 `session_conflict_retry`，照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#回退到-github-hosted) 回退並留下 log |
| `CrashLoopBackOff`，`--previous` 的 log 有 `session_open_giving_up`，或最後一行是 `listener: open session for ...` | 409 以外的開 session 錯誤：PAT 無效、過期、被撤銷，或少了 Administration 寫入 | 錯誤訊息裡有 GitHub 回的狀態碼。401 是 PAT 失效、403 是權限不夠：照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#換-pat) 換一把對的 |
| `CrashLoopBackOff`，`--previous` 的最後一行是 `listener: get scale set ...` 或 `listener: create scale set ...` | 啟動時找或建 scale set 失敗，最常見是 PAT 在某個 repo 沒有 Administration 寫入（例如剛加的 repo）。這種失敗不會印 `session_open_giving_up` | 看錯誤裡的 scale set 名稱與狀態碼，照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#兩把-pat-的權限) 補權限或 repo，再換 PAT |
| `CrashLoopBackOff`，`--previous` 的最後一行是 `listener: token file /run/ci-listener-pat/token is empty`、`listener: read token: ...` 或 `listener: parse config ...` | Secret `ci-listener-pat` 是空的或掛不進來，或 ConfigMap 有程式不認得的鍵 | PAT：照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#部署怎麼拿到-pat) 重跑 `make deploy-runner ENV=local`。ConfigMap：確認 `github_runner_listener_settings` 只有 spec 列的那幾個鍵 |
| log 一直有 `poll_failed`，最後一筆 `fatal: true`，listener 重啟 | 同一個 session 的 long-poll 連續失敗 6 次（GitHub 或網路出問題、session 被 GitHub 丟掉） | 重啟本身就是修法。一直重複時，在主機上跑 `curl -sS -o /dev/null -w '%{http_code}\n' https://api.github.com` 確認連得到 GitHub，再看 [GitHub Status](https://www.githubstatus.com/) |
| `CrashLoopBackOff`，而且 `--previous` 的 log 結尾是 `listener: parse config <path>: json: unknown field "appArmorProfile"` | listener 比設定舊：`make deploy-runner` 已把新的鍵 `appArmorProfile` 寫進 ConfigMap，但 listener 是用舊的工具映像建的，不認得這個鍵。這個鍵是隨 AppArmor 設定檔加入的 | 跑 `make deploy-bundle`，再跑 `make deploy-runner ENV=<環境>`。bundle 會建出新的工具映像，部署再把它連同新設定推上去 |

## CI 排隊或並行數不對

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| job 排隊比平常久，log 有 `demand_rate_limited` | REST 額度剩不到 100，或 GitHub 回 429、帶 rate limit 訊號的 403；listener 暫停查詢到重設時間（最長 1 小時）。fine-grained PAT 的額度算在建立者帳號的每小時 5000 次裡，跟他自己呼叫 GitHub API 共用 | 在 Mac 上用同一個帳號查 `gh api rate_limit --jq .resources.core`，`remaining` 很低就是這個原因，`reset` 是恢復的 Unix 時間。暫停超過 5 分鐘後，連已經分出、GitHub 還沒指派的名額也會收回（`demand_snapshot_expired`）。要獨立的額度只能改用 GitHub App |
| log 一直有 `demand_read_failed`，CI 一直排隊，listener 沒有停 | PAT 少了 Actions 讀取，或 Repository access 沒選到那個 repo（REST 回 403 或 404） | 看 `error` 欄的狀態碼與 `repo`。照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#兩把-pat-的權限) 補權限或 repo，再換 PAT |
| `capacity_limit` 的 `to` 停在 `capacityMin`（預設 2，`local` 1）、`usage_ok: false`，只開得出那麼多 runner | listener 讀不到節點使用率：主機換了 IP（NetworkPolicy 與 `kubeletUrl` 還是舊的 IP）、kubelet 的 10250 不通，或讀不到 Node 物件（ClusterRole `ci-listener-node-stats` 少了 nodes 的 `get`） | 拿 `sudo k3s kubectl -n ci-runners get configmap ci-listener-config -o jsonpath='{.data.config\.json}'` 的 `kubeletUrl` 跟 `hostname -I` 的第一個比。不同就重跑 `make deploy-runner ENV=local` |
| 主機換了 IP 之後，job 一直排隊，`sudo k3s kubectl -n ci-runners get pods` 也看不到 runner Pod。未實測：這個症狀是從 NetworkPolicy 推出來的，沒有實際重現過 | 大概是 listener 呼叫 kube API 被擋了。listener 透過 Service `kubernetes` 連 kube API，k3s 會把它轉到節點 IP 的 port 6443，而 `ci-listener-egress` 只放行到舊位址的 6443 | 拿 `sudo k3s kubectl -n ci-runners get networkpolicy ci-listener-egress -o jsonpath='{.spec.egress[0].to[0].ipBlock.cidr}' \| cut -d/ -f1` （印出來的位址不帶 `/32`）跟 `hostname -I` 的第一個比。一致時兩邊印的是同一個位址，原因就不在 NetworkPolicy。不同就重跑 `make deploy-runner ENV=local`。這點也未實測：k3s 在啟動時讀節點 IP，如果 `sudo k3s kubectl get nodes -o wide` 的 `INTERNAL-IP` 還是舊位址，重新部署寫進去的也會是舊位址；這時先停下來查，不要直接重啟 k3s |
| `capacity_limit` 在 `capacityMin` 與更高的值之間來回，`usage_ok: true` | 節點的可用記憶體低於 15% 或 CPU 使用率高於 80%，listener 照設計讓路 | 不是故障。要調門檻見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#調整並行數) |
| listener 健康、`slot_granted` 也有，但某個 repo 的 job 一直排隊 | 那個 repo 的 workflow 的 `runs-on` 寫錯（不是 `<repo>-push` 或 `<repo>-pr`），或那個 repo 不在 listener 的設定裡 | 看排隊中 job 的 `labels`：`gh api repos/libterty/<repo>/actions/runs/<run id>/jobs --jq '.jobs[] \| {name, status, labels}'`，跟 `reconciled` 的 `scale_set` 比 |
| PR 的 job 比 push 的等很久 | listener 照設計先給 push；PR 等超過 `maxWait`（15 分鐘）才會插隊 | 不是故障。`slot_granted` 的 `priority` 0 是 push、1 是 PR |
| 某個 repo 的 job 一直排隊，池裡卻還有空名額，log 有 `slot_repo_capped` | 那個 repo 已經用滿自己的上限（`perRepoMax`，預設 3，`local` 2），照設計不再分給它 | 不是故障。CI dashboard 的「Slots per repo (held and cap)」看佔用與上限。要調上限見 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#調整並行數) |

## runner Pod 建不起來或卡住

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| runner Pod 停在 `Pending`，10 分鐘後被刪，log 有 `pod_pending_reclaimed` | Pod 已經排上節點，但起不來：通常是 `jit-<Pod>` 的 Secret 沒建成，或映像不在 | 看 `sudo k3s kubectl -n ci-runners describe pod <Pod>` 的 Events |
| runner Pod 停在 `Pending` 不會被刪，Events 是 `FailedScheduling`、`Insufficient memory` 或 `Insufficient cpu`；超過 30 分鐘時 log 有 `pod_unschedulable`，告警「Runner Pod cannot be scheduled」Firing | 節點的 requests 放不下。listener 不回收這種 Pod，等有空間它就會自己排上去 | 偶爾出現不用處理。同一個 Pod 一直排不上、或節點明明有空間時，看 `describe pod` 裡 `FailedScheduling` 的原因：不是資源不足就是範本出錯，停下來查。要讓它馬上消失就刪掉那個 Pod，GitHub 那邊的 job 會等下一個 runner |
| log 有 `pod_retries_exhausted`，那個 scale set 不再建 Pod | 那個 scale set 連續 3 個 Pod 是 Failed 或卡在 Pending | 先從這張表找出 Pod 失敗的原因並修好。再重啟 listener 清掉這個計數：`sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` |
| log 有 `pod_create_failed`，`error` 是 `create secret jit-...` 加上 admission 的訊息（`The listener may only ...`） | listener 要寫的 Secret 不符合 `ci-listener-secrets`（名稱不是 `jit-` 開頭，或型別不是 `Opaque`）。正常的 listener 不會這樣 | 停下來查：代表 `ci-scheduler/internal/kube/pod.go` 跟 admission 規則不一致，或有東西用 listener 的身分在寫 Secret |
| log 有 `pod_create_failed`，`error` 是 admission 的訊息（`Pods created by the listener ...` 或 `The ... of Pods created by the listener ...`） | listener 要建的 Pod 不符合 admission 規則。最常見是 `The image of Pods created by the listener must be the runner image ...`：打包後只部署了一半，listener 的 `runnerImage` 跟 admission 規則裡的映像不一樣 | 重跑 `make deploy-runner ENV=local`，兩邊會一起換成 `bundle/ci-runner-image` 的值。其他訊息代表 `pod.go` 的範本跟 admission 規則不一致，停下來查 |
| log 有 `pod_create_failed` 帶 `quota_rejected: true` | ResourceQuota 滿了。正常情況下硬上限加 listener 與對帳剛好放得下，滿了代表 namespace 裡有多出來的 Pod（例如卡在 Terminating 的 runner） | `sudo k3s kubectl -n ci-runners describe resourcequota ci-runners` 與 `get pods`。卡在 `Terminating` 的見下一列 |
| runner Pod 卡在 `Terminating` 很久，佔著名額 | listener 不會強制刪除 Terminating 的 Pod，它一直算佔用 | 先確認那個 job 在 GitHub 上已經結束（`gh run view`）。結束了才在主機上跑 `sudo k3s kubectl -n ci-runners delete pod <Pod> --grace-period=0 --force` |
| runner Pod 是 `ErrImageNeverPull` | runner 映像不在 containerd 裡：打包後沒有跑 `make deploy-runner` 匯入 | 看 `sudo k3s crictl images \| grep gh-self-runner-runner` 有沒有 `bundle/ci-runner-image` 那個 tag。重跑 `make deploy-runner ENV=local` |
| 有 AppArmor 的主機上，重開機後或有人卸載設定檔後，runner Pod 起不來 | 設定檔 `gh-self-runner-runner` 沒有載入核心。主機重開機時會從 `/etc/apparmor.d/` 重新載入它，所以只有被人卸載或檔案不見時才會缺少 | `sudo grep '^gh-self-runner-runner ' /sys/kernel/security/apparmor/profiles` 沒有輸出。重跑 `make deploy-runner ENV=<環境>`，它會再載入一次；再用同一個指令確認 |

## 告警與對帳

告警規則與門檻見 [CI 的告警與 dashboard](../spec/observability.zh-TW.md#ci-的告警與-dashboard)，門檻都是暫定。Grafana 不送通知，只有在 `CI` 資料夾的 **Alerting → Alert rules** 看得到。

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 告警「Listener is not polling」對一個以上的 scale set Firing | 那個 scale set 20 分鐘內沒有 `poll_ok`。健康的 listener 每個 scale set 至少每 5 分鐘印一筆，閒置時也一樣。所以是 listener 停了、一直重啟或被縮到 0，session 開不起來（一直 `session_conflict_retry`，或出現 `session_open_giving_up`），scale set 從沒印過 `reconciled`，或 listener 的 log 沒進 Loki | 在主機上跑 `sudo k3s kubectl -n ci-runners get deploy,pods` 與 `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=30m \| grep -o '"event":"[a-z_]*"' \| sort \| uniq -c`。listener 沒在跑或一直重啟，見 [listener 起不來或一直重啟](#listener-起不來或一直重啟)；是刻意縮到 0 的，`make deploy-runner ENV=local` 會改回 1 個。log 裡明明有那個 scale set 的 `poll_ok`，就是 log 沒進 Loki，見[觀測元件](#觀測元件)。listener 恢復 poll 後，這條規則應該在 10 分鐘左右回到 Normal（還沒驗證） |
| 告警「Runner cannot pick up jobs」Firing | listener 印了 `job_start_overdue`：GitHub 把 job 指派給那個 scale set 已經超過 10 分鐘，還沒有 runner 開始跑。job 還在等，listener 就每 10 分鐘再印一次，所以告警會一直響，直到 job 開始、完成或被取消。常見原因是 runner Pod 建不起來或起不來（映像、JIT 設定、admission、quota），或 runner 連不到 GitHub | 在主機上跑 `sudo k3s kubectl -n ci-runners logs deploy/ci-listener --since=30m \| grep -E '"event":"(job_start_overdue\|slot_granted\|pod_created\|pod_create_failed\|pod_failed_reclaimed\|pod_pending_reclaimed)"'` 與 `sudo k3s kubectl -n ci-runners get pods`，照 [runner Pod 建不起來或卡住](#runner-pod-建不起來或卡住)修 Pod 的問題。還沒修好前，照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#回退到-github-hosted) 把 CI 移回去。listener 重啟會忘掉還在等的 job，所以告警可能在 job 還沒開始時就解除，要到 GitHub 上確認那個 job |
| 告警「Runner Pods keep failing」Firing | listener 印了 `pod_retries_exhausted`：那個 scale set 連續三個 runner Pod 失敗或卡在 Pending，在有 runner 開始跑 job 之前，listener 不再替它建 Pod | 照 [runner Pod 建不起來或卡住](#runner-pod-建不起來或卡住)找出 Pod 失敗的原因並修好，再重啟 listener 把計數歸零：`sudo k3s kubectl -n ci-runners rollout restart deployment/ci-listener` |
| 告警「Listener cannot read the queue」對某個 repo Firing | 那個 repo 20 分鐘內讀佇列有四分之三失敗（`demandInterval` 預設 15 秒時是 60 筆 `demand_read_failed`）：listener 的 PAT 在那個 repo 沒有 Actions 讀取，或 Repository access 沒包含它（REST 回 403 或 404）。`demand_rate_limited` 不算 | 看 `demand_read_failed` 的 `error` 裡的狀態碼，再照 [CI 排隊或並行數不對](#ci-排隊或並行數不對)裡 `demand_read_failed` 那一列修權限 |
| 告警「Reconcile is not running」Firing | 20 分鐘內（連續 4 次）沒有 `reconcile_cycle`：CronJob 不在（部署時沒給探測的 PAT，playbook 印了 `[SKIPPED]`）、Pod 起不來、每次都跑超過 240 秒的期限、程式因為設定錯誤在送出請求前就結束，或 log 沒進 Loki | 在主機上跑 `sudo k3s kubectl -n ci-runners get cronjob/ci-reconcile`、`sudo k3s kubectl -n ci-runners get jobs,pods -l app.kubernetes.io/component=reconcile`，再看最近一個 Job 的 log（照[確認健康](runner-pool.zh-TW.md#確認健康)第 5 步）。沒有 CronJob 就確認加密檔裡有探測的 PAT（沒有就 `make ci-pat-store FOR=probe`），再重跑 `make deploy-runner ENV=local`。Job 以 `DeadlineExceeded` 失敗代表一次跑超過 240 秒，這個時間從來沒量過：留下 Job 的 log，開一個 Bug issue。Pod 都跑完也印了 `reconcile_cycle`，就去看 Alloy |
| `reconcile_cycle` 的 `gaps` 大於 0，或 log 有 `reconcile_gap` | 那些 repo 的 GitHub API 呼叫失敗，那個窗口沒有排隊時間的資料（不代表沒有排隊）。`gaps` 等於 `repos` 通常是探測的 PAT 失效、沒有 Actions 讀取，或 Repository access 沒涵蓋被服務的 repo | 看每筆 `reconcile_gap` 的 `repo` 與前後幾行 log。照[兩把 PAT 的權限](runner-pool.zh-TW.md#兩把-pat-的權限)修好 PAT，再照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#換-pat) 換掉；對帳不用重啟，下一次就會用新的 PAT。缺掉的窗口之後不會補 |
| `make deploy-runner` 停在 `Delete the old probe CronJob, PAT Secret, service account and network policy` | 刪舊探測物件（`cronjob/ci-probe`、`secret/ci-probe-pat`、`serviceaccount/ci-probe`、`networkpolicy/ci-probe-egress`）失敗，或超過 120 秒，例如探測 Job 的 Pod 還在跑。部署是故意停下的，免得還在觸發 `ci-probe.yml` 的 CronJob 留在叢集裡 | 在主機上跑 `sudo k3s kubectl -n ci-runners get cronjob,jobs,pods,secret,serviceaccount,networkpolicy \| grep ci-probe`。等還在跑的探測 Pod 結束，再重跑 `make deploy-runner ENV=local`。一直失敗就留下輸出、停下來查；不要為了讓部署過關而拿掉這個 task |

## job 在 runner 上失敗

| 症狀 | 原因 | 怎麼確認與修 |
| --- | --- | --- |
| 某個 job 在 runner 上失敗、在 GitHub-hosted 成功 | runner 映像缺了 `ubuntu-latest` 預裝的工具，或工具版本不同；runner Pod 裡也沒有 docker | 看 log 找 `command not found`。在 job 加 setup action，或照 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md#步驟-2--runner-映像沒有的工具) 加進映像；要 `docker run` 的 job 留在 `ubuntu-latest` |
| job 裡的 `sudo apt-get install` 失敗 | runner 沒有 sudo | 工具加進映像，那一步加 `if: vars.CI_SELF_HOSTED != 'true'` |
| 測試 kill 子程序時 `PermissionError: [Errno 13]`，或取消、逾時的測試要等滿時間才失敗 | Ubuntu 26.04 的容器 AppArmor 標籤是疊加的（`cri-containerd.apparmor.d//&unconfined`），containerd 的預設設定檔不准容器內的程序互送信號 | 只發生在核心有 AppArmor 的主機。常見原因是 `gh-self-runner-runner` 沒有載入，所以 containerd 的預設設定檔照樣套用。先確認設定檔有載入：`sudo grep '^gh-self-runner-runner ' /sys/kernel/security/apparmor/profiles` 要印出 `gh-self-runner-runner (enforce)`。沒有輸出就重跑 `make deploy-runner ENV=<環境>`，再跑一次測試。設定檔已載入而測試仍失敗，就跑[隔離的自我檢查](runner-pool.zh-TW.md#跑隔離的自我檢查)，並保留它的輸出。`local` 的 OrbStack 機器沒有 AppArmor，不會遇到（見 [runner Pod 的隔離](../spec/ci-runner.zh-TW.md#runner-pod-的隔離)） |
| shellcheck 印出 `commitBuffer: invalid argument (invalid character)` 後失敗 | Pod 沒有 UTF-8 語系，shellcheck 印非 ASCII 的訊息時當掉 | 已修：runner 容器設 `LANG`、`LC_ALL` 為 `C.UTF-8`。再出現就查 Pod 範本裡這兩個變數 |
| shellcheck 在共用池上回報 `ubuntu-latest` 沒報的警告（例如 SC2015） | 版本不同 | 映像用官方 release 的 0.11.0。`ubuntu-latest` 升 shellcheck 時要跟著改 `images/ci-runner/Dockerfile` |
| job 被 OOM kill 而失敗 | 那個 job 用超過 2Gi。Memory QoS 會先在約 1.9Gi 拖慢它，但超過 `memory.max` 仍會被殺 | 重跑。常發生就評估調高每個 Pod 的上限，要一起改 `pod.go` 與 `github_runner_pod_resources`，同樣受 quota 總額限制 |
| job 在 runner 上查不到 DNS | runner Pod 只用 `1.1.1.1`、`8.8.8.8`，主機連不到這兩個的 53 | 在主機上跑 `dig @1.1.1.1 github.com` 與 `dig @8.8.8.8 github.com`。都查不到是網路擋了對外的 DNS |
| job 查不到內網的主機名稱或叢集的 Service | runner 用公網 DNS、NetworkPolicy 擋掉所有私有網段，這是設計 | 不用修。CI 的 job 不該連內網或叢集裡的服務 |

## 遇到這些情況請停止操作

碰到下面任何一種，停下來，不要繞過：

- 有人要求跳過 preflight 或其中環境的檢查，或沒有維護者同意就要部署到正式主機。
- `inventories/*/ci-runner.vault`、`hosts.yml`、`host_vars/<主機>.yml` 出現在 `git status` 的待 commit 清單，或有人要把加密檔 `git add -f` 進來。
- 第二次 `make deploy-site` 有預期以外的 `changed`，而且看不出是誰改的。
- 有人要手動拿掉 namespace 的 finalizer、手動改 admission 規則，或為了讓部署過而刪掉叢集裡的 Secret。
- k3s 起不來、節點一直 NotReady，而且照 [`deploy.zh-TW.md`](deploy.zh-TW.md#開關-kubelet-的-memory-qos) 關掉 Memory QoS 也救不回來。
- 有人要把共用池服務的 repo 改成 public。先照 [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) 從共用池拿掉，再改。private 的檢查只在跑 `make deploy-runner` 那一刻有效，之後才改成 public 不會被擋。
- 隔離的自我檢查有任何一項 `[FAIL]`，卻有人要繼續用共用池或把 `CI_SELF_HOSTED` 設成 `true`。
- 有人要讓 runner 上的 job 用 secret、`write` 權限、docker 或跑部署。
- PAT 被貼到聊天室、issue 或其他會留存的地方。立刻在 GitHub 撤銷那把 PAT，照 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#換-pat) 換新，並請 repo admin 到 **Settings → Actions → Runners** 確認沒有多出不認得的 runner 或 scale set。
- GitHub 上出現不是 `<repo>-push-<5 碼>`、`<repo>-pr-<5 碼>` 的 runner，或主機上沒有對應 Pod 的 runner 是 `online`。
- `ci-runners` 裡出現 `ci-listener-pat`、`ci-reconcile-pat`、`jit-<runner Pod>` 以外的 Secret（還沒升到 v0.4.0 的叢集可能還有 `ci-probe-pat`，下一次部署會刪掉）。

停下來後把指令、完整輸出與 `git log --oneline -1` 留下來，開一個 Bug issue。
