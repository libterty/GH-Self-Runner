# 觀測元件

這份文件負責 `deploy_observability.yml`（`roles/observability_fs`）裝的觀測元件：Alloy 收 Pod 的 log、Loki 存、Grafana 看，包括版本怎麼收斂、什麼情況會停下來、資料放在哪、誰連得到；以及共用池的告警規則與 dashboard 怎麼進 Grafana：內容由 `github_runner` role 放成帶 label 的 ConfigMap，這個 role 只負責讓 Grafana 收得到。

共用池本身、它印出的 JSON 事件與排隊時間怎麼量見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)；k3s、打包與 airgap 匯入見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md)。操作步驟見 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md)，決策理由見 [`../adr/`](../adr/)。

不裝 Mimir、Tempo、kube-state-metrics：共用池的告警與 dashboard 全部查 Loki，用不到 metric 與 trace。

## 1. 核心名詞定義

| 名詞 | 英文對照 | 系統定義與範疇 |
|---|---|---|
| 觀測元件 | `observability stack` | 三個 helm release：`loki`、`grafana`、`alloy`，都在 namespace `monitoring`（`lgtm_namespace`）。安裝順序是 `lgtm_releases` 的順序：Loki 先，Grafana 的 datasource 與 Alloy 的送出端才有對象。 |
| release | `helm release` | helm 在叢集裡記的一次安裝。release 記錄一律用 helm 預設的 Secret driver。 |
| 收斂 | `converge` | 每次跑都把 release 調到 `versions.yml` 釘的 chart 版本與 role 產生的 values；已經一致時不動。 |
| dashboard | `grafana dashboard` | repo 裡 `roles/github_runner/files/ci-runner-dashboard.json` 的一份 JSON，由 `github_runner` 放進 ConfigMap，Grafana 的 dashboard sidecar 收進來。目前只有一份：`ci-runner`。在 Grafana UI 改了存不回去。 |
| CI dashboard | `ci-runner` | 只查 Loki：`ci-runners` 的 job 排隊時間、探測成功率與 `queue_seconds`、`job_cancelled_before_start` 數量、每個 repo 的名額，加告警清單。資料是 listener 與探測印到 stdout 的 JSON 事件。 |
| 告警規則 | `alert rules` | repo 裡 `roles/github_runner/files/ci-runner-alerts.yaml`，Grafana file provisioning 的格式，由 `github_runner` 放進 ConfigMap，Grafana 的告警 sidecar 收進來。 |
| sidecar | `grafana sidecars` | Grafana chart 的兩個 k8s-sidecar container（dashboard 與告警），都是原生 sidecar，只收 `monitoring` namespace 裡帶指定 label 的 ConfigMap（〈Grafana 的 dashboard 與告警 sidecar〉）。 |

## 2. 系統行為與約束

### 每次都收斂到釘住的版本

`deploy_observability.yml` 先唯讀確認 `deploy_k3s.yml` 跑過（見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md)〈部署的順序〉），匯入 `lgtm_images`，再跑 `observability_fs`，沒有任何條件。`observability_fs` 的順序：

1. 磁碟檢查（〈安裝前的磁碟檢查〉）
2. render manifest、建 namespace `monitoring`
3. 建 Alloy 的 positions 目錄（〈資料放在哪、留多久〉）
4. Grafana 的 admin 密碼（〈Grafana 的 admin 密碼〉）
5. 複製並驗三個 chart
6. **三個 release 的降版檢查全部做完**
7. 建 Grafana 的 sidecar 讀 ConfigMap 用的 Role（〈Grafana 的 dashboard 與告警 sidecar〉）
8. 依序安裝三個 release
9. 套用 `monitoring` 的 NetworkPolicy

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

### Grafana 的 dashboard 與告警 sidecar

Grafana 的 dashboard 與告警規則都不在 Grafana 的 helm values 裡，也不由這個 role 管：`github_runner` 把它們放成 `monitoring` namespace 裡帶 label 的 ConfigMap（〈CI 的告警與 dashboard〉），Grafana chart 的兩個 sidecar 收進 Grafana。這個 role 沒有任何 CI 的內容，改 dashboard 或規則不會讓 Grafana 的 release `helm upgrade`。

| | dashboard sidecar | 告警 sidecar |
|---|---|---|
| container（chart 14.7.1 的命名） | `grafana-init-sc-dashboard` | `grafana-init-sc-alerts` |
| 收哪些 ConfigMap | `monitoring` 裡帶 `gh-self-runner/grafana-dashboard: "true"` | `monitoring` 裡帶 `gh-self-runner/grafana-alert: "true"` |
| 寫到哪 | `/tmp/dashboards`（provider 讀這裡） | `/etc/grafana/provisioning/alerting` |
| 通知 Grafana | POST `/api/admin/provisioning/dashboards/reload` | POST `/api/admin/provisioning/alerting/reload` |
| 健康檢查埠 | 8084 | 8081 |

- **兩個都是原生 sidecar**：`initDashboards: true`、`initAlerts: true`，加 `restartPolicy: Always` 與 `startupProbe`（`/healthz`，埠同上）。Grafana 在兩個 sidecar 的 startupProbe 都通過之後才啟動，所以一起來就帶著 dashboard 與規則。兩個 sidecar 依序啟動，各有 5 分鐘的寬限（每 2 秒一次、150 次）：`local` 的 sidecar 映像靠 Rosetta 執行，冷啟動到 health server 起來實測要 1 到 2 分多鐘，整個 Pod 到 Ready 約 5 分鐘。chart 在 init 模式下不再 render 一般的 sidecar container，所以每個 sidecar 只出現一次（`tests/test_lgtm_charts.py` 檢查，沒有重複的 container）。
- **chart 14.7.1 的 init 版告警 sidecar 沒有 reload 的 URL 與帳密**（一般版才有）。不補的話，規則改了、移除時的 `deleteRules` 都要等 Grafana 重啟才生效，所以 `grafana.yaml.j2` 用 `sidecar.alerts.env` 與 `envValueFrom` 補上 `REQ_URL`、`REQ_METHOD`，帳密 `REQ_USERNAME`、`REQ_PASSWORD` 從 admin 的 Secret（`lgtm_grafana_secret`）的 `secretKeyRef` 讀，不寫進 values。
- **只收 ConfigMap**：`resource: configmap`、`searchNamespace: [monitoring]`，不看 Secret，不看別的 namespace。
- **RBAC 不用 chart 自己建的**：chart 的 ClusterRole 與 Role 都帶 `configmaps` 加 `secrets` 的 `get`、`list`、`watch`。這個 role 自己建 Role `grafana-sidecar`（`lgtm_grafana_sidecar_role`，`grafana-sidecar-rbac.yaml.j2`）：`monitoring` 裡只有 `configmaps` 的 `get`、`list`、`watch`。chart 用 `rbac.namespaced: true` 加 `rbac.useExistingRole` 只建指到它的 RoleBinding，不建 ClusterRole 與 ClusterRoleBinding。`tests/test_lgtm_charts.py` 檢查整份 render：沒有 ClusterRole、唯一的綁定指到這個 Role、任何 RBAC 物件都沒有 `secrets`。Role 要在安裝 release 之前建好。
- **provider**：一個 file provider `gh-self-runner`（沿用以前 values 裡的名稱，升級時 Grafana 認得同一個 provider，不會留下孤兒 dashboard），**不寫死資料夾**，`allowUiUpdates: false`（在 UI 或用 API 存檔會被拒，要改就改 repo 的 JSON），`disableDelete: false`（ConfigMap 刪掉、檔案消失時 Grafana 跟著刪 dashboard，移除共用池靠這個），`foldersFromFilesStructure: true`，約每 30 秒（`updateIntervalSeconds` 的預設）重掃。dashboard 放進哪個資料夾由 ConfigMap 的 annotation `gh-self-runner/grafana-folder`（`lgtm_grafana_folder_annotation`，chart 的 `sidecar.dashboards.folderAnnotation`）決定：sidecar 把檔案寫進同名子目錄，Grafana 把子目錄建成同名資料夾，沒有 annotation 的放 General。**provider 寫死資料夾的話，Grafana 每次重掃都會把它建回來**（v13.3.2 的 `storeDashboardsInFolder`），移除共用池後刪了又出現（2026-12-18 在 `local` 實測）；`foldersFromFilesStructure` 只替真的有 dashboard 檔案的目錄建資料夾。
- **資源**：兩個 sidecar 各一份 `lgtm_resources.grafana_sidecar`（預設與 `local` 都是 cpu 100m、memory 128Mi，requests 等於 limits，Grafana 的 Pod 才維持 Guaranteed）。沒有量測，是推測值。
- 映像 `quay.io/kiwigrid/k8s-sidecar:2.14.3` 在 `lgtm_images`，一樣是 tag 加 digest、`imagePullPolicy: Never`。

datasource 只有一個：Loki，uid `loki`。

dashboard JSON 的寫法：

| 規則 | 違反時 |
|---|---|
| JSON 裡的 `uid` 是 `ci-runner`（`github_runner_dashboard_uid` 從檔案讀，移除時依它查） | 單元測試擋下 |
| `id: null`、`editable: false` | 單元測試擋下 |
| 每個面板與每個查詢都明寫 `datasource: {"type": ..., "uid": ...}`，uid 只能是 `loki` | 單元測試擋下 |
| 整份沒有 `${DS_` 字串、沒有 `__inputs`（那是匯入用的變數，provisioning 不會代換） | 單元測試擋下 |
| 只用現有的 label：`namespace`、`pod`、`container`，與 JSON 事件的欄位 | 查不到資料，面板顯示 No data |

告警規則的寫法：

- 規則檔是 Grafana 的 file provisioning 格式（`apiVersion: 1`、`groups`），資料夾寫 `CI`（跟 provider 的資料夾同一個標題，Grafana 依標題找或建）。檔裡只有規則群組，沒有 contact point、notification policy。
- 檔案內容原樣放進 ConfigMap，不經過 Helm 的 `tpl`，所以可以寫 Grafana 的 Go 模板（兩個左大括號）。
- 每條規則的 `noDataState` 與 `execErrState` 都是 `Alerting`。正常狀態查詢本身要回 0（用 `or vector(0)` 補值），不然正常時反而是 No Data。
- 在 Grafana UI 改了存不回去。不開 Loki 的 ruler。

### CI 的告警與 dashboard

共用池的量測（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈量排隊時間與 runner 能不能接 job〉）由 Grafana 評估告警。規則在 `roles/github_runner/files/ci-runner-alerts.yaml`，由 `deploy_runner.yml` 放進 Grafana：

- 規則群組 `ci-runner` 放在 `CI` 資料夾，每 1 分鐘評估，`for: 0s`。
- 不設 contact point，不寄信、不送 Slack；狀態只在 Grafana 的告警頁與 API（`/api/prometheus/grafana/api/v1/alerts`）看得到。沒有人打開告警頁就等於沒有告警。
- 資料來源只有 Loki（`{namespace="ci-runners"}` 的 JSON 事件）。
- 查不到資料（No Data）與查詢失敗都進入 Firing。**No Data 設成 Normal 的話，探測停了、log 沒進 Loki，告警都會顯示正常。**
- 查詢用的事件名稱與欄位由 `tests/ci_events.py` 鎖住，見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈stdout 事件〉。
- 事件只從印它的 container 讀：探測的事件限定 `container="probe"`，listener 的事件限定 `container="listener"`。**runner Pod 的 stdout 是 job 的輸出，不限定 container 的話，job 印一行假的 JSON 就能觸發或壓掉告警。**

| uid | 標題 | 狀態 | 什麼時候 Firing |
|---|---|---|---|
| `ci-runner-probe-failing` | Runner cannot pick up jobs | 啟用 | 每個 repo 各自判斷：15 分鐘內（約 3 輪探測）沒有任何一筆 `probe_sample` 的 `result` 是 `success` 或 `covered`。這個 repo 完全沒有樣本也算，即使其他 repo 正常：規則替 `github_runner_repos` 的每個 repo 各補一條值為 0 的 series，不靠 No Data |
| `ci-runner-probe-cycle-missing` | Probe is not running | 啟用 | 20 分鐘內沒有任何 `probe_cycle`：CronJob 沒跑、映像沒匯入，或 log 沒進 Loki |
| `ci-runner-job-stuck` | Job may be stuck (not implemented) | 暫停 | 10 分鐘內出現 `job_stuck`。沒有程式印這個事件 |
| `ci-runner-pod-unschedulable` | Runner Pod cannot be scheduled | 啟用 | 15 分鐘內出現 `pod_unschedulable`：有 runner Pod 因為節點放不下停在 Pending 超過 30 分鐘。沒有事件時查詢回 0 |
| `ci-runner-queue-slo` | Queue time exceeds SLO | 暫停 | `job_queue_time` 的 1 小時 p95（依 repo、事件類型、優先級）超過門檻。門檻要等累積兩週的資料才訂，現在的 0 只是占位，取消暫停前一定要改 |

> **加減被服務的 repo 時，`ci-runner-probe-failing` 補 0 的 repo 清單要一起改：清單寫死在規則裡，少了某個 repo 的話，那個 repo 沒有樣本時 series 直接消失，告警不會響，而且不會有任何錯誤。** `tests/test_ci_runner_alerts.py` 比對規則與 `github_runner_repos`。

「Runner cannot pick up jobs」的 15 分鐘與「Probe is not running」的 20 分鐘是暫定值。

dashboard `ci-runner`（`roles/github_runner/files/ci-runner-dashboard.json`）只查 Loki：job 排隊時間的 p95 與 p50（依 repo、事件類型、優先級）、選定時間範圍內的 p95 與 job 數、探測成功率（`success` 加 `covered` 占全部樣本的比例；分子用同一個 repo 的全部樣本乘 0 補齊，全部失敗時顯示 0%，那段時間沒有任何探測樣本才是無資料）、探測的 `queue_seconds`（只算 `success`）、探測失敗數（依結果，不含 `success` 與 `covered`）、`job_cancelled_before_start` 數量、每個 repo 的名額（`repo_slots` 的佔用與上限）與因 repo 上限沒分到名額的次數（`slot_repo_capped`），加告警清單。

### CI 內容的部署與移除

dashboard 與告警規則的生命週期由 `roles/github_runner` 管，跟共用池一起部署與移除（`deploy_runner.yml`）。為什麼這樣分工見 [ADR-0005](../adr/0005-grafana-sidecars-owned-by-the-runner-role.zh-TW.md)。

**部署（`github_runner_state: present`）**

1. 在動任何東西之前，唯讀確認 `monitoring` 裡的 Grafana Deployment（`github_runner_grafana_deployment`）的 init container 同時有 `grafana-init-sc-dashboard` 與 `grafana-init-sc-alerts`。沒有就停下，訊息要求先跑 `make deploy-observability ENV=<環境>`：沒有 sidecar 的 Grafana 不會收 ConfigMap，放了也不會有 dashboard 與告警，而且沒有任何錯誤。`--check` 時只警告，不停。
2. 共用池都部署完之後，經 `kube` 的 `apply.yml` 套用兩份 ConfigMap（`ci-grafana.yaml.j2`）：`grafana-dashboard-ci-runner`（資料鍵 `ci-runner.json`，label `gh-self-runner/grafana-dashboard: "true"`，annotation `gh-self-runner/grafana-folder: CI`）與 `grafana-alert-ci-runner`（資料鍵 `ci-runner.yaml`，label `gh-self-runner/grafana-alert: "true"`），都帶 `gh-self-runner/managed-by`。內容沒變就不動。

**升級既有的安裝**：先跑 observability（`helm upgrade` 之後 values 不再帶 `dashboardsConfigMaps` 與 `alerting`），sidecar 認領同名、同 label 的 dashboard ConfigMap，不會多出第二份；舊 values 建的規則還在 Grafana 的資料庫裡，之後 `deploy_runner.yml` 套用的規則用相同的 uid，就地更新，不會重複。

**移除（`github_runner_state: absent`）**：共用池的物件都刪掉之後才做，所以 Grafana 有狀況時不會擋住共用池的移除。每一步都可以重跑。順序是「刪規則、確認、才刪 ConfigMap」：

1. 先進告警 sidecar 查 Grafana 還有沒有這五條規則（唯讀，`--check` 也查）。都沒了（例如重跑移除）就跳過第 2、3 步，不再建只有 `deleteRules` 的那一份再刪掉，所以第二次跑是 `changed=0`。
2. 告警 ConfigMap 換成只有 `deleteRules`（`apiVersion: 1`、五個 uid、`orgId: 1`）的那一份，名稱、label、資料鍵都不變，sidecar 把同一個檔案換掉並 reload，Grafana 刪掉規則。**Grafana 在檔案消失時不會刪 provisioning 建的規則，只有 `deleteRules` 會刪**；刪不存在的規則不會失敗。uid 從規則檔讀，不另外寫一份。
3. 進告警 sidecar 容器打 Grafana 的 API，確認每條規則 `GET /api/v1/provisioning/alert-rules/<uid>` 都是 404；還在就每 5 秒重試，最多 24 次（2 分鐘），之後失敗。
4. 確認之後才刪告警 ConfigMap，再刪 dashboard ConfigMap。東西不在時不算變更。
5. 等 provider 把 dashboard 刪掉（`GET /api/dashboards/uid/ci-runner` 是 404；每 5 秒、最多 12 次）。
6. 依標題 `CI`（`github_runner_grafana_folder`）找資料夾，**裡面什麼都沒有才刪**（dashboard、子資料夾、告警規則、library panel 都算），找不到就當作已完成。任何一個清單查詢失敗（404、格式不對）都當錯誤停下，不當成「這類東西沒有」。裡面還有別人放的東西時不刪，只印 `[WARNING]`，不算錯誤。

API 為什麼在 sidecar 容器裡呼叫：`monitoring` 的 NetworkPolicy 只收同 namespace 的連線，Grafana 的映像是 distroless（沒有 shell 與 curl），而 k8s-sidecar 的映像有 Python。`kubectl exec --stdin` 進告警 sidecar，把 `roles/github_runner/files/grafana_api.py` 從 stdin 送進 `python3 -`；帳密是容器自己的環境變數，不經過 Ansible，任何 task 的輸出都不會有密碼。

特殊情況：

- `monitoring` namespace 或 Grafana 的 Deployment 不存在：印 `[WARNING]`，沒有 Grafana 裡的東西可以清；還留著的兩份 ConfigMap 照樣刪（`--ignore-not-found`），不然之後再裝 observability 會把它們放回 Grafana。
- Deployment 在但沒有兩個 sidecar（舊版的 release，CI 的內容還在 Grafana 的資料庫裡）：停下，要求先跑 `make deploy-observability ENV=<環境>` 再重跑 `make remove-runner ENV=<環境>`。這時共用池已經刪掉了。
- 叢集讀不到的 `--check`：整段跳過並警告。叢集讀得到的 `--check`，`command` 不執行，不會刪也不會進容器。

### 誰連得到 monitoring

NetworkPolicy `same-namespace-only` 讓 `monitoring` 的每個 Pod 只收同一個 namespace 的連線。

共用池的 listener 與探測不連 `monitoring`：它們只把 JSON 事件印到 stdout，由 Alloy 收 Pod log 送 Loki，所以 `monitoring` 沒有 `ci-runners` 的放行規則。runner Pod 的 egress 規則也擋掉整個叢集網段，連不到 Loki（見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈runner Pod 的網路〉）。

`kubectl port-forward` 不經過 NetworkPolicy。Grafana 只有 admin 一個帳號，看得到所有 namespace 的 log；之後開更多帳號時，要先重新評估權限。

### dry-run 能驗到什麼

在叢集讀不到的 `--check`（見 [`k3s-host.zh-TW.md`](k3s-host.zh-TW.md)〈dry-run 能驗到什麼〉）裡，`observability_fs` 印 `[WARNING] --check: …` 並跳過：

| 沒驗到的事 |
|---|
| 三個 release 的現況，當成還沒安裝，降版檢查沒有實際驗證 |
| Grafana 的 admin Secret 在不在 |
| sidecar 的 Role 與 NetworkPolicy 跟叢集的差異 |

磁碟檢查在 `--check` 時照跑，它什麼都不寫。

**叢集讀得到時，dry-run 也看不出哪個 helm release 要升級：`helm upgrade --install` 是 command task，`--check` 一律 skipping，不算 changed。** 改了 Alloy 或 Grafana 的 values（例如改 sidecar 的設定），dry-run 的 `changed` 只反映 manifest 與映像，正式跑才會升級 release。

## 3. 相依與資料合約

### 版本與雜湊從哪來

| 值 | 檔案 |
|---|---|
| 三個 chart 的 repo、名稱、版本、sha256 | `group_vars/all/versions.yml` 的 `lgtm_charts` |
| 映像的 tag 與 digest | `group_vars/all/images.yml` 的 `lgtm_images` |
| 保留、大小、資源、寫入上限、磁碟門檻、positions 目錄 | `group_vars/all/lgtm.yml` |
| sidecar 的映像 | `group_vars/all/images.yml` 的 `lgtm_images`（`k8s-sidecar`） |
| sidecar 的 label、資料夾、Role 名稱、資源 | `group_vars/all/lgtm.yml`（`lgtm_grafana_*`、`lgtm_resources.grafana_sidecar`） |
| dashboard 的 JSON | `roles/github_runner/files/ci-runner-dashboard.json` |
| 告警規則 | `roles/github_runner/files/ci-runner-alerts.yaml` |
| ConfigMap 與 Grafana 容器的名稱、移除時的等待次數 | `group_vars/all/github_runner.yml`（`github_runner_grafana_*`） |

> **改了 chart 版本或 values，`lgtm_images` 要跟著重查：映像清單是 chart 在這組 values 下 render 出來的 image，chart 換了映像而清單沒換，打包不會報錯，Pod 會停在 `ErrImageNeverPull`。** `tests/test_lgtm_charts.py` 會 render 並比對（需要 helm 與外網；本機沒有 helm 時跳過，CI 一定要有）。

### 寫死的名稱

下表的值由好幾個地方各自寫死，彼此不互相讀。改其中一個時要同時改其他用到它的地方，不然掛載或查詢會靜靜地失效：

| 用途 | 值 | 誰寫、誰讀 |
|---|---|---|
| Loki 的位址 | `http://loki.monitoring.svc.cluster.local:3100` | `alloy.yaml.j2` 送；`grafana.yaml.j2` 的 datasource 讀 |
| 資料來源的 uid | `loki` | `grafana.yaml.j2`；dashboard 的每個查詢；告警規則 |
| dashboard 的 ConfigMap | `grafana-dashboard-ci-runner`，在 `monitoring`，資料鍵 `ci-runner.json`，label `gh-self-runner/grafana-dashboard: "true"` 與 `gh-self-runner/managed-by: gh-self-runner` | `github_runner` 建與刪；Grafana 的 dashboard sidecar（`grafana.yaml.j2` 的 `sidecar.dashboards.label`）讀 |
| 告警的 ConfigMap | `grafana-alert-ci-runner`，在 `monitoring`，資料鍵 `ci-runner.yaml`，label `gh-self-runner/grafana-alert: "true"` 與 `gh-self-runner/managed-by: gh-self-runner`。移除時換成只有 `deleteRules` 的內容，名稱、label、資料鍵要一樣 | `github_runner` 建、換、刪；Grafana 的告警 sidecar 讀 |
| Grafana 的 provider | 一個 file provider `gh-self-runner`，不寫死資料夾，`foldersFromFilesStructure: true`，`allowUiUpdates: false`，`disableDelete: false`；資料夾由 ConfigMap 的 annotation `gh-self-runner/grafana-folder` 決定 | `grafana.yaml.j2` |
| CI 資料夾的標題 | `CI` | `github_runner_grafana_folder`：dashboard ConfigMap 的 annotation；告警規則檔的 `folder`；`github_runner` 移除時依標題刪 |
| Grafana 的 Deployment 與 sidecar 的名稱 | `grafana`、`grafana-init-sc-dashboard`、`grafana-init-sc-alerts` | chart 14.7.1 取的名字；`github_runner` 套用前確認、移除時 `kubectl exec` 進去；`tests/test_lgtm_charts.py` 對照 render 的結果 |
| sidecar 的 Role | `grafana-sidecar`（`lgtm_grafana_sidecar_role`），只有 `configmaps` 的 `get`、`list`、`watch` | `observability_fs` 建；chart 的 RoleBinding 讀（`rbac.useExistingRole`） |
| log 的 label | `namespace`、`pod`、`container` | `alloy.yaml.j2` 加；告警規則與 dashboard 查 |
| 事件的名稱與欄位 | 見 [`ci-runner.zh-TW.md`](ci-runner.zh-TW.md)〈stdout 事件〉 | listener 與探測印；告警規則與 dashboard 查；`tests/ci_events.py` 鎖住 |

### 驗證到哪裡

- 單元測試鎖住：dashboard JSON 的格式、uid 與資料來源，與 Grafana 的 provider 設定（`tests/test_grafana_dashboards.py`）；Grafana、Loki、Alloy 的 values 在三個 chart 下 render 出來的物件，含兩個原生 sidecar 沒有重複的 container、startupProbe 的埠、只收帶 label 的 ConfigMap、告警 sidecar 有 reload 的帳密、values 裡沒有 CI 內容、**Grafana 的 ServiceAccount 在整份 render 裡沒有任何 `secrets` 權限**、Alloy 的 ClusterRole 與唯讀掛載、`alloy validate` 驗設定檔語法（`tests/test_lgtm_charts.py`，需要 helm、docker 與外網）；告警規則的查詢、container 限定與 repo 清單（`tests/test_ci_runner_alerts.py`）；ConfigMap 的模板、移除的順序與條件、`grafana_api.py` 對本機假 Grafana 的行為（`tests/test_ci_grafana.py`）；觀測元件是 Guaranteed（`tests/test_guaranteed_qos.py`）；磁碟檢查的判斷（`tests/test_observability_fs.py`）；叢集讀不到時 dry-run 跑得完（`tests/test_check_mode.py`）。
- **在 `local` 實際看到的（2026-12-18）**：三個 release 部署成功；兩個原生 sidecar 先同步完 Grafana 才啟動（冷啟動時告警 sidecar 要 1 到 2 分多鐘，整個 Pod 約 5 分鐘到 Ready，startupProbe 因此給 5 分鐘）；`rbac.useExistingRole` 的 Role 夠 sidecar 讀 ConfigMap，Grafana 的 ServiceAccount 在 `ci-runners`、`monitoring`、`kube-system`、`default` 都讀不到 Secret，chart 舊的 ClusterRole 已經不在；從舊版升級時 sidecar 認領既有的 dashboard ConfigMap，dashboard 只有一份；五條告警規則載入、health 是 `ok`，探測恢復後原本 firing 的兩條自己解除；Alloy 收到 `ci-runners` 的事件，dashboard 有資料；`make remove-runner` 進原生 sidecar 跑 `grafana_api.py`，`deleteRules` 刪掉五條規則（每條都是 404），dashboard 在 ConfigMap 刪除後消失，資料夾用 API 刪得掉——但當時 provider 寫死資料夾，30 秒內又被建回來，所以改成由 annotation 決定資料夾。改成 annotation 之後重新部署：dashboard 只有一份、在 `CI` 資料夾，跟五條告警規則在同一個資料夾；移除後資料夾、dashboard、規則都是 0，隔 40 秒（超過 provider 的重掃週期）仍然沒有被建回來；第二次 `make remove-runner` 是 `changed=0`。
- 還沒驗：重跑部署 `changed=0`；Grafana 不存在、或還是舊版（沒有 sidecar）時的移除；Pod 重建後 positions 從上次的位置接著讀；`lgtm_resources` 是 Alloy 還收 metric 與 trace 時量的，只收 log 之後的用量要重量（`local` 已先把 Loki 與 Alloy 縮到 512Mi）；sidecar 的 100m、128Mi 與等待的次數是推測值；`lgtm_limits` 與 `lgtm_min_free_gb` 沒有量測依據。
