[English](./runner-pool.md) | **繁體中文**

# 共用池的設定

共用池（`roles/github_runner`，由 `deploy_runner.yml` 部署）的每個變數與預設值。預設值在 `group_vars/all/github_runner.yml`，只有 `github_runner_version` 在 `group_vars/all/versions.yml`。要改某個環境的值，照 [`inventory.zh-TW.md`](inventory.zh-TW.md#覆寫值放哪裡) 的說明覆寫在 `inventories/<環境>/group_vars/<環境>.yml`；`local` 覆寫了哪些值，列在 [`local` 的覆寫](inventory.zh-TW.md#local-的覆寫)。repo 清單例外：只設在不進版控的 host_vars 檔，見 [repo 清單](inventory.zh-TW.md#repo-清單)。共用池怎麼用這些值，見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

`tests/test_doc_config.py` 會拿這頁的每個變數與預設值跟 `group_vars` 比對。

## 部署與 repo

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_state` | `present` | `present` 部署共用池；`absent` 刪掉 namespace 與叢集層級的物件。`make remove-runner ENV=<環境>` 就是設成 `absent` |
| `github_runner_environments` | `[local]` | `deploy_runner.yml` 與 `site.yml` 的 preflight 接受的 inventory（`inventories/` 底下的目錄名稱），其他環境一律停下 |
| `github_runner_namespace` | `ci-runners` | listener、runner Pod 與探測所在的 namespace（Pod Security `restricted`） |
| `github_runner_repos` | `[]` | 被服務的 repo，設在 `inventories/<環境>/host_vars/<主機>.yml`（不進版控，見 [repo 清單](inventory.zh-TW.md#repo-清單)）；清單是空的時候部署會停下。`name` 跟 GitHub 上的 repo 名稱一樣（小寫英文、數字與連字號），scale set 名稱是 `<name>-push` 與 `<name>-pr`；`url` 是 repo 的網址（repo 層級，不是 organization 層級）。repo 必須是 private：部署前會不帶憑證查 GitHub API，回 404 才繼續。告警 `ci-runner-probe-failing` 補 0 的 series 從這份清單產生，加減 repo 不用改別的地方 |

## 名額

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_max_runners` | `20` | 整池同時最多幾個 runner Pod，所有 repo 合計（listener 的 `hardMax`）。20 個 runner 的 limits 是 40 核與 40960Mi，quota 剩下的給 listener 與探測 |

## listener 的設定

listener 的 JSON 設定（ConfigMap `ci-listener-config`，由 `ci-scheduler/internal/config/config.go` 讀）。這些都是暫定值，要在部署環境實測後再調。Ansible 不合併 dict，所以只想改其中一個鍵的環境，也要把整份 `github_runner_listener_settings` 抄過去。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_listener_settings.scaleSetPrefix` | `""` | 加在每個 scale set 名稱前面的字首 |
| `github_runner_listener_settings.capacityMin` | `2` | 名額上限的最小值，也是 listener 剛啟動時的上限 |
| `github_runner_listener_settings.memAvailableMinPercent` | `15` | 節點的可用記憶體低於這個百分比時，名額上限直接降到 `capacityMin` |
| `github_runner_listener_settings.cpuMaxPercent` | `80` | 節點的 CPU 使用率高於這個百分比時，名額上限減一個步距 |
| `github_runner_listener_settings.capacityStep` | `1` | 名額上限每次加減多少 |
| `github_runner_listener_settings.demandInterval` | `15s` | 多久查一次排隊中的 job |
| `github_runner_listener_settings.usageInterval` | `30s` | 多久讀一次節點使用率 |
| `github_runner_listener_settings.maxWait` | `15m` | PR 的 job 排隊超過這麼久，下一個空出的名額先給它 |
| `github_runner_listener_settings.perRepoMax` | `3` | 一個 repo 同時最多拿幾個名額（push 與 PR 兩個 scale set 合計）。這是硬限制：用滿之後，池裡還有空名額也不會再給這個 repo |
| `github_runner_listener_settings.repoMax` | `{}` | 逐 repo 覆寫 `perRepoMax`，鍵是 `owner/name` |

## 資源與 quota

quota 是 namespace 裡所有 Pod 的 limits 加總。playbook 套用前先算總和，放不下就停；`tests/test_github_runner.py` 與 `tests/test_ci_listener_templates.py` 也會算同樣的總和。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_quota_cpu_millicores` | `40500` | ResourceQuota 的 CPU limits 總和：20 個 runner 加上 listener 與探測 |
| `github_runner_quota_memory_mib` | `41472` | ResourceQuota 的記憶體 limits 總和，算法同上 |
| `github_runner_quota_pods` | `22` | Pod 數量上限，避免用光節點的 max pods（k3s 預設 110） |
| `github_runner_quota_ephemeral_storage_requests_mib` | `41040` | ephemeral-storage 的 requests 總和。有了這一項與下一項，沒寫 ephemeral-storage 的 Pod 會被拒絕 |
| `github_runner_quota_ephemeral_storage_limits_mib` | `512192` | ephemeral-storage 的 limits 總和 |
| `github_runner_pod_resources.requests` | `{cpu_millicores: 500, memory_mib: 1024, ephemeral_storage_mib: 2048}` | 每個 runner Pod 的 requests。記憶體的 requests 接近實測峰值（886Mi），記憶體吃緊時 kubelet 先驅逐超出 requests 最多的 Pod。requests 放不進節點的 runner Pod 會停在 Pending |
| `github_runner_pod_resources.limits` | `{cpu_millicores: 2000, memory_mib: 2048, ephemeral_storage_mib: 25600}` | 每個 runner Pod 的 limits。ephemeral-storage 的 25Gi 是 `_work` 20Gi 加快取 5Gi 加 `/tmp` 最多 1Gi，要跟 `ci-scheduler/internal/kube/pod.go` 一致 |
| `github_runner_listener_resources.requests` | `{cpu_millicores: 100, memory_mib: 128, ephemeral_storage_mib: 64}` | listener 的 requests |
| `github_runner_listener_resources.limits` | `{cpu_millicores: 200, memory_mib: 256, ephemeral_storage_mib: 128}` | listener 的 limits |
| `github_runner_probe_resources.requests` | `{cpu_millicores: 50, memory_mib: 64, ephemeral_storage_mib: 16}` | 探測 Pod 的 requests |
| `github_runner_probe_resources.limits` | `{cpu_millicores: 300, memory_mib: 256, ephemeral_storage_mib: 64}` | 探測 Pod 的 limits：quota 扣掉 20 個 runner 與 listener 後剩下的量 |
| `github_runner_priority_class` | `ci-runner-low` | runner Pod 的 PriorityClass：比預設低，而且不搶占。資源不夠時 runner 等，記憶體吃緊時 runner 先被驅逐。建立之後不能改值。這個名稱也寫死在 `ci-scheduler/internal/kube/pod.go`（`priorityClass`），admission 規則又要求用這個名稱，所以只改這個變數，所有 runner Pod 都會被擋下。要改名：同時改這個變數和 `pod.go`，跑 `make deploy-bundle` 重新打包工具映像，再跑 `make deploy-runner`，最後手動刪掉舊的 PriorityClass |
| `github_runner_priority_value` | `-100` | 那個 PriorityClass 的值 |

## 網路

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_nameservers` | `[1.1.1.1, 8.8.8.8]` | runner Pod 的 DNS（`dnsPolicy: None`，不走叢集的 CoreDNS）。必須是公網位址，`tests/test_github_runner.py` 擋私有、本機與 link-local 位址 |
| `github_runner_denied_networks` | `[10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 127.0.0.0/8, 100.64.0.0/10]` | runner 的 egress NetworkPolicy 從 `0.0.0.0/0` 扣掉的網段：叢集、主機與內部網路、本機迴路、link-local 與 CGNAT。叢集只有 IPv4，所以沒列 IPv6 |

## 映像

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_version` | `2.338.2` | runner 的版本（`group_vars/all/versions.yml`）。runner 的自動更新是關的，升版要同時改這一行與 `images/ci-runner/Dockerfile` 的 `FROM`（`tests/test_ci_runner_image.py` 鎖住兩邊一致） |
| `github_runner_image_name` | `gh-self-runner-runner` | `bundle.yml` 從 `images/ci-runner/` 建的 runner 映像名稱。tag 是 runner 版本加上 Dockerfile 與 entrypoint 腳本 sha256 的前 12 個字元 |
| `github_runner_image_dir` | `{{ playbook_dir }}/images/ci-runner` | runner 映像的建置目錄 |
| `github_runner_image_record` | `ci-runner-image` | `bundle/` 底下的檔案，`bundle.yml` 把 runner 映像的名稱與 tag 寫在這裡，`deploy_runner.yml` 直接讀，不自己算 tag |
| `github_runner_uid` | `1001` | runner 映像裡 runner 使用者的 uid。Pod 要寫數字，因為映像的 USER 寫名稱 `runner` 時，kubelet 無法確認它不是 root |
| `github_runner_tools_image_name` | `gh-self-runner-tools` | 從 `ci-scheduler/` 建的工具映像名稱（`/listener` 與 `/probe` 兩支程式） |
| `github_runner_tools_image_record` | `ci-tools-image` | `bundle/` 底下記錄工具映像名稱與 tag 的檔案 |
| `github_runner_listener_uid` | `65532` | 工具映像的 uid（distroless static nonroot） |

## 探測

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_probe_timeout_minutes` | `15` | 探測對每個 repo 最多等幾分鐘（`PROBE_TIMEOUT`）。Job 的 `activeDeadlineSeconds` 是「repo 數 ×（這個值 + 1）+ 5 分鐘」 |
| `github_runner_probe_skip_window_minutes` | `10` | 這麼多分鐘內有真的 job 在共用池開跑的 repo 就不探測，印出結果 `covered`。設 `0` 每一輪都探測。成功的探測 run 印出樣本後就刪掉 |
| `github_runner_probe_refs` | `{}` | 探測用 `workflow_dispatch` 觸發時用的分支，鍵是 repo 名稱。寫錯時探測回報 `dispatch_failed` |
| `github_runner_probe_default_ref` | `main` | 沒列在 `github_runner_probe_refs` 的 repo 用的分支 |

## Grafana 的內容

CI 的 dashboard 與告警規則（`roles/github_runner/files/ci-runner-dashboard.json`，以及用 `github_runner_repos` render 的 `roles/github_runner/templates/ci-runner-alerts.yaml.j2`）放進 `monitoring` namespace 的 ConfigMap，由 Grafana 的 sidecar 載入。sidecar 認的 label 在 [`observability.zh-TW.md`](observability.zh-TW.md#grafana)。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `github_runner_grafana_dashboard_configmap` | `grafana-dashboard-ci-runner` | dashboard 的 ConfigMap |
| `github_runner_grafana_alerts_configmap` | `grafana-alert-ci-runner` | 告警規則的 ConfigMap |
| `github_runner_grafana_folder` | `CI` | dashboard 與告警規則所在的 Grafana 資料夾。移除共用池時依標題刪掉，只在資料夾是空的時候刪 |
| `github_runner_grafana_dashboard_key` | `ci-runner.json` | dashboard 在 ConfigMap 裡的鍵，也就是 sidecar 寫出的檔名 |
| `github_runner_grafana_alerts_key` | `ci-runner.yaml` | 告警規則在 ConfigMap 裡的鍵。移除時換成只有 `deleteRules` 的檔案，用同一個鍵，sidecar 才會蓋掉同一個檔，而不是多一個 |
| `github_runner_grafana_deployment` | `grafana` | Grafana 的 Deployment，套用前先確認它在，才知道 sidecar 已經存在 |
| `github_runner_grafana_dashboard_sidecar` | `grafana-init-sc-dashboard` | chart 給 dashboard sidecar 的名稱（`tests/test_lgtm_charts.py` 拿 render 的結果比對） |
| `github_runner_grafana_alerts_sidecar` | `grafana-init-sc-alerts` | chart 給告警 sidecar 的名稱 |
| `github_runner_grafana_wait_delay_seconds` | `5` | 移除時每隔幾秒確認一次 Grafana 刪掉了規則與 dashboard |
| `github_runner_grafana_alerts_wait_retries` | `24` | 告警規則最多確認幾次，之後就失敗（約 2 分鐘，猜的，沒實測） |
| `github_runner_grafana_dashboard_wait_retries` | `12` | dashboard 最多確認幾次，之後就失敗（約 1 分鐘，猜的，沒實測） |
