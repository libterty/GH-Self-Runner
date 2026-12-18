# 觀測元件

這份文件負責 `deploy_observability.yml`（`roles/observability_fs`）裝的觀測元件：Alloy 收 Pod 的 log、Loki 存、Grafana 看，包括版本怎麼收斂、什麼情況會停下來、資料放在哪、誰連得到；以及共用池的告警規則與 dashboard 怎麼從 repo 進 Grafana。

共用池本身、它印出的 JSON 事件與排隊時間怎麼量見 [`ci-runner.md`](./ci-runner.md)；k3s、打包與 airgap 匯入見 [`k3s-host.md`](./k3s-host.md)。操作步驟見 [`../runbook/runbook-deploy.md`](../runbook/runbook-deploy.md)，決策理由見 [`../adr/`](../adr/)。

不裝 Mimir、Tempo、kube-state-metrics：共用池的告警與 dashboard 全部查 Loki，用不到 metric 與 trace。

## 1. 核心名詞定義

| 名詞 | 英文對照 | 系統定義與範疇 |
|---|---|---|
| 觀測元件 | `observability stack` | 三個 helm release：`loki`、`grafana`、`alloy`，都在 namespace `monitoring`（`lgtm_namespace`）。安裝順序是 `lgtm_releases` 的順序：Loki 先，Grafana 的 datasource 與 Alloy 的送出端才有對象。 |
| release | `helm release` | helm 在叢集裡記的一次安裝。release 記錄一律用 helm 預設的 Secret driver。 |
| 收斂 | `converge` | 每次跑都把 release 調到 `versions.yml` 釘的 chart 版本與 role 產生的 values；已經一致時不動。 |
| dashboard | `grafana dashboard` | repo 裡 `roles/observability_fs/files/dashboards/<uid>.json` 的一份 JSON，由 Grafana 從掛進來的 ConfigMap 載入。目前只有一份：`ci-runner`。在 Grafana UI 改了存不回去。 |
| CI dashboard | `ci-runner` | 只查 Loki：`ci-runners` 的 job 排隊時間、探測成功率與 `queue_seconds`、`job_cancelled_before_start` 數量、每個 repo 的名額，加告警清單。資料是 listener 與探測印到 stdout 的 JSON 事件。 |
| 告警規則 | `alert rules` | repo 裡 `roles/observability_fs/files/alerts/<name>.yaml`，Grafana file provisioning 的格式。目前只有 `ci-runner.yaml`。 |

## 2. 系統行為與約束

### 每次都收斂到釘住的版本

`deploy_observability.yml` 先唯讀確認 `deploy_k3s.yml` 跑過（見 [`k3s-host.md`](./k3s-host.md)〈部署的順序〉），匯入 `lgtm_images`，再跑 `observability_fs`，沒有任何條件。`observability_fs` 的順序：

1. 磁碟檢查（〈安裝前的磁碟檢查〉）
2. render manifest、建 namespace `monitoring`
3. 建 Alloy 的 positions 目錄（〈資料放在哪、留多久〉）
4. Grafana 的 admin 密碼（〈Grafana 的 admin 密碼〉）
5. 複製並驗三個 chart
6. **三個 release 的降版檢查全部做完**
7. 套用 dashboard 的 ConfigMap、讀告警規則
8. 依序安裝三個 release
9. 刪掉多出來的 dashboard ConfigMap
10. 套用 `monitoring` 的 NetworkPolicy

降版檢查集中在前面，不會前兩個裝完了才在第三個停下來。

| release | chart | 版本 |
|---|---|---|
| `loki` | `grafana/loki` | 7.7.0 |
| `grafana` | `grafana-community/grafana` | 14.7.1 |
| `alloy` | `grafana/alloy` | 1.16.0 |

共同做法：

- chart 從 `bundle/charts/` 複製到 `/var/lib/gh-self-runner/charts/`，對 `versions.yml` 釘的 sha256 再驗一次，不對就停、不安裝。
- 用這個 repo 的 helm（`/var/lib/gh-self-runner/bin/helm`），`KUBECONFIG` 是 `/etc/rancher/k3s/k3s.yaml`。
- values 經 stdin（`--values -`）交給 helm，不放 argv。
- release 不存在、chart 版本不同、狀態不是 `deployed`，或 `helm get values` 跟這次產生的 values 不同時，才跑 `helm upgrade --install --wait`。其他情況不動、不回報 changed。`helm upgrade` 即使沒有變化也會多一個 revision，所以先比對。
- **只升不降**：現有 release 的 chart 比目標新，或讀不出版本，就停下來。版本只比 `x.y.z`，後綴忽略。要降版得先改 `versions.yml`。
- 所有映像都是 tag 加 digest、`pullPolicy: Never`。Alloy 的映像只寫 `image.digest`、不寫 tag：chart 拿 `image.tag` 當 `app.kubernetes.io/version` 這個 label，寫成 `tag@digest` 時 label 不合法，API server 會拒絕整個安裝。Pod 因此寫成 `repository@sha256:…`，靠 airgap 匯入時補的那筆名稱找到映像。

### 安裝前的磁碟檢查

第一步就量 `lgtm_local_path_dir`（local-path 的目錄 `/var/lib/rancher/k3s/storage`）所在檔案系統的剩餘空間（一般使用者可用的部分，不含 root 保留區），低於 `lgtm_min_free_gb`（預設 25 GB）就停，什麼都還沒改。目錄還不存在時量最近的上層目錄。判斷在 `files/disk_check.py`，`--check` 時照跑，它什麼都不寫。

`site.yml` 的 preflight 在動主機之前以 root 跑同一份 `disk.yml`、同一個門檻，所以整套部署時磁碟不夠會在裝 k3s 之前就停下。

25 GB 是推測值：PVC 合計 12Gi（Loki 10Gi、Grafana 2Gi），乘 1.75 留給 containerd 的映像與 kubelet 的驅逐門檻，約 21，取整到 25。實際空間不同時在 inventory 覆蓋：`local` 在 `inventories/local/group_vars/local.yml` 把 PVC 縮成 Loki 4Gi、Grafana 1Gi，門檻是 5 乘 1.75 約 9，取整到 10。

這道檢查存在的原因：資料跟 containerd 的映像在同一顆磁碟上。**磁碟滿了 kubelet 會驅逐 Pod，映像也可能被回收；映像是 `imagePullPolicy: Never`，被清掉就起不來，而且不會自己恢復。**

### 資料放在哪、留多久

| 元件 | 儲存 | 大小（PVC 的值） | 保留 |
|---|---|---|---|
| Loki | SingleBinary，local-path PVC，`object_store: filesystem`，`replication_factor: 1` | 10Gi | 720h |
| Grafana | local-path PVC | 2Gi | |
| Alloy 的 positions | 主機目錄 `lgtm_alloy_storage_dir`（`/var/lib/gh-self-runner-lgtm/alloy`），root 擁有 | | |

- local-path 的 PVC 不會真的限制用量，上表的大小只是分配與告警的依據。
- Loki 只有「保留多久」的限制，沒有大小上限，所以另外設寫入速率的上限（`group_vars/all/lgtm.yml` 的 `lgtm_limits.loki`：每秒 4MB、burst 6MB，每個 stream 3MB、burst 15MB）。數字是推測值，沒有量測。
- Alloy 的 positions 放主機目錄而不是 emptyDir：Pod 重建後從上次讀到的位置接著讀。放 emptyDir 的話 Alloy 會從頭重讀每個 Pod 的 log，舊的那些被 Loki 以 `entry too far behind` 拒收。

### Alloy 收什麼

Alloy 是 DaemonSet，只做一件事：讀主機的 `/var/log/pods`（唯讀的 hostPath），用 `discovery.kubernetes` 找到 Pod，補上 `namespace`、`pod`、`container` 三個 label，`stage.cri` 拆掉 containerd 的時間戳與串流標記後送 Loki（`http://loki.monitoring.svc.cluster.local:3100/loki/api/v1/push`）。程式印的 JSON 事件原樣進 Loki。

- 不開 OTLP、不 scrape metric。
- ClusterRole 只有 Pod 的 `get`、`list`、`watch`，不讀 Secret。
- Alloy 以 root 跑（讀 root 擁有的 log 檔），其餘權限全部拿掉：沒有 capability、不能提權、seccomp `RuntimeDefault`、根目錄唯讀。唯一可寫的是 positions 目錄。
- `monitoring` 的 PSA 是 enforce `privileged`（Alloy 要掛 hostPath）。

### Grafana 的 admin 密碼

Secret `grafana-admin`（`monitoring`，`lgtm_grafana_secret`）不存在時，Ansible 產生 32 個英數字元的隨機密碼建它，帳號 `admin`。已經存在就不動，不會蓋掉管理者改過的密碼。密碼只經 stdin 交給 `kubectl`，不進 argv、不寫主機的檔案、不在 helm 的 values 裡，也不經過 Mac。

Grafana 不開 ingress，`allow_sign_up: false`，要看時用 `kubectl port-forward`。

### Grafana 的 dashboard

dashboard 只從 repo 進 Grafana，不在 UI 手動建。流程：

```mermaid
flowchart LR
    J["roles/observability_fs/files/dashboards/{uid}.json"] -->|"fileglob 列出檔案"| A["Ansible"]
    A -->|"kube apply.yml"| C["ConfigMap grafana-dashboard-{uid}（monitoring）"]
    A -->|"dashboardsConfigMaps 一個 key 對一個 ConfigMap"| V["grafana 的 values"]
    C -->|"掛成 /var/lib/grafana/dashboards/{uid}/"| G["Grafana 的 file provider"]
    V --> G
```

- **檔案清單決定一切。** `observability_fs` 用 `fileglob` 列出 `files/dashboards/*.json`，set_fact 成 `observability_fs_dashboards`（uid 的清單）。ConfigMap 與 `dashboardsConfigMaps` 都由這份清單產生，加減一份 dashboard 不用手改 values。
- **一份 JSON 一個 ConfigMap**，名稱 `grafana-dashboard-<uid>`，資料鍵 `<uid>.json`，label `gh-self-runner/grafana-dashboard: "true"`，經 `kube` 的 `apply.yml` 套用。內容沒變就不動。
- **ConfigMap 要在安裝 release 之前套用。** `helm upgrade` 帶 `--wait`，`dashboardsConfigMaps` 指到的 ConfigMap 不存在時 Grafana 的 Pod 卡在 ContainerCreating，等到逾時才失敗。
- **多出來的 ConfigMap 在三個 release 裝完之後刪**：先列出帶 `gh-self-runner/grafana-dashboard=true` 的 ConfigMap（唯讀、不回報 changed），只對 uid 不在清單裡的刪除。沒有這個 label 的 ConfigMap 一律不碰。
- Grafana 的 values 裡只有 ConfigMap 的名稱，沒有 dashboard 的 JSON 內容。改一份 JSON 只改那個 ConfigMap，Grafana 的 release 不會因此 `helm upgrade`；kubelet 更新掛進去的檔案後，Grafana 的 file provider 自己重新讀（未驗證）。

Grafana chart 的設定：一個 file provider `gh-self-runner`，資料夾 `CI`，`allowUiUpdates: false`，`path: /var/lib/grafana/dashboards`，`foldersFromFilesStructure: false`。chart 14.7.1 把 `dashboardsConfigMaps` 的每個 key 掛成 `/var/lib/grafana/dashboards/<key>` 這個目錄（靜態查核：讀 chart 的 `_pod.tpl`），provider 的 `path` 指到上一層，file provider 會讀子目錄。`allowUiUpdates: false`：在 UI 或用 API 存檔會被拒，要改就改 repo 的 JSON 再跑 `deploy_observability.yml`。

datasource 只有一個：Loki，uid `loki`。

dashboard JSON 的寫法：

| 規則 | 違反時 |
|---|---|
| 檔名是 `<uid>.json`，JSON 裡的 `uid` 等於檔名 | 單元測試擋下 |
| `id: null`、`editable: false` | 單元測試擋下 |
| 每個面板與每個查詢都明寫 `datasource: {"type": ..., "uid": ...}`，uid 只能是 `loki` | 單元測試擋下 |
| 整份沒有 `${DS_` 字串、沒有 `__inputs`（那是匯入用的變數，provisioning 不會代換） | 單元測試擋下 |
| 只用現有的 label：`namespace`、`pod`、`container`，與 JSON 事件的欄位 | 查不到資料，面板顯示 No data |

### Grafana 的告警規則

告警規則從 repo provision，放進 Grafana，不經過 UI：

- 規則檔在 `roles/observability_fs/files/alerts/<name>.yaml`，格式是 Grafana 的 file provisioning（`apiVersion: 1`、`groups`），資料夾 `CI`。檔裡只有規則群組，沒有 contact point、notification policy。
- `alerts.yml` 在安裝 release 之前用 `fileglob` 讀每個檔，解析成 `observability_fs_alerting`（檔名對內容），`grafana.yaml.j2` 放進 chart 的 `alerting` values。chart 把每個 key 放進 Grafana 的 config ConfigMap，掛到 `/etc/grafana/provisioning/alerting/<key>`。**規則在 values 裡，改規則會讓 Grafana 的 release `helm upgrade`**（dashboard 是獨立的 ConfigMap，不會）。
- 檔案裡不能有連續兩個左大括號：chart 對 `alerting` 的值跑 Helm 的 `tpl`，單元測試擋下。
- 每條規則的 `noDataState` 與 `execErrState` 都是 `Alerting`。正常狀態查詢本身要回 0（用 `or vector(0)` 補值），不然正常時反而是 No Data。
- 在 Grafana UI 改了存不回去。不開 Loki 的 ruler。

### CI 的告警與 dashboard

共用池的量測（見 [`ci-runner.md`](./ci-runner.md)〈量排隊時間與 runner 能不能接 job〉）由 Grafana 評估告警。規則在 `roles/observability_fs/files/alerts/ci-runner.yaml`，由 `deploy_observability.yml` provision：

- 規則群組 `ci-runner` 放在 `CI` 資料夾，每 1 分鐘評估，`for: 0s`。
- 不設 contact point，不寄信、不送 Slack；狀態只在 Grafana 的告警頁與 API（`/api/prometheus/grafana/api/v1/alerts`）看得到。沒有人打開告警頁就等於沒有告警。
- 資料來源只有 Loki（`{namespace="ci-runners"}` 的 JSON 事件）。
- 查不到資料（No Data）與查詢失敗都進入 Firing。**No Data 設成 Normal 的話，探測停了、log 沒進 Loki，告警都會顯示正常。**
- 查詢用的事件名稱與欄位由 `tests/ci_events.py` 鎖住，見 [`ci-runner.md`](./ci-runner.md)〈stdout 事件〉。
- 事件只從印它的 container 讀：探測的事件限定 `container="probe"`，listener 的事件限定 `container="listener"`。**runner Pod 的 stdout 是 job 的輸出，不限定 container 的話，job 印一行假的 JSON 就能觸發或壓掉告警。**

| uid | 標題 | 狀態 | 什麼時候 Firing |
|---|---|---|---|
| `ci-runner-probe-failing` | runner 不能接 job | 啟用 | 每個 repo 各自判斷：15 分鐘內（約 3 輪探測）沒有任何一筆 `probe_sample` 的 `result` 是 `success` 或 `covered`。這個 repo 完全沒有樣本也算，即使其他 repo 正常：規則替 `github_runner_repos` 的每個 repo 各補一條值為 0 的 series，不靠 No Data |
| `ci-runner-probe-cycle-missing` | 探測程式沒有出現 | 啟用 | 20 分鐘內沒有任何 `probe_cycle`：CronJob 沒跑、映像沒匯入，或 log 沒進 Loki |
| `ci-runner-job-stuck` | job 可能卡住（未實作） | 暫停 | 10 分鐘內出現 `job_stuck`。沒有程式印這個事件 |
| `ci-runner-pod-unschedulable` | runner Pod 一直排不上節點 | 啟用 | 15 分鐘內出現 `pod_unschedulable`：有 runner Pod 因為節點放不下停在 Pending 超過 30 分鐘。沒有事件時查詢回 0 |
| `ci-runner-queue-slo` | 排隊時間超出 SLO | 暫停 | `job_queue_time` 的 1 小時 p95（依 repo、事件類型、優先級）超過門檻。門檻要等累積兩週的資料才訂，現在的 0 只是占位，取消暫停前一定要改 |

> **加減被服務的 repo 時，`ci-runner-probe-failing` 補 0 的 repo 清單要一起改：清單寫死在規則裡，少了某個 repo 的話，那個 repo 沒有樣本時 series 直接消失，告警不會響，而且不會有任何錯誤。** `tests/test_ci_runner_alerts.py` 比對規則與 `github_runner_repos`。

「runner 不能接 job」的 15 分鐘與「探測程式沒有出現」的 20 分鐘是暫定值。

dashboard `ci-runner`（`roles/observability_fs/files/dashboards/ci-runner.json`）只查 Loki：job 排隊時間的 p95 與 p50（依 repo、事件類型、優先級）、選定時間範圍內的 p95 與 job 數、探測成功率（`success` 加 `covered` 占全部樣本的比例；分子用同一個 repo 的全部樣本乘 0 補齊，全部失敗時顯示 0%，那段時間沒有任何探測樣本才是無資料）、探測的 `queue_seconds`（只算 `success`）、探測失敗數（依結果，不含 `success` 與 `covered`）、`job_cancelled_before_start` 數量、每個 repo 的名額（`repo_slots` 的佔用與上限）與因 repo 上限沒分到名額的次數（`slot_repo_capped`），加告警清單。

### 誰連得到 monitoring

NetworkPolicy `same-namespace-only` 讓 `monitoring` 的每個 Pod 只收同一個 namespace 的連線。

共用池的 listener 與探測不連 `monitoring`：它們只把 JSON 事件印到 stdout，由 Alloy 收 Pod log 送 Loki，所以 `monitoring` 沒有 `ci-runners` 的放行規則。runner Pod 的 egress 規則也擋掉整個叢集網段，連不到 Loki（見 [`ci-runner.md`](./ci-runner.md)〈runner Pod 的網路〉）。

`kubectl port-forward` 不經過 NetworkPolicy。Grafana 只有 admin 一個帳號，看得到所有 namespace 的 log；之後開更多帳號時，要先重新評估權限。

### dry-run 能驗到什麼

在叢集讀不到的 `--check`（見 [`k3s-host.md`](./k3s-host.md)〈dry-run 能驗到什麼〉）裡，`observability_fs` 印 `[WARNING] --check：…` 並跳過：

| 沒驗到的事 |
|---|
| 三個 release 的現況，當成還沒安裝，降版檢查沒有實際驗證 |
| Grafana 的 admin Secret 在不在 |
| dashboard ConfigMap 與 NetworkPolicy 跟叢集的差異；叢集裡有哪些帶 label 的 ConfigMap，所以「刪掉多出來的」沒有實際驗證 |

磁碟檢查在 `--check` 時照跑，它什麼都不寫。

**叢集讀得到時，dry-run 也看不出哪個 helm release 要升級：`helm upgrade --install` 是 command task，`--check` 一律 skipping，不算 changed。** 改了 Alloy 或 Grafana 的 values（例如加 dashboard、改告警規則），dry-run 的 `changed` 只反映 manifest 與映像，正式跑才會升級 release。

## 3. 相依與資料合約

### 版本與雜湊從哪來

| 值 | 檔案 |
|---|---|
| 三個 chart 的 repo、名稱、版本、sha256 | `group_vars/all/versions.yml` 的 `lgtm_charts` |
| 映像的 tag 與 digest | `group_vars/all/images.yml` 的 `lgtm_images` |
| 保留、大小、資源、寫入上限、磁碟門檻、positions 目錄 | `group_vars/all/lgtm.yml` |
| dashboard 的 JSON | `roles/observability_fs/files/dashboards/<uid>.json` |
| 告警規則 | `roles/observability_fs/files/alerts/<name>.yaml` |

> **改了 chart 版本或 values，`lgtm_images` 要跟著重查：映像清單是 chart 在這組 values 下 render 出來的 image，chart 換了映像而清單沒換，打包不會報錯，Pod 會停在 `ErrImageNeverPull`。** `tests/test_lgtm_charts.py` 會 render 並比對（需要 helm 與外網；本機沒有 helm 時跳過，CI 一定要有）。

### 寫死的名稱

下表的值由好幾個地方各自寫死，彼此不互相讀。改其中一個時要同時改其他用到它的地方，不然掛載或查詢會靜靜地失效：

| 用途 | 值 | 誰寫、誰讀 |
|---|---|---|
| Loki 的位址 | `http://loki.monitoring.svc.cluster.local:3100` | `alloy.yaml.j2` 送；`grafana.yaml.j2` 的 datasource 讀 |
| 資料來源的 uid | `loki` | `grafana.yaml.j2`；dashboard 的每個查詢；告警規則 |
| dashboard 的 ConfigMap | `grafana-dashboard-<uid>`，在 `monitoring`，資料鍵 `<uid>.json`，label `gh-self-runner/grafana-dashboard: "true"` 與 `gh-self-runner/managed-by: gh-self-runner` | `observability_fs` 建與刪；Grafana 的 `dashboardsConfigMaps` 讀 |
| Grafana 的 provider | 一個 file provider，`path: /var/lib/grafana/dashboards`，資料夾 `CI`，`allowUiUpdates: false` | `grafana.yaml.j2` |
| log 的 label | `namespace`、`pod`、`container` | `alloy.yaml.j2` 加；告警規則與 dashboard 查 |
| 事件的名稱與欄位 | 見 [`ci-runner.md`](./ci-runner.md)〈stdout 事件〉 | listener 與探測印；告警規則與 dashboard 查；`tests/ci_events.py` 鎖住 |

### 驗證到哪裡

- 單元測試鎖住：dashboard JSON 的格式、uid 與資料來源（`tests/test_grafana_dashboards.py`）；Grafana、Loki、Alloy 的 values 在三個 chart 下 render 出來的物件，含一個 file provider、`allowUiUpdates: false`、`dashboardsConfigMaps` 跟檔案一一對應、values 裡沒有 dashboard 內容、Alloy 的 ClusterRole 與唯讀掛載、`alloy validate` 驗設定檔語法（`tests/test_lgtm_charts.py`，需要 helm、docker 與外網）；告警規則的查詢、container 限定與 repo 清單（`tests/test_ci_runner_alerts.py`）；觀測元件是 Guaranteed（`tests/test_guaranteed_qos.py`）；磁碟檢查的判斷（`tests/test_observability_fs.py`）；叢集讀不到時 dry-run 跑得完（`tests/test_check_mode.py`）。
- **這個 repo 還沒在任何主機上部署過觀測元件。** 還沒驗：三個 release 都是 `deployed`、重跑 `changed=0`；dashboard 在 `CI` 資料夾、是 provisioned；告警規則已載入；Alloy 實際收到 `ci-runners` 的事件；Pod 重建後 positions 從上次的位置接著讀；`lgtm_resources` 是 Alloy 還收 metric 與 trace 時量的，只收 log 之後的用量要重量（`local` 已先把 Loki 與 Alloy 縮到 512Mi，也還沒驗）；`lgtm_limits` 與 `lgtm_min_free_gb` 沒有量測依據。
