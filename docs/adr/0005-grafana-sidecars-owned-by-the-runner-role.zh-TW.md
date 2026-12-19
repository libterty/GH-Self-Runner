---
status: "accepted"
date: 2026-12-18
outcome: "CI 的 Grafana dashboard 與五條告警規則改成 github_runner role 擁有的帶 label ConfigMap（monitoring namespace），由 Grafana chart 的 dashboard 與告警 sidecar 收進去，observability 不再帶任何 CI 內容；sidecar 是原生 sidecar，RBAC 用自己建的只讀 configmaps 的 Role（rbac.useExistingRole），不用 chart 帶 secrets 的 ClusterRole；移除時先換成只有 deleteRules 的 ConfigMap、確認 Grafana 已經沒有規則才刪 ConfigMap，再刪 dashboard 與空的 CI 資料夾；CI 資料夾由 dashboard ConfigMap 的 annotation 決定，provider 不寫死資料夾。"
notes: "Grafana 的 Pod 多兩個 container（各 128Mi），本機要多約 256Mi；chart 14.7.1 的 init 版告警 sidecar 沒有 reload 的 URL 與帳密，要用 env 與 envValueFrom 補，之後換 chart 版本要重新對照；移除時要 kubectl exec 進 sidecar 呼叫 Grafana 的 API，Grafana 還是沒有 sidecar 的舊版時移除會停在最後一步；deleteRules、原生 sidecar 的啟動順序已在 local 驗過，資料夾改由 annotation 決定之後還沒驗。"
---
[English](./0005-grafana-sidecars-owned-by-the-runner-role.md) | **繁體中文**

# CI 的 dashboard 與告警規則由 github_runner role 放成 ConfigMap，Grafana 的 sidecar 收進去，移除時先刪規則、確認、才刪 ConfigMap

## Context and Problem Statement

`make remove-runner ENV=local` 之後，Grafana 裡 CI 的 dashboard 與五條告警規則還在：它們是 observability role 放進 Grafana 的 helm values（`dashboardsConfigMaps`、`dashboardProviders`、`alerting`）的，`github_runner` 的 `absent` 碰不到。沒有共用池的時候，「Probe is not running」這類告警還在評估，而且會一直 Firing（[issue #14](https://github.com/libterty/GH-Self-Runner/issues/14)）。

要決定的是：CI 的 Grafana 內容由誰擁有、怎麼進 Grafana，才能在移除共用池時乾淨地拿掉。

## Decision Drivers

* 內容的擁有者要跟生命週期一致：跟共用池一起部署、一起移除。
* 不為了這件事讓 Grafana 拿到讀 Secret 的權限：chart 預設建的 ClusterRole 與 Role 都帶 `configmaps` 加 `secrets` 的 `get`、`list`、`watch`。
* Grafana 不會因為 provisioning 檔案消失就刪掉它建的告警規則，只有 `deleteRules` 會刪；移除不能只刪檔案。
* 移除要能重跑，Grafana 有狀況時不能擋住共用池本身的移除。
* Grafana 保持 Guaranteed 的 QoS；映像一律 airgap、tag 加 digest。

## Considered Options

* 移除時用「不含 CI 內容」的 values 重新 render 並升級 Grafana 的 release
* 讓 `github_runner` 擁有 dashboard 與告警規則，放成帶 label 的 ConfigMap，用 Grafana chart 的 sidecar 收進去
* 只寫在 runbook，移除時請人在 Grafana 上手動刪

## Decision Outcome

選擇「`github_runner` 擁有 ConfigMap，Grafana 的 sidecar 收進去」，因為只有它讓內容的部署與移除都在 `deploy_runner.yml` 一個地方，而且不需要 `github_runner` 去改 observability 的 release。

* **Grafana 的 sidecar 取代 values 裡的內容**：dashboard 與告警規則各一份 ConfigMap（`grafana-dashboard-ci-runner`、`grafana-alert-ci-runner`，`monitoring` namespace，label `gh-self-runner/grafana-dashboard`、`gh-self-runner/grafana-alert`，值都是 `true`）。dashboard 的名稱與 label 沿用以前的，既有的安裝升級時 sidecar 直接認領。observability 的 Grafana values 不再有 CI 的內容，改規則也不會升級 Grafana 的 release。舊 values 建的規則還在 Grafana 的資料庫裡，`github_runner` 套用的規則用相同的 uid，就地更新，不會重複。
* **RBAC 用自己建的 Role，不用 chart 的**（`rbac.namespaced: true`、`rbac.useExistingRole`）：observability 建只有 `monitoring` 裡 `configmaps` 的 `get`、`list`、`watch` 的 Role，chart 只建指到它的 RoleBinding，不建 ClusterRole 與 ClusterRoleBinding；兩個 sidecar 都用 `resource: configmap`。單元測試檢查整份 render 出來的 RBAC：沒有 ClusterRole、唯一的綁定指到那個 Role、沒有任何 `secrets` 或萬用字元。
* **兩個都是原生 sidecar**（`initDashboards`、`initAlerts`、`restartPolicy: Always`、`startupProbe` 打 `/healthz`）：Grafana 在兩個 sidecar 同步完才啟動，一起來就帶著 dashboard 與規則。chart 在 init 模式下不 render 一般的 sidecar container，沒有重複。兩個 sidecar 依序啟動，startupProbe 各給 5 分鐘：`local` 的 sidecar 映像靠 Rosetta 跑，冷啟動實測超過 2 分鐘，120 秒時 kubelet 在同步完之前就砍掉它。
* **補上 chart 沒給 init 版告警 sidecar 的 reload 設定**：chart 14.7.1 的 init 版告警 sidecar 沒有 `REQ_URL`、帳密（一般版才有），不補的話規則改了與 `deleteRules` 都要等 Grafana 重啟才生效。用 `sidecar.alerts.env` 與 `envValueFrom` 補，帳密從 admin 的 Secret 讀，不寫進 values。
* **移除是「刪規則、確認、才刪 ConfigMap」**：先唯讀查 Grafana 還有沒有這五條規則，都沒了（重跑移除）就跳過下面兩步，重跑是 `changed=0`；還有的話，把告警 ConfigMap 換成只有 `deleteRules`（五個 uid、`orgId: 1`）的那一份，名稱、label、資料鍵不變，sidecar 寫檔並 reload；接著確認 `GET /api/v1/provisioning/alert-rules/<uid>` 每條都是 404（有逾時，不是無限等）；之後才刪告警 ConfigMap。刪不存在的規則不會失敗，所以重跑安全。**只刪 ConfigMap 不夠：Grafana v13.3.2 在檔案消失時不會刪 provisioning 建的規則。**
* **dashboard 與資料夾**：刪 dashboard ConfigMap，等 provider（`disableDelete: false`）把 dashboard 刪掉，再依標題 `CI` 找資料夾，裡面什麼都沒有才刪，找不到就當作完成；裡面還有東西時只警告，不刪也不算錯誤；任何清單查詢失敗都停下，不當成空的。
* **資料夾由 ConfigMap 決定，provider 不寫死**：dashboard 的 ConfigMap 帶 annotation `gh-self-runner/grafana-folder: CI`，sidecar 把檔案寫進同名子目錄，provider 用 `foldersFromFilesStructure: true` 把子目錄當資料夾。provider 寫死 `folder: CI` 的話，Grafana 每次重掃都會建這個資料夾（v13.3.2 的 `storeDashboardsInFolder`），2026-12-18 在 `local` 刪掉後 30 秒內就被建回來；`foldersFromFilesStructure` 只替有 dashboard 檔案的目錄建資料夾。observability 的 values 因此也沒有 CI 的名稱。
* **API 在告警 sidecar 容器裡呼叫**：`monitoring` 的 NetworkPolicy 只收同 namespace 的連線，Grafana 的映像是 distroless，所以 `kubectl exec` 進 k8s-sidecar（有 Python）跑 `grafana_api.py`，帳密是容器自己的環境變數，不經過 Ansible。
* **Grafana 的清理放在移除的最後**：共用池已經刪乾淨之後才做，Grafana 有狀況不會擋住共用池的移除；Grafana 或 namespace 不存在時警告並只刪還留著的 ConfigMap；Grafana 還是沒有 sidecar 的舊版時停下，要求先升級 observability。部署時相反：在改任何東西之前先唯讀確認 Grafana 有兩個 sidecar，沒有就停下。

### Consequences

* 好處：dashboard 與告警規則的部署、升級、移除都在 `deploy_runner.yml`；`make remove-runner` 之後 Grafana 裡不再留下 CI 的東西；改規則不再升級 Grafana 的 release；Grafana 的 ServiceAccount 沒有讀 Secret 的權限。
* 好處：告警規則檔不再經過 Helm 的 `tpl`，可以寫 Grafana 的 Go 模板（兩個左大括號）。
* 代價：Grafana 的 Pod 多兩個 container（`lgtm_resources.grafana_sidecar`，各 cpu 100m、memory 128Mi，推測值），要多一個映像進 bundle；`local` 的記憶體預算多約 256Mi。
* 代價：init 版告警 sidecar 的 reload 設定是我們補的，換 chart 版本時要重新對照 `_pod.tpl`。
* 代價：`github_runner` 的部署依賴 observability 已經升級：Grafana 沒有 sidecar 時部署停在最前面。既有的安裝要先跑 `make deploy-observability`，再跑 `make deploy-runner`。
* 代價：移除多了一段要進容器打 API 的步驟。原生 sidecar 先同步再啟動、`kubectl exec` 進原生 sidecar、`deleteRules` 刪掉規則、dashboard 跟著 ConfigMap 消失都在 `local` 驗過；資料夾改由 annotation 決定之後的行為還沒驗（見 spec 的[驗證到哪裡](../spec/observability.zh-TW.md#驗證到哪裡)）。

### Confirmation

`tests/test_lgtm_charts.py` render 真的 chart：兩個原生 sidecar、沒有重複的 container、startupProbe 的埠、只收帶 label 的 ConfigMap、startupProbe 至少 5 分鐘、整份 RBAC 沒有 `secrets`。`tests/test_ci_grafana.py` 驗 ConfigMap 的模板與資料夾 annotation、present 的前置檢查、absent 的順序與條件（含規則已經沒了時跳過 `deleteRules`），並把 `grafana_api.py` 對本機的假 Grafana 實際跑一遍（含清單查詢失敗時不刪資料夾）。2026-12-18 在 `local` 部署與移除過一次，結果見[驗證到哪裡](../spec/observability.zh-TW.md#驗證到哪裡)。

## Pros and Cons of the Options

### 移除時重新 render Grafana 的 values

* 好處：不需要 sidecar，也不需要多一個映像。
* 壞處：CI 的內容還是 observability 的，`remove-runner` 得去升級 observability 的 release，兩個 role 的生命週期糾在一起。
* 壞處：values 裡的告警規則被拿掉，Grafana 也不會刪掉資料庫裡已經建好的規則，問題沒解決。

### `github_runner` 擁有 ConfigMap，sidecar 收進去（選這個）

* 好處：見上面的 Consequences。
* 壞處：多一個映像、多兩個 container；要補 chart 缺的設定；移除要進容器打 API。

### 只寫在 runbook，手動刪

* 好處：不用改程式。
* 壞處：`make remove-runner` 的結果還是不乾淨，要靠人記得做；Grafana 裡殘留的告警會在共用池不存在時一直 Firing。
