[English](./observability.md) | **繁體中文**

# 觀測元件的設定

觀測元件（Loki、Grafana 與 Alloy，由 `deploy_observability.yml` 透過 `roles/observability_fs` 安裝）的每個變數與預設值。預設值在 `group_vars/all/lgtm.yml`，chart 版本在 `versions.yml`，映像在 `images.yml`。不裝 Mimir 與 Tempo：共用池的告警與 dashboard 只查 Loki。要改某個環境的值，照 [`inventory.zh-TW.md`](inventory.zh-TW.md#覆寫值放哪裡) 的說明覆寫。觀測元件怎麼用這些值，見 [`../spec/observability.zh-TW.md`](../spec/observability.zh-TW.md)。

`tests/test_doc_config.py` 會拿這頁的每個變數與預設值跟 `group_vars` 比對。

## namespace 與 release

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_namespace` | `monitoring` | 觀測元件的 namespace，由 `observability_fs` 建立 |
| `lgtm_releases` | `[loki, grafana, alloy]` | 安裝順序：Loki 先起來，Grafana 的 datasource 與 Alloy 的 sink 才有目標 |

## chart 與映像

只能升版，不能降版。`bundle.yml` 在 `helm pull` 後檢查每個 chart 的 sha256，部署時匯入前再檢查一次。升 chart 時改版本、重算 sha256（`shasum -a 256 <tgz>`），再重新產生 `lgtm_images`。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_charts.loki.version` | `7.7.0` | Loki 的 chart，來源 `https://grafana.github.io/helm-charts` |
| `lgtm_charts.grafana.version` | `14.7.1` | Grafana 的 chart，來源 `https://grafana-community.github.io/helm-charts` |
| `lgtm_charts.alloy.version` | `1.16.0` | Alloy 的 chart，來源 `https://grafana.github.io/helm-charts` |
| `lgtm_images` | Loki、Grafana、Alloy、config reloader 與 k8s-sidecar，各帶 tag 與 digest | airgap 匯入 k3s 的第三方映像（`images.yml`）。digest 一律是 linux/amd64 的單一平台 manifest，不是多平台 index：skopeo 不帶 `--all` 時只存一個平台，匯入後的檢查會把映像刪掉並停下。清單跟著 chart 在這些 values 下 render 出來的映像走（`tests/test_lgtm_charts.py`），改了 chart 或 values 就要重新 render、重新釘 |

## 儲存與保留期限

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_retention.loki` | `720h` | Loki 的 log 留多久 |
| `lgtm_disk.loki` | `10Gi` | Loki 的 PVC 大小。local-path 的 PVC 不會真的限制用量，這個大小是分配與磁碟檢查的依據 |
| `lgtm_disk.grafana` | `2Gi` | Grafana 的 PVC 大小，同上 |
| `lgtm_min_free_gb` | `25` | 安裝前，local-path 目錄所在的檔案系統至少要有幾 GB 可用，不夠就停：PVC 合計 12Gi，乘 1.75 留給 containerd 的映像與 kubelet 的驅逐門檻，再無條件進位。這是猜的 |
| `lgtm_local_path_dir` | `/var/lib/rancher/k3s/storage` | k3s 的 local-path-provisioner 放 PVC 的目錄（它的預設值） |
| `lgtm_alloy_storage_dir` | `/var/lib/gh-self-runner-lgtm/alloy` | Alloy 在主機上的 `--storage.path`，擁有者是 root。Pod 重建後從上次讀到的地方接著讀，不會重送舊的 log |

## 資源

每個元件都是 Guaranteed：CPU 與記憶體的 requests 都等於 limits。規則來自 2026-12-14 的一次量測（當時 Alloy 還在收 metrics 與 traces）：記憶體 = max(峰值 × 3, 128Mi)，進位到 64Mi 的倍數；CPU = max(峰值 × 4, 100m)，取到 50m 的倍數。例外：Go 的 GC 與 Loki 重啟時重播 WAL 都會瞬間吃 CPU，100m 會被 CFS 限流到 probe 失敗，所以 CPU 給 300m 到 500m；Grafana 本來就接近 512Mi，所以給 768Mi。這套規則是暫定的，Alloy 改成只收 log 之後要重新量。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_resources.loki` | `{requests: {cpu: 500m, memory: 640Mi}, limits: {cpu: 500m, memory: 640Mi}}` | Loki |
| `lgtm_resources.grafana` | `{requests: {cpu: 500m, memory: 768Mi}, limits: {cpu: 500m, memory: 768Mi}}` | Grafana |
| `lgtm_resources.alloy` | `{requests: {cpu: 300m, memory: 640Mi}, limits: {cpu: 300m, memory: 640Mi}}` | Alloy |
| `lgtm_resources.alloy_config_reloader` | `{requests: {cpu: 100m, memory: 128Mi}, limits: {cpu: 100m, memory: 128Mi}}` | Alloy chart 注入的 config reloader sidecar；峰值 12Mi，所以給下限 |
| `lgtm_resources.grafana_sidecar` | `{requests: {cpu: 100m, memory: 128Mi}, limits: {cpu: 100m, memory: 128Mi}}` | Grafana 的兩個 sidecar（dashboard 與告警）各套一份。沒量過，部署後再調 |

## 收資料的上限

Loki 只限制資料留多久，不限制留多少。資料跟 containerd 的映像共用一顆磁碟，磁碟滿了會觸發 DiskPressure 並驅逐 Pod，所以另外限制收資料的速率，擋住失控的來源。每個數字都是猜的，比 Loki 的預設值保守；部署後量實際的量再調。

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_limits.loki.ingestion_rate_mb` | `4` | 每秒收多少，單位 MB |
| `lgtm_limits.loki.ingestion_burst_size_mb` | `6` | 瞬間最多收多少，單位 MB |
| `lgtm_limits.loki.per_stream_rate_limit` | `3MB` | 每個 stream 每秒的速率 |
| `lgtm_limits.loki.per_stream_rate_limit_burst` | `15MB` | 每個 stream 的瞬間上限 |

## Grafana

| 變數 | 預設值 | 說明 |
|---|---|---|
| `lgtm_grafana_secret` | `grafana-admin` | 存 Grafana 管理者帳號與密碼的 Secret。只在它不存在時用隨機密碼建立，見 [`secrets.zh-TW.md`](secrets.zh-TW.md#grafana-的管理者密碼) |
| `lgtm_grafana_dashboard_label` | `gh-self-runner/grafana-dashboard` | dashboard sidecar 依這個 label（值 `"true"`）收 ConfigMap |
| `lgtm_grafana_alert_label` | `gh-self-runner/grafana-alert` | 告警 sidecar 依這個 label（值 `"true"`）收 ConfigMap |
| `lgtm_grafana_folder_annotation` | `gh-self-runner/grafana-folder` | dashboard ConfigMap 上的 annotation，值是 Grafana 資料夾的標題。provider 不寫死資料夾；寫死的話 Grafana 每次重掃都會重建它，永遠刪不掉 |
| `lgtm_grafana_sidecar_role` | `grafana-sidecar` | sidecar 讀 ConfigMap 用的 Role（只能對 configmaps 做 get、list、watch，不碰 secrets）。由 `observability_fs` 建立，chart 只建 RoleBinding |

CI 內容自己的 ConfigMap 與資料夾設在 [`runner-pool.zh-TW.md`](runner-pool.zh-TW.md#grafana-的內容)。
