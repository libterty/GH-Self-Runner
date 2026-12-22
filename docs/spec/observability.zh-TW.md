[English](./observability.md) | **繁體中文**

# 觀測元件

這份文件負責 `deploy_observability.yml` 透過 `roles/observability_fs` 裝的觀測元件：Alloy 收 Pod 的 log、Loki 存、Grafana 看。內容包括版本怎麼收斂、什麼情況會停下來、資料放在哪、誰連得到；以及共用池的告警規則與 dashboard 怎麼進 Grafana：內容由 `roles/github_runner` 放成帶 label 的 ConfigMap，這個 role 只負責讓 Grafana 收得到。

共用池本身、它印出的 JSON 事件與排隊時間怎麼量，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)；k3s、打包與 airgap 匯入見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md)。操作步驟見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md) 與 [`../operations/troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md)，決策理由見 [`../adr/`](../adr/README.zh-TW.md)。

## 概觀

`monitoring` namespace 裡跑三個 helm release。Alloy 讀主機上每個 Pod 的 log 送進 Loki；Grafana 查 Loki，並放著共用池的 dashboard 與告警規則。不裝 Mimir、Tempo、kube-state-metrics：共用池的告警與 dashboard 只查 Loki，用不到 metric 與 trace。

## 名詞

| 名詞 | 意思 |
|---|---|
| 觀測元件（observability stack） | 三個 helm release：`loki`、`grafana`、`alloy`，都在 namespace `monitoring`（`lgtm_namespace`）。安裝順序照 `lgtm_releases`：Loki 先裝，Grafana 的 datasource 與 Alloy 的送出端才有對象。 |
| release（helm release） | helm 在叢集裡記錄的一次安裝。release 的紀錄一律用 helm 預設的 Secret driver。 |
| 收斂（converge） | 每次跑都把每個 release 調到 `versions.yml` 釘的 chart 版本與這個 role 產生的 values；已經一致時不動。 |
| dashboard | `roles/github_runner/files/ci-runner-dashboard.json` 這份 JSON。`github_runner` 把它放進 ConfigMap，Grafana 的 dashboard sidecar 收進去。目前只有一份，uid 是 `ci-runner`。在 Grafana UI 改了存不回去。 |
| CI dashboard | `ci-runner` 這份 dashboard。只查 Loki：`ci-runners` 裡 job 的排隊時間、有在 poll 的 scale set、共用池的故障、`job_cancelled_before_start` 的數量、listener 重啟與對帳缺漏、每個 repo 的名額，加上告警清單。資料是 listener 與對帳印到 stdout 的 JSON 事件；見 [CI 的告警與 dashboard](#ci-的告警與-dashboard)。 |
| 告警規則（alert rules） | Jinja 範本 `roles/github_runner/templates/ci-runner-alerts.yaml.j2`，render 出來是 Grafana 的 file provisioning 格式。`github_runner` 用 `github_runner_repos` render 之後放進 ConfigMap，Grafana 的告警 sidecar 收進去。 |
| sidecar | Grafana chart 的兩個 k8s-sidecar container，一個收 dashboard、一個收告警。兩個都是原生 sidecar，只收 `monitoring` 裡帶指定 label 的 ConfigMap（見[Grafana 的 dashboard 與告警 sidecar](#grafana-的-dashboard-與告警-sidecar)）。 |

## 運作方式

### 每次都收斂到釘住的版本

`deploy_observability.yml` 先唯讀確認 `deploy_k3s.yml` 跑過（見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md#部署的順序)），匯入 `lgtm_images`，再無條件跑 `observability_fs`。`observability_fs` 的順序：

1. 磁碟檢查（見[安裝前的磁碟檢查](#安裝前的磁碟檢查)）
2. render manifest，建 namespace `monitoring`
3. 建 Alloy 的 positions 目錄（見[資料放在哪、留多久](#資料放在哪留多久)）
4. Grafana 的 admin 密碼（見[Grafana 的 admin 密碼](#grafana-的-admin-密碼)）
5. 複製並驗證三個 chart
6. **三個 release 的降版檢查全部做完**
7. 建 Grafana 的 sidecar 讀 ConfigMap 用的 Role（見[Grafana 的 dashboard 與告警 sidecar](#grafana-的-dashboard-與告警-sidecar)）
8. 依序安裝三個 release
9. 套用 `monitoring` 的 NetworkPolicy

降版檢查集中在前面，不會裝完前兩個 release 才在第三個停下來。

| release | chart | 版本 |
|---|---|---|
| `loki` | `grafana/loki` | 7.7.0 |
| `grafana` | `grafana-community/grafana` | 14.7.1 |
| `alloy` | `grafana/alloy` | 1.16.0 |

三個共通的做法：

- chart 從 `bundle/charts/` 複製到 `/var/lib/gh-self-runner/charts/`，再對 `versions.yml` 釘的 sha256 驗一次。不符就停，什麼都還沒裝。
- 用這個 repo 的 helm（`/var/lib/gh-self-runner/bin/helm`），`KUBECONFIG` 是 `/etc/rancher/k3s/k3s.yaml`。
- values 經 stdin（`--values -`）交給 helm，不放在 argv。
- release 不存在、chart 版本不同、狀態不是 `deployed`，或 `helm get values` 跟這次產生的 values 不同時，才跑 `helm upgrade --install --wait --timeout 15m`。其他情況不動，也不回報 changed。`helm upgrade` 即使沒有任何變化也會多一個 revision，所以先比對。
- **只升不降**：現有 release 的 chart 比目標新，或讀不出版本，就停下來。版本只比 `x.y.z`，後綴忽略。要降版得先改 `versions.yml`。
- 所有映像都是 tag 加 digest、`pullPolicy: Never`。Alloy 的映像只寫 `image.digest`、不寫 tag：chart 拿 `image.tag` 當 `app.kubernetes.io/version` 這個 label，`tag@digest` 不是合法的 label 值，API server 會拒絕整個安裝。所以 Pod 寫的是 `repository@sha256:…`，靠 airgap 匯入時補上的那個名稱找到映像。

### 安裝前的磁碟檢查

第一步就量 `lgtm_local_path_dir`（local-path 的目錄 `/var/lib/rancher/k3s/storage`）所在檔案系統的剩餘空間，算的是一般使用者可用的部分，不含 root 保留區。低於 `lgtm_min_free_gb`（預設 25）就停，什麼都還沒改。變數名稱寫 GB，實際比的單位是 GiB。目錄還不存在時，量最近一個存在的上層目錄。判斷在 `files/disk_check.py`；它什麼都不寫，所以 `--check` 時照跑。

`site.yml` 的 preflight 在動主機之前，以 root 跑同一份 `disk.yml`、用同一個門檻。所以整套部署時，磁碟不夠會在裝 k3s 之前就停下。

25 是推估值：PVC 合計 12Gi（Loki 10Gi、Grafana 2Gi），乘 1.75 留給 containerd 的映像與 kubelet 的驅逐門檻，約 21，取整到 25。實際空間不同時在 inventory 覆寫：`local` 在 `inventories/local/group_vars/local.yml` 把 PVC 縮成 Loki 4Gi、Grafana 1Gi，門檻是 5 乘 1.75 約 9，取整到 10。

這道檢查存在的原因是資料跟 containerd 的映像在同一顆磁碟上。**磁碟滿了，kubelet 會驅逐 Pod，也可能回收映像；映像是 `imagePullPolicy: Never`，被清掉就起不來，而且不會自己恢復。**

### 資料放在哪、留多久

| 元件 | 儲存 | 大小（PVC 的值） | 保留 |
|---|---|---|---|
| Loki | SingleBinary，local-path PVC，`object_store: filesystem`，`replication_factor: 1` | 10Gi | 720h |
| Grafana | local-path PVC | 2Gi | |
| Alloy 的 positions | 主機目錄 `lgtm_alloy_storage_dir`（`/var/lib/gh-self-runner-lgtm/alloy`），root 擁有、0700 | | |

- local-path 的 PVC 不會真的限制用量，上表的大小只是分配與告警的依據。
- Loki 只限制資料留多久，沒有大小上限，所以另外設了寫入速率的上限（`group_vars/all/lgtm.yml` 的 `lgtm_limits.loki`：每秒 4MB、burst 6MB，每個 stream 3MB、burst 15MB）。這些數字是推估值，沒有量測。
- Alloy 的 positions 放在主機目錄而不是 emptyDir，Pod 重建後才能從上次讀到的位置接著讀。放 emptyDir 的話，Alloy 會從頭重讀每個 Pod 的 log，舊的那些會被 Loki 以 `entry too far behind` 拒收。

### Alloy 收什麼

Alloy 是 DaemonSet，只做一件事：讀主機的 `/var/log/pods`（唯讀的 hostPath），用 `discovery.kubernetes` 找到 Pod，補上 `namespace`、`pod`、`container` 三個 label，用 `stage.cri` 拆掉 containerd 的時間戳與串流標記，再送進 Loki（`http://loki.monitoring.svc.cluster.local:3100/loki/api/v1/push`）。程式印的 JSON 事件原樣進 Loki。

- 不開 OTLP，不 scrape metric。
- ClusterRole 只有 Pod 的 `get`、`list`、`watch`，讀不到 Secret。
- Alloy 以 root 跑（才讀得到 root 擁有的 log 檔），其餘權限全部拿掉：沒有 capability、不能提權、seccomp `RuntimeDefault`、根目錄唯讀。唯一可寫的是 positions 目錄。
- `monitoring` 的 Pod Security Admission 層級是 enforce `privileged`，因為 Alloy 要掛 hostPath。

### Grafana 的 admin 密碼

Secret `grafana-admin`（在 `monitoring`，`lgtm_grafana_secret`）不存在時，Ansible 產生 32 個英數字元的隨機密碼建它，帳號是 `admin`。已經存在就不動，不會蓋掉管理者改過的密碼。密碼只經 stdin 交給 `kubectl`：不進 argv、不寫進主機的檔案、不在 helm 的 values 裡，也不經過 Mac。

Grafana 不開 ingress，設 `allow_sign_up: false`，要看時用 `kubectl port-forward`。`grafana.ini` 關掉了使用統計回報與更新檢查。

### Grafana 的 dashboard 與告警 sidecar

dashboard 與告警規則都不在 Grafana 的 helm values 裡，也不由這個 role 管。`github_runner` 把它們放成 `monitoring` namespace 裡帶 label 的 ConfigMap（見[CI 的告警與 dashboard](#ci-的告警與-dashboard)），再由 Grafana chart 的兩個 sidecar 收進 Grafana。這個 role 沒有任何 CI 的內容，所以改 dashboard 或規則不會讓 Grafana 的 release 跑 `helm upgrade`。

| | dashboard sidecar | 告警 sidecar |
|---|---|---|
| container（chart 14.7.1 取的名字） | `grafana-init-sc-dashboard` | `grafana-init-sc-alerts` |
| 收哪些 ConfigMap | `monitoring` 裡帶 `gh-self-runner/grafana-dashboard: "true"` 的 | `monitoring` 裡帶 `gh-self-runner/grafana-alert: "true"` 的 |
| 寫到哪 | `/tmp/dashboards`（provider 讀這裡） | `/etc/grafana/provisioning/alerting` |
| 怎麼通知 Grafana | POST `/api/admin/provisioning/dashboards/reload` | POST `/api/admin/provisioning/alerting/reload` |
| 健康檢查埠 | 8084 | 8081 |

- **兩個都是原生 sidecar**：`initDashboards: true`、`initAlerts: true`，加上 `restartPolicy: Always` 與 `startupProbe`（`/healthz`，埠同上表）。兩個 sidecar 的 startupProbe 都通過之後 Grafana 才啟動，所以一起來就帶著 dashboard 與規則。兩個 sidecar 依序啟動，各有 5 分鐘的寬限（每 2 秒一次、150 次）：`local` 的 sidecar 映像靠 Rosetta 執行，冷啟動到 health server 起來實測要 1 到 2 分多鐘，整個 Pod 約 5 分鐘才 Ready。init 模式下 chart 不再 render 一般的 sidecar container，所以每個 sidecar 只出現一次（`tests/test_lgtm_charts.py` 檢查沒有重複的 container）。
- **chart 14.7.1 的 init 版告警 sidecar 沒有 reload 的 URL 與帳密**（只有一般版有）。不補的話，改了規則，以及移除時的 `deleteRules`，都要等 Grafana 重啟才生效。所以 `grafana.yaml.j2` 用 `sidecar.alerts.env` 補上 `REQ_URL`、`REQ_METHOD`，帳密 `REQ_USERNAME`、`REQ_PASSWORD` 則用 `envValueFrom` 的 `secretKeyRef` 從 admin 的 Secret（`lgtm_grafana_secret`）讀，不寫進 values。
- **只收 ConfigMap**：`resource: configmap`、`searchNamespace: [monitoring]`，不看 Secret，也不看別的 namespace。
- **不用 chart 自己建的 RBAC**：chart 的 ClusterRole 與 Role 都有 `configmaps` 加 `secrets` 的 `get`、`list`、`watch`。這個 role 自己建 Role `grafana-sidecar`（`lgtm_grafana_sidecar_role`，`grafana-sidecar-rbac.yaml.j2`），只有 `monitoring` 裡 `configmaps` 的 `get`、`list`、`watch`。chart 設 `rbac.namespaced: true` 加 `rbac.useExistingRole`，只建一個指到它的 RoleBinding，不建 ClusterRole 與 ClusterRoleBinding。`tests/test_lgtm_charts.py` 檢查整份 render：沒有 ClusterRole、唯一的綁定指到這個 Role、任何 RBAC 物件都沒有 `secrets`。這個 Role 要在安裝 release 之前建好。
- **provider**：一個 file provider `gh-self-runner`（沿用以前 values 裡的名稱，升級時 Grafana 認得是同一個 provider，不會留下孤兒 dashboard），**不寫死資料夾**，`allowUiUpdates: false`（在 UI 或用 API 存檔會被拒，要改就改 repo 裡的 JSON），`disableDelete: false`（ConfigMap 刪掉、檔案消失時 Grafana 跟著刪 dashboard，移除共用池靠這個），`foldersFromFilesStructure: true`。約每 30 秒（`updateIntervalSeconds` 的預設值）重掃一次。dashboard 放進哪個資料夾，由 ConfigMap 的 annotation `gh-self-runner/grafana-folder`（`lgtm_grafana_folder_annotation`，也就是 chart 的 `sidecar.dashboards.folderAnnotation`）決定：sidecar 把檔案寫進同名的子目錄，Grafana 依標題找同名的最上層資料夾，把 dashboard 放進去（找不到就建一個）。沒有 annotation 的放 General。**provider 寫死資料夾的話，Grafana 每次重掃都會把那個資料夾建回來**（v13.3.2 的 `storeDashboardsInFolder`），移除共用池之後刪了又出現（2026-12-18 在 `local` 實測）。`foldersFromFilesStructure` 只替真的有 dashboard 檔案的目錄建資料夾。
- **資源**：兩個 sidecar 各用一份 `lgtm_resources.grafana_sidecar`（預設與 `local` 都是 cpu 100m、memory 128Mi，requests 等於 limits，Grafana 的 Pod 才維持 Guaranteed）。沒有量測，是推估值。
- 映像 `quay.io/kiwigrid/k8s-sidecar:2.14.3` 在 `lgtm_images` 裡，一樣是 tag 加 digest、`imagePullPolicy: Never`。

datasource 只有一個：Loki，uid `loki`。

dashboard JSON 的寫法：

| 規則 | 違反時 |
|---|---|
| JSON 的 `uid` 是 `ci-runner`（移除時從這個檔案讀出 `github_runner_dashboard_uid`，依它查 dashboard） | 單元測試擋下 |
| `id: null`、`editable: false` | 單元測試擋下 |
| 每個面板與每個查詢都明寫 `datasource: {"type": ..., "uid": ...}`，uid 只能是 `loki` | 單元測試擋下 |
| 整份沒有 `${DS_` 字串、沒有 `__inputs`（那是匯入用的變數，provisioning 不會代換） | 單元測試擋下 |
| 查詢只用現有的 label：`namespace`、`pod`、`container`，以及 JSON 事件的欄位 | 查不到資料，面板顯示 No data |

告警規則的寫法：

- 規則檔是 Grafana 的 file provisioning 格式（`apiVersion: 1`、`groups`）。`folder` 用 `github_runner_grafana_folder`（`CI`），跟 dashboard 資料夾的 annotation 用同一個變數。Grafana 13.3.2 的這個格式沒有資料夾 uid，所以 Grafana 依標題找資料夾，找不到就建一個。兩邊都經 Grafana 的搜尋索引找，而索引會落後剛建好的資料夾：兩次查找隔得很近時，可能各建一個 `CI` 資料夾，dashboard 在一個、規則在另一個（[#82](https://github.com/libterty/GH-Self-Runner/issues/82)）。所以部署時先用固定的 uid 建好資料夾（[CI 內容的部署與移除](#ci-內容的部署與移除)的第 2 步）。檔裡只有規則群組，沒有 contact point 與 notification policy。
- 檔案內容原樣放進 ConfigMap，不經過 Helm 的 `tpl`，所以可以寫 Grafana 的 Go 模板（兩個左大括號）。
- 每條規則的 `noDataState` 與 `execErrState` 都是 `Alerting`。正常狀態下查詢本身要回 0（用 `or vector(0)` 補值），不然正常時反而是 No Data。
- 在 Grafana UI 改了存不回去。不開 Loki 的 ruler。

### CI 的告警與 dashboard

共用池的量測（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#排隊時間的對帳)）由 Grafana 評估告警。規則在 `roles/github_runner/templates/ci-runner-alerts.yaml.j2`，由 `deploy_runner.yml` render 後放進 Grafana：

- 規則群組 `ci-runner` 放在 `CI` 資料夾，每 1 分鐘評估一次，`for: 0s`。
- 不設 contact point，不寄信、不送 Slack；狀態只在 Grafana 的告警頁與 API（`/api/prometheus/grafana/api/v1/alerts`）看得到。**沒有人打開告警頁，就等於沒有告警。**
- 資料來源只有 Loki（`{namespace="ci-runners"}` 的 JSON 事件）。
- 查不到資料（No Data）與查詢失敗都會進入 Firing。**No Data 設成 Normal 的話，listener 或對帳停了、log 沒進 Loki，告警都會顯示正常。**
- 查詢用的事件名稱與欄位由 `tests/ci_events.py` 鎖住，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#stdout-事件)。
- 事件只從印它的 container 讀：對帳的事件限定 `container="reconcile"`，listener 的事件限定 `container="listener"`，沒有任何規則讀 `container="probe"`。**runner Pod 的 stdout 是 job 的輸出，不限定 container 的話，job 印一行假的 JSON 就能觸發或壓掉告警。** 暫停中的 `ci-runner-job-stuck` 還沒有限定 container，它的說明寫著取消暫停前要補上。

規則群組裡有八條規則，前五條是看 listener 與對帳事件的健康規則：

| uid | 標題 | 狀態 | 什麼時候 Firing |
|---|---|---|---|
| `ci-runner-listener-not-polling` | Listener is not polling | 啟用 | 每個 scale set 分開算：20 分鐘內來自 `container="listener"` 的 `poll_ok` 少於 1 筆。健康的 listener 至少每 5 分鐘印一筆 `poll_ok`，閒著時也一樣。涵蓋 listener 當掉或被縮到 0、session 一直開不起來、scale set 從沒完成對帳，以及 log 沒進 Loki |
| `ci-runner-pod-retries-exhausted` | Runner Pods keep failing | 啟用 | 每個 scale set 分開算：15 分鐘內至少一筆 `pod_retries_exhausted`，代表 runner Pod 連續失敗 3 次；之後 listener 不再替這個 scale set 建 Pod，直到有 runner 開始跑 job |
| `ci-runner-job-start-overdue` | Runner cannot pick up jobs | 啟用 | 每個 scale set 分開算：15 分鐘內至少一筆 `job_start_overdue`，代表有 job 已經指派 10 分鐘卻沒有 runner 開始跑 |
| `ci-runner-demand-read-failing` | Listener cannot read the queue | 啟用 | 每個 repo 分開算：20 分鐘內 `demand_read_failed` 達到這段時間讀佇列次數的四分之三，次數由模板依 `demandInterval` 算出（預設 15 秒：80 次，60 筆觸發；`30s`：30 筆；`1m`：15 筆），不論間隔多長，都代表約 15 分鐘幾乎一直失敗。`demandInterval` 只能是整數秒或整數分鐘、最多 `5m`，否則部署在改任何東西之前就停下。`demand_rate_limited` 不算 |
| `ci-runner-reconcile-missing` | Reconcile is not running | 啟用 | 20 分鐘內來自 `container="reconcile"` 的 `reconcile_cycle` 少於 1 筆（連續漏了 4 次）：CronJob 沒跑、每次都撞到期限、映像沒匯入，或 log 沒進 Loki |
| `ci-runner-job-stuck` | Job may be stuck (not implemented) | 暫停 | 10 分鐘內出現 `job_stuck`。目前沒有程式印這個事件 |
| `ci-runner-pod-unschedulable` | Runner Pod cannot be scheduled | 啟用 | 15 分鐘內出現 `pod_unschedulable`：有 runner Pod 因為節點放不下，停在 Pending 超過 30 分鐘。沒有事件時查詢回 0 |
| `ci-runner-queue-slo` | Queue time exceeds SLO | 暫停 | 來自 `container="reconcile"` 的 `job_queue_time` 的 1 小時 p95（依 repo、事件類型、優先級）超過門檻。門檻要等累積兩週的資料才訂，現在的 0 只是占位，取消暫停前必須（MUST）改掉 |

- 規則 1 與 4 在部署時依 `github_runner_repos` 替每個 scale set 或每個 repo 補一條 0：規則 1 用 scale set 名稱（`<scaleSetPrefix><repo 名稱>-push` 與 `<scaleSetPrefix><repo 名稱>-pr`），規則 4 用每個 `url` 取出的 `owner/name`。所以加減被服務的 repo 不用改規則。**哪個 scale set 或 repo 沒補到 0，它什麼都沒印時就會整條消失，告警永遠不響，也不會有任何錯誤。** `tests/test_ci_runner_alerts.py` 用 2 個 repo 的範例清單 render 模板，預期規則 1 有 4 條 0、規則 4 有 2 條。規則 2 與 3 健康時跟其他規則一樣回 0。
- 五條健康規則的門檻都是暫定，在正式主機上跑兩週後重新檢討。
- listener 中斷約 10 分鐘後自己恢復（2026-12-20 在 `local` 看到的狀況：兩段各約 10 分鐘內重啟 9 次）時，規則 1、3、4、5 都不響；規則 2 只有在這段期間 runner Pod 連續失敗 3 次才響。listener 縮到 0 個 replica 25 分鐘時，每個 scale set 的規則 1 都會響，listener 恢復 poll 後 10 分鐘內回到 Normal。還沒驗證（見[驗證到哪裡](#驗證到哪裡)）。
- listener 的 `reconciled`、`listener_start`、`session_conflict_retry`、`poll_failed`、`slot_granted`、`reconcile_gap` 與 `pod_create_failed` 不發告警，只放在 dashboard 上。理由見 [ADR-0006](../adr/0006-pool-health-without-synthetic-jobs.zh-TW.md)。

dashboard `ci-runner`（`roles/github_runner/files/ci-runner-dashboard.json`）只查 Loki，內容有：job 排隊時間的 p95 與 p50（依 repo、事件類型、優先級）；選定時間範圍內的 p95 與 job 數；有在 poll 的 scale set（每個 scale set 的 `poll_ok` 數量）；共用池的故障（每個 scale set 的 `job_start_overdue`、`pod_retries_exhausted`、`pod_create_failed`、`pod_failed_reclaimed` 與 `pod_pending_reclaimed` 數量）；`job_cancelled_before_start` 的數量與選定範圍內的總數；listener 重啟（`listener_start`）與對帳缺漏（每個 repo 的 `reconcile_gap`）；每個 repo 的名額（`repo_slots` 的佔用與上限），以及因為 repo 上限沒分到名額的次數（`slot_repo_capped`）；最後是告警清單。排隊時間與取消的面板讀 `container="reconcile"`；v0.4.0 以前記在 `container="probe"` 底下的資料不顯示，Loki 保留 720 小時。沒有任何查詢用到 `probe_*` 事件。

v0.4.0 跟著探測一起拿掉的規則與面板，以及換成什麼：

| 原本 | 用到 | 現在 |
|---|---|---|
| 規則 `ci-runner-probe-failing`「Runner cannot pick up jobs」 | `probe_sample` | 拿掉。由規則 1、2、3 取代，標題移給規則 3 |
| 規則 `ci-runner-probe-cycle-missing`「Probe is not running」 | `probe_cycle` | 拿掉。由規則 5 取代，它也是對帳唯一的存活訊號 |
| 面板「Probe success rate」 | `probe_sample` | 拿掉。由面板「Scale sets polling」取代 |
| 面板「Probe queue_seconds」 | `probe_sample` | 拿掉，不補：它量的是合成 job 從觸發到開始的時間；真實 job 的排隊時間在排隊時間的面板 |
| 面板「Probe failures (by result)」 | `probe_sample` | 拿掉。由面板「Pool faults」取代 |
| 面板「How to read this」 | 文字提到 `probe_sample` | 改寫成不提探測 |
| 三個排隊時間面板、兩個 `job_cancelled_before_start` 面板與規則 `ci-runner-queue-slo` | `container="probe"` 的 `job_queue_time`、`job_cancelled_before_start` | 查詢不變，改成 `container="reconcile"` |
| （無） | | 新面板「Listener restarts and reconcile gaps」 |

- 兩個舊 uid 列在規則檔的 `deleteRules`，部署時會從 Grafana 刪掉；**規則離開檔案時 Grafana 不會刪掉已經 provision 的規則**，不列的話，名稱帶探測的規則會一直留著。刪不存在的規則不會失敗。

**接受的取捨：沒有合成 job，沒有真實 job 的被服務 repo 就沒有端到端的訊號。**

| 狀況 | 有探測時（v0.4.0 以前） | 現在 |
|---|---|---|
| 所有 repo 都閒著時共用池壞掉 | 「Runner cannot pick up jobs」在 15 到 20 分鐘內響 | 要等真實 job 排隊才有告警；壞掉後第一個真實 job 會卡住，規則 2 或 3 在它被指派後 10 到 25 分鐘響 |
| listener 掛掉或保不住 session | 探測逾時，15 到 20 分鐘內告警 | 「Listener is not polling」在 20 分鐘內響，閒著時也一樣 |
| listener 的 PAT 在某個 repo 失去 Actions 讀取 | 沒有告警（探測用自己的 PAT） | 「Listener cannot read the queue」在 20 分鐘內響 |
| 閒著時某個 repo 在 GitHub 那邊的指派出問題 | 探測逾時 | 要等真實 job 排隊才發現 |

### CI 內容的部署與移除

dashboard 與告警規則的生命週期由 `roles/github_runner` 管，跟共用池一起部署與移除（`deploy_runner.yml`）。為什麼這樣分工見 [ADR-0005](../adr/0005-grafana-sidecars-owned-by-the-runner-role.zh-TW.md)。

**部署（`github_runner_state: present`）**

1. 動任何東西之前，先唯讀確認 `monitoring` 裡 Grafana 的 Deployment（`github_runner_grafana_deployment`）的 init container 同時有 `grafana-init-sc-dashboard` 與 `grafana-init-sc-alerts`。沒有就停下，要求先跑 `make deploy-observability ENV=<環境>`：沒有 sidecar 的 Grafana 不會收 ConfigMap，放了也不會有 dashboard 與告警，而且不會有任何錯誤。`--check` 時只警告。
2. 整個共用池部署完之後，從告警 sidecar 裡建 CI 資料夾（`grafana_api.py ensure-folder`）：uid 固定為 `gh-self-runner-ci`（`github_runner_grafana_folder_uid`）、標題 `CI` 的最上層資料夾，已經有就不動。如果已經有別的最上層資料夾叫 `CI`（舊版留下的，見下面升級的那段），什麼都不建，列出那些資料夾的 uid 後停下。固定的 uid 已經存在但標題不同時當錯誤停下：規則檔會找不到它。接著等 Grafana 依標題的搜尋（`GET /api/search?type=dash-folder&query=CI`）回傳這個資料夾，而且沒有別的最上層資料夾叫 `CI`（每 5 秒問一次，最多 12 次）。`--check` 時這些都不跑。
3. 經 `kube` 的 `apply.yml` 套用兩份 ConfigMap（`ci-grafana.yaml.j2`）：`grafana-dashboard-ci-runner`（資料鍵 `ci-runner.json`，label `gh-self-runner/grafana-dashboard: "true"`，annotation `gh-self-runner/grafana-folder: CI`）與 `grafana-alert-ci-runner`（資料鍵 `ci-runner.yaml`，label `gh-self-runner/grafana-alert: "true"`），兩份都帶 `gh-self-runner/managed-by`。內容沒變就不動。

**升級既有的安裝**：先跑 observability（`helm upgrade` 之後 values 不再帶 `dashboardsConfigMaps` 與 `alerting`）。sidecar 會認領同名、同 label 的 dashboard ConfigMap，不會多出第二份。舊 values 建的規則還留在 Grafana 的資料庫裡；之後 `deploy_runner.yml` 套用的規則用相同的 uid，會就地更新，不會重複。

**從沒有固定資料夾 uid 的版本升級**不會自己收斂：Grafana 依標題建的 `CI` 資料夾（一或兩個，uid 是亂數）會留著，部署停在第 2 步，不動 CI 的內容。既有的 dashboard 與規則在檔案改變之前會留在原來的資料夾，在舊資料夾旁邊多建一個新的也收不回它們。照 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#觀測元件) 清掉舊資料夾一次，再部署一次。

**移除（`github_runner_state: absent`）**：等共用池的物件都刪掉之後才做，所以 Grafana 有狀況時不會擋住共用池的移除。每一步都可以重跑。順序是「刪規則、確認、才刪 ConfigMap」：

1. 先在告警 sidecar 裡問 Grafana 這些規則還在不在（唯讀，`--check` 也會查）。uid 是規則群組裡的八條規則，加上規則檔最上層 `deleteRules` 列的兩個舊探測 uid；部署後兩個舊 uid 已經不在，算是已刪除。都沒了（例如重跑移除）就跳過第 2、3 步，不再建一份只有 `deleteRules` 的 ConfigMap 又刪掉，所以第二次跑是 `changed=0`。
2. 把告警 ConfigMap 換成只有 `deleteRules`（`apiVersion: 1`、第 1 步的十個 uid、`orgId: 1`）的那一份。名稱、label、資料鍵都不變，sidecar 換掉同一個檔案並 reload，Grafana 就刪掉規則。**Grafana 在檔案消失時不會刪 provisioning 建的規則，只有 `deleteRules` 會刪。** 刪不存在的規則不會失敗。uid 從規則檔讀，不另外寫一份。

3. 在告警 sidecar 裡打 Grafana 的 API，確認每條規則的 `GET /api/v1/provisioning/alert-rules/<uid>` 都回 404。還有規則在就每 5 秒重試，最多 24 次（2 分鐘），之後失敗。格式不對的 uid 一定回 404，所以從規則檔讀出的 uid 如果不是非空的 Grafana uid 清單（英數字、`-`、`_`，最多 40 個字元），移除會在步驟 1 之前直接報錯停下；腳本本身也會拒絕這種 uid，不會拿去查。
4. 確認之後，才刪告警 ConfigMap，再刪 dashboard ConfigMap。已經不在的不算變更。
5. 等 provider 把 dashboard 刪掉（`GET /api/dashboards/uid/ci-runner` 回 404；每 5 秒一次、最多 12 次）。
6. 找出所有 uid 是固定的 `gh-self-runner-ci`、或標題是 `CI`（`github_runner_grafana_folder`）的最上層資料夾，不是只看第一個：舊版可能留下兩個叫 `CI` 的資料夾。**每個都是裡面什麼都沒有才刪**（dashboard、子資料夾、告警規則、library panel 都算）；一個都找不到就當作已完成。任何一個清單查詢失敗（404、格式不對）都當錯誤停下，不當成「這類東西沒有」。裡面還有東西的資料夾不刪，只印 `[WARNING]`，不算錯誤；其他資料夾照樣刪。

為什麼在 sidecar 容器裡呼叫 API：`monitoring` 的 NetworkPolicy 只收同一個 namespace 的連線，Grafana 的映像是 distroless（沒有 shell 與 curl），而 k8s-sidecar 的映像有 Python。用 `kubectl exec --stdin` 在告警 sidecar 裡跑 `python3 -`，把 `roles/github_runner/files/grafana_api.py` 從 stdin 送進去。帳密是容器自己的環境變數，不經過 Ansible，所以任何 task 的輸出都不會出現密碼。

特殊情況：

- `monitoring` namespace 或 Grafana 的 Deployment 不存在：印 `[WARNING]`，Grafana 裡沒有東西可以清。還留著的兩份 ConfigMap 照樣刪（`--ignore-not-found`），不然之後再裝 observability 時，它們又會被收進 Grafana。
- Deployment 在，但沒有兩個 sidecar（舊版的 release，CI 的內容還在 Grafana 的資料庫裡）：停下，要求先跑 `make deploy-observability ENV=<環境>`，再重跑 `make remove-runner ENV=<環境>`。這時共用池已經刪掉了。
- 叢集讀不到的 `--check`：整段跳過並警告。叢集讀得到的 `--check`：`command` 類的 task 不執行，所以什麼都不會刪；只有第 1 步的唯讀查詢會進容器。

### 誰連得到 monitoring

NetworkPolicy `same-namespace-only` 讓 `monitoring` 的每個 Pod 只收同一個 namespace 的連線。

共用池的 listener 與對帳不連 `monitoring`：它們只把 JSON 事件印到 stdout，由 Alloy 收 Pod 的 log 送進 Loki。所以 `monitoring` 沒有放行 `ci-runners` 的規則。runner Pod 的 egress 規則也擋掉整個叢集網段，連不到 Loki（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#runner-pod-的網路)）。

`kubectl port-forward` 不經過 NetworkPolicy。Grafana 只有 admin 一個帳號，看得到所有 namespace 的 log。之後要開更多帳號時，先重新評估權限。

## 合約

### 版本與雜湊從哪來

| 值 | 檔案 |
|---|---|
| 三個 chart 的 repo、名稱、版本、sha256 | `group_vars/all/versions.yml` 的 `lgtm_charts` |
| 映像的 tag 與 digest | `group_vars/all/images.yml` 的 `lgtm_images` |
| 保留、大小、資源、寫入上限、磁碟門檻、positions 目錄 | `group_vars/all/lgtm.yml` |
| sidecar 的映像 | `group_vars/all/images.yml` 的 `lgtm_images`（`k8s-sidecar`） |
| sidecar 的 label、資料夾 annotation、Role 名稱、資源 | `group_vars/all/lgtm.yml`（`lgtm_grafana_*`、`lgtm_resources.grafana_sidecar`） |
| dashboard 的 JSON | `roles/github_runner/files/ci-runner-dashboard.json` |
| 告警規則 | `roles/github_runner/templates/ci-runner-alerts.yaml.j2` |
| ConfigMap 與 Grafana 容器的名稱、移除時的等待次數 | `group_vars/all/github_runner.yml`（`github_runner_grafana_*`） |

> **改了 chart 版本或 values，`lgtm_images` 要跟著重查：映像清單是 chart 在這組 values 下 render 出來的 image，chart 換了映像而清單沒換，打包不會報錯，Pod 會停在 `ErrImageNeverPull`。** `tests/test_lgtm_charts.py` 會 render 並比對（需要 helm 與外網；本機沒有 helm 時跳過，CI 一定要有）。

### 寫死的名稱

下表的值由好幾個地方各自寫死，彼此不互相讀。改其中一個時，要同時改其他用到它的地方，不然掛載或查詢會靜靜地失效：

| 用途 | 值 | 誰寫、誰讀 |
|---|---|---|
| Loki 的位址 | `http://loki.monitoring.svc.cluster.local:3100` | `alloy.yaml.j2` 送；`grafana.yaml.j2` 的 datasource 讀 |
| 資料來源的 uid | `loki` | `grafana.yaml.j2`；dashboard 的每個查詢；告警規則 |
| dashboard 的 ConfigMap | `grafana-dashboard-ci-runner`，在 `monitoring`，資料鍵 `ci-runner.json`，label `gh-self-runner/grafana-dashboard: "true"` 與 `gh-self-runner/managed-by: gh-self-runner` | `github_runner` 建與刪；Grafana 的 dashboard sidecar（`grafana.yaml.j2` 的 `sidecar.dashboards.label`）讀 |
| 告警的 ConfigMap | `grafana-alert-ci-runner`，在 `monitoring`，資料鍵 `ci-runner.yaml`，label `gh-self-runner/grafana-alert: "true"` 與 `gh-self-runner/managed-by: gh-self-runner`。移除時內容換成只有 `deleteRules`，名稱、label、資料鍵要一樣 | `github_runner` 建、換、刪；Grafana 的告警 sidecar 讀 |
| Grafana 的 provider | 一個 file provider `gh-self-runner`，不寫死資料夾，`foldersFromFilesStructure: true`，`allowUiUpdates: false`，`disableDelete: false`；資料夾由 ConfigMap 的 annotation `gh-self-runner/grafana-folder` 決定 | `grafana.yaml.j2` |
| CI 資料夾的標題 | `CI` | `github_runner_grafana_folder`：dashboard ConfigMap 的 annotation；告警規則檔的 `folder`；`github_runner` 建的資料夾；移除時刪掉這個標題的空的最上層資料夾 |
| CI 資料夾的 uid | `gh-self-runner-ci` | `github_runner_grafana_folder_uid`：`github_runner` 套用 ConfigMap 之前用它建資料夾，移除時刪掉。不能跟任何 dashboard 的 uid 相同（Grafana 的舊版儲存把資料夾與 dashboard 放在同一個 uid 空間） |
| Grafana 的 Deployment 與 sidecar 的名稱 | `grafana`、`grafana-init-sc-dashboard`、`grafana-init-sc-alerts` | chart 14.7.1 取的名字；`github_runner` 套用前確認、移除時 `kubectl exec` 進去；`tests/test_lgtm_charts.py` 對照 render 的結果 |
| sidecar 的 Role | `grafana-sidecar`（`lgtm_grafana_sidecar_role`），只有 `configmaps` 的 `get`、`list`、`watch` | `observability_fs` 建；chart 的 RoleBinding 指到它（`rbac.useExistingRole`） |
| log 的 label | `namespace`、`pod`、`container` | `alloy.yaml.j2` 加；告警規則與 dashboard 查 |
| 事件的名稱與欄位 | 見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#stdout-事件) | listener 與對帳印；告警規則與 dashboard 查；`tests/ci_events.py` 鎖住 |

## 限制

### dry-run 能驗到什麼

叢集讀不到的 `--check`（見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md#dry-run-能驗到什麼)）裡，`observability_fs` 印 `[WARNING] --check: …` 並跳過：

| 沒驗到的事 |
|---|
| 三個 release 的現況。一律當成還沒安裝，所以降版檢查沒有實際驗證 |
| Grafana 的 admin Secret 在不在 |
| sidecar 的 Role 與 NetworkPolicy 跟叢集的差異 |

磁碟檢查什麼都不寫，所以 `--check` 時照跑。

叢集讀得到時，`helm upgrade --install` 仍然是 `--check` 會跳過的 command task。取而代之的是：每個會安裝或升級的 release，dry-run 都印一行 `--check: helm release <名稱> will install`（或 `will upgrade`），並算成 changed。這一行只印 release 名稱，不印 values。升級本身、新的 values 能不能用，只有正式跑才看得到。

### 安裝或升級時兩條 CI 告警會響一次

**全新安裝，或從不會印 `poll_ok` 與 `reconcile_cycle` 的版本升級時，「Listener is not polling」會對每個 scale set 響到 listener 印出第一筆 `poll_ok`，「Reconcile is not running」會響到第一筆 `reconcile_cycle`，聯絡點各收到一次誤報。** 兩條規則都是 `for: 0s` 且 `noDataState: Alerting`。`local`（2026-12-21）上分別在 05:11 到 05:12、05:11 到 05:17 是 Alerting。之後 listener 重啟不會觸發，因為窗口裡還有先前的 `poll_ok`。追蹤在 [#73](https://github.com/libterty/GH-Self-Runner/issues/73)。

## 驗證到哪裡

- **測試鎖住的**：dashboard JSON 的格式、uid 與資料來源，以及 Grafana 的 provider 設定（`tests/test_grafana_dashboards.py`）；Grafana、Loki、Alloy 的 values 在三個 chart 下 render 出來的物件，包括兩個原生 sidecar 沒有重複的 container、startupProbe 的埠、只收帶 label 的 ConfigMap、告警 sidecar 有 reload 的帳密、values 裡沒有 CI 內容、**Grafana 的 ServiceAccount 在整份 render 裡沒有任何 `secrets` 權限**、Alloy 的 ClusterRole 與唯讀掛載，以及用 `alloy validate` 驗設定檔語法（`tests/test_lgtm_charts.py`，需要 helm、docker 與外網）；告警規則的查詢、container 限定與 repo 清單（`tests/test_ci_runner_alerts.py`）；ConfigMap 的模板、移除的順序與條件，以及 `grafana_api.py` 對本機假 Grafana 的行為（`tests/test_ci_grafana.py`）；觀測元件是 Guaranteed（`tests/test_guaranteed_qos.py`）；磁碟檢查的判斷（`tests/test_observability_fs.py`）；叢集讀不到時 dry-run 跑得完（`tests/test_check_mode.py`）。
- **在 `local` 驗過的（2026-12-18）**：三個 release 部署成功；兩個原生 sidecar 先同步完，Grafana 才啟動（冷啟動時告警 sidecar 要 1 到 2 分多鐘，整個 Pod 約 5 分鐘才 Ready，startupProbe 因此給 5 分鐘）；`rbac.useExistingRole` 的 Role 夠 sidecar 讀 ConfigMap，Grafana 的 ServiceAccount 在 `ci-runners`、`monitoring`、`kube-system`、`default` 都讀不到 Secret，chart 舊的 ClusterRole 已經不在；從舊版升級時 sidecar 認領了既有的 dashboard ConfigMap，dashboard 只有一份；五條告警規則載入、health 是 `ok`，探測恢復後原本 firing 的兩條自己解除；Alloy 收到 `ci-runners` 的事件，dashboard 有資料；`make remove-runner` 在原生 sidecar 裡跑 `grafana_api.py`，`deleteRules` 刪掉五條規則（每條都是 404），dashboard 在 ConfigMap 刪除後消失。資料夾用 API 刪得掉，但當時 provider 寫死資料夾，30 秒內又被建回來，所以改成由 annotation 決定資料夾。改完重新部署後：dashboard 只有一份、在 `CI` 資料夾，跟五條告警規則在同一個資料夾；移除後資料夾、dashboard、規則都是 0，隔 40 秒（超過 provider 的重掃週期）仍然沒有被建回來；第二次 `make remove-runner` 是 `changed=0`。完整的 `make deploy-site ENV=local` 與第二次執行記錄在 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md#驗證到哪裡)。
- **在 `local` 驗過的（2026-12-19）**：Grafana 不存在、或還是舊版（沒有 sidecar）時的移除。Grafana 解除安裝後（`helm uninstall grafana`），`make remove-runner ENV=local` 印出沒有 Grafana 可清理的警告，刪掉共用池與留下的兩份 ConfigMap，結果是 `failed=0`；第二次跑是 `changed=0`。舊版用 `helm upgrade --reuse-values --set sidecar.alerts.enabled=false --set sidecar.dashboards.enabled=false` 模擬：`make remove-runner` 停下，訊息是「Run make deploy-observability ENV=<env> to upgrade Grafana first, then rerun make remove-runner」；`make deploy-observability` 升級了 release（`changed=1`），兩個 sidecar 回來了；之後 `make remove-runner` 跑過、`changed=0`，再跑一次還是 `changed=0`。有人直接在線上的 Deployment 拿掉 sidecar、沒動 release 時就不一樣：`make deploy-observability` 比對的是 release 的 values，不是線上的 Deployment，所以回報 `changed=0`、不會把 sidecar 補回來，`make remove-runner` 會一直停下（修法見 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#觀測元件)）。
- **還沒驗的**：固定的資料夾 uid（[#82](https://github.com/libterty/GH-Self-Runner/issues/82)）在實際部署上的行為：全新安裝時 dashboard 與八條規則是否都進 `gh-self-runner-ci` 資料夾、問 12 次是否夠搜尋找到新建的資料夾、移除時是否刪掉它，以及 [`troubleshooting.zh-TW.md`](../operations/troubleshooting.zh-TW.md#觀測元件) 裡的升級步驟；改成資料夾 annotation 之後重新部署是否 `changed=0`；Pod 重建後 positions 從上次的位置接著讀；`lgtm_resources` 是 Alloy 還收 metric 與 trace 時量的，只收 log 之後的用量要重量（`local` 已經先把 Loki 與 Alloy 縮到 512Mi）；sidecar 的 100m、128Mi 與等待的次數是推估值；`lgtm_limits` 與 `lgtm_min_free_gb` 沒有量測依據。
- **在 `local` 驗過的（2026-12-21）**，v0.4.0 升級後（`make deploy-runner ENV=local`，`main` 的 952fb6f）：Grafana 的 provisioning API 列出八個 CI 規則 uid（`ci-runner-job-stuck`、`ci-runner-queue-slo`、`ci-runner-pod-unschedulable`、`ci-runner-listener-not-polling`、`ci-runner-pod-retries-exhausted`、`ci-runner-job-start-overdue`、`ci-runner-demand-read-failing`、`ci-runner-reconcile-missing`），狀態都是 inactive、health 都是 `ok`；`ci-runner-probe-failing` 與 `ci-runner-probe-cycle-missing` 回 404。listener 替兩個 scale set 印的 `poll_ok` 相隔 5 分鐘，對帳印出 `gaps: 0` 的 `reconcile_cycle`（[`ci-runner.zh-TW.md`](ci-runner.zh-TW.md#在-local-實際驗證過的)）。
- **還沒驗證（v0.4.0）**：規則 2 到 5 真的響。沒有製造故障：真實 `job_start_overdue` 引發的「Runner cannot pick up jobs」、真實 `pod_retries_exhausted` 引發的「Runner Pods keep failing」、拿掉 listener PAT 的 Actions 讀取時的「Listener cannot read the queue」、停掉 CronJob 時的「Reconcile is not running」。查詢、門檻、補 0 的 series 與 container 限定由 `tests/test_ci_runner_alerts.py` 鎖住，事件由 controller 與對帳的測試鎖住。
- **已驗證（v0.4.0，`local`，2026-12-21）**：listener 縮到 0 個 10 分鐘時「Listener is not polling」維持 Normal；縮 25 分鐘時在最後一筆 `poll_ok` 之後 20 分鐘對兩個 scale set 都響了，listener 在 09:01:15 回來後，09:03:00（第一筆 `poll_ok` 09:02:16 之後一分鐘） 回到 Normal（[細節](ci-runner.zh-TW.md#驗證到哪裡)）。Grafana 的狀態歷史裡，05:17 到 08:12 之間沒有任何 CI 規則改變狀態，其中 05:40 到 07:08 沒有真實 job；八條 CI 規則在 05:2x 與 07:55 都是 inactive、health `ok`；07:55 那次是在一個 job 於同一個 scale set 上跑了 12 分鐘之後，也就是 b2ecd87 改用 job ID 追蹤之前會讓「Runner cannot pick up jobs」響的情況。dashboard 的 12 個面板在最近 3 小時的範圍都正常顯示，沒有查詢錯誤；排隊時間、scale set 輪詢、名額與 listener 重啟有資料，Pod 故障與取消沒有事件，顯示 No data。`docs/images/dashboard.png` 就是這時截的，repo 名稱換成 `example/repo`。
