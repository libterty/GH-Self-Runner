[English](./README.md) | **繁體中文**

# 架構決策記錄（ADR）

這裡記錄難以反悔、而且當時有真實取捨的技術決策，格式採 [MADR](https://adr.github.io/madr/)。寫法見 `adr-madr` skill。

ADR 記的是**當時為什麼這樣選**。系統現在怎麼運作寫在 [`../spec/`](../spec/README.zh-TW.md)，兩者不互相取代。

## 新增一份 ADR

1. 複製 [`_template.md`](./_template.md)（只有英文），檔名 `NNNN-<kebab-case>.md`，`NNNN` 是目前最大編號加 1，從 `0001` 開始。
2. 填 frontmatter：`status`、`date`、`outcome`（結論一句話）、`notes`（代價與影響）。`outcome` 與 `notes` 會被抽進下面的索引。
3. 翻譯寫成 `NNNN-<kebab-case>.zh-TW.md`：`status` 與 `date` 要跟英文檔一樣，`outcome` 與 `notes` 翻成中文。翻譯不佔另一個編號。
4. commit 時 `.githooks/pre-commit` 會檢查並重產索引；CI 的 `make docs-check` 會再檢查一次。不要手改索引。

## 狀態

| status | 意思 |
|---|---|
| `proposed` | 草擬中，還沒定案 |
| `accepted` | 已定案，目前有效 |
| `rejected` | 評估過、決定不採用。留著是讓之後的人知道這個方向已經評估過 |
| `deprecated` | 曾經有效、現在不再是期望的方向，而且沒有單一的後繼 ADR |
| `superseded by ADR-NNNN` | 被另一份特定的 ADR 取代 |

決策改了就寫一份新的 ADR，把舊的 status 改成 `superseded by ADR-NNNN`。既有的 ADR 不能刪除或改名，CI 會擋；內文也不改寫（兩種語言都一樣），這一條靠 review 守。

## 一次性的英文化（2026-12）

ADR-0001 到 ADR-0005 原本用中文寫。2026-12 一次改寫成英文，之後以英文檔為準；`.zh-TW.md` 是它的繁體中文翻譯，逐節對齊。這是「ADR 內文不改寫」唯一的例外，沒有改動任何決策、日期或狀態。

中文原文保留在 `.zh-TW.md`。對它的改動只有公開 repo 前的去識別化（拿掉內部 repo 名稱、commit 與產品名稱，公司的密碼管理工具改成一般的密碼管理工具，人數與數量改成不帶數字的說法），以及修正空白、把章節引用改成連結。

加密檔的事沒有另寫新的 ADR。ADR-0004 維持 `accepted`，開頭加了一句說明這個 repo 的現況跟那份決策不同，並連到 spec。

## 索引（新到舊）

<!-- BEGIN_ADR_DASHBOARD -->
| ADR | 標題 | 狀態 | 結論 | 影響與備註 |
|---|---|---|---|---|
| [0007](./0007-shipped-apparmor-profile-for-runner-pods.zh-TW.md) | 有 AppArmor 的主機上，runner Pod 改用 repo 提供、部署時偵測的 Localhost 設定檔，不用 containerd 的預設設定檔 | `accepted` | 有 AppArmor 的主機上，runner Pod 用本 repo 提供、部署時載入的 Localhost AppArmor 設定檔 gh-self-runner-runner；部署依主機自動偵測 AppArmor，不設 inventory 開關，其他工作負載的 Pod 都不受影響。 | 這個設定檔是 containerd 預設設定檔的複本，只改了 signal 規則一處，所以有 AppArmor 的主機每次 k3s 換版本都要跟 containerd 的規則比對，共用叢集由別人升級也一樣；這類主機第一次部署時會先套用 admission，再重建 listener，舊 listener 建的 Pod 會被擋下，直到它被換掉；主機上多一個 /etc/apparmor.d/ 底下的檔案與一份載入核心的設定檔。 |
| [0006](./0006-pool-health-without-synthetic-jobs.zh-TW.md) | 共用池的健康只從共用池這一側取得，不在被服務的 repo 跑合成 job | `accepted` | 拿掉探測的 workflow dispatch：共用池的任何元件都不在被服務的 repo 建立、取消、重跑或刪除 workflow run；共用池的健康只看 listener 的事件（poll_ok、job_start_overdue、pod_retries_exhausted、demand_read_failed）與對帳的 reconcile_cycle；排隊時間的對帳維持獨立、唯讀的 CronJob ci-reconcile，它的 PAT 只有 Actions 讀取與 Metadata 讀取。 | 沒有真實 job 的被服務 repo 沒有端到端的訊號：共用池還能 poll GitHub、卻跑不了 job 時，要到下一個真實 job 被指派後 10 到 25 分鐘才會發現；「沒有任何 PAT 有 Actions 寫入」要靠管理者自己縮減原本探測的 PAT，沒有東西檢查；門檻都是暫定，對帳 240 秒的期限也還沒量過。 |
| [0005](./0005-grafana-sidecars-owned-by-the-runner-role.zh-TW.md) | CI 的 dashboard 與告警規則由 github_runner role 放成 ConfigMap，Grafana 的 sidecar 收進去，移除時先刪規則、確認、才刪 ConfigMap | `accepted` | CI 的 Grafana dashboard 與五條告警規則改成 github_runner role 擁有的帶 label ConfigMap（monitoring namespace），由 Grafana chart 的 dashboard 與告警 sidecar 收進去，observability 不再帶任何 CI 內容；sidecar 是原生 sidecar，RBAC 用自己建的只讀 configmaps 的 Role（rbac.useExistingRole），不用 chart 帶 secrets 的 ClusterRole；移除時先換成只有 deleteRules 的 ConfigMap、確認 Grafana 已經沒有規則才刪 ConfigMap，再刪 dashboard 與空的 CI 資料夾；CI 資料夾由 dashboard ConfigMap 的 annotation 決定，provider 不寫死資料夾。 | Grafana 的 Pod 多兩個 container（各 128Mi），本機要多約 256Mi；chart 14.7.1 的 init 版告警 sidecar 沒有 reload 的 URL 與帳密，要用 env 與 envValueFrom 補，之後換 chart 版本要重新對照；移除時要 kubectl exec 進 sidecar 呼叫 Grafana 的 API，Grafana 還是沒有 sidecar 的舊版時移除會停在最後一步；deleteRules、原生 sidecar 的啟動順序已在 local 驗過，資料夾改由 annotation 決定之後還沒驗。 |
| [0004](./0004-encrypted-secrets-in-repo-with-ansible-vault.zh-TW.md) | 機密目錄的值與 CI runner 的 PAT 用 ansible-vault 格式加密放進 repo，只在 Mac 上用 VaultLib 加解密 | `accepted` | 機密目錄的值與 CI runner 的 GitHub PAT 用 ansible-vault 格式整檔加密後放進 repo（每個環境一份 secrets.vault，PAT 另存 inventories/<正式環境>/ci-runner.vault），推翻「機密不進版控」；加解密只在管理者的 Mac 上用 Python 在行程內呼叫 ansible 的 VaultLib，不用 ansible-vault CLI、不用 sops＋age；vault 密碼一組共用、放密碼管理工具、至少 20 字元，主機、CI、make check 都沒有它。 | git 歷史裡的舊密文用舊密碼永遠解得開，vault 密碼外洩時這些值要當成已外洩，但換值的流程還沒有；ENV 給錯且機密目錄與 Secret 都不見時會用別的環境的值建 Secret；PAT 在主機上仍以環境變數存在於那次部署的行程；整檔加密，diff 看不出改了哪個值。 |
| [0003](./0003-own-listener-with-two-repo-level-scale-sets.zh-TW.md) | CI runner 改由自己寫的 listener 管理每個 repo 兩個 repo 層級的 scale set，靠 capacity 決定先後，PAT 放進叢集 | `accepted` | CI runner 改成自己寫的 listener（用 actions/scaleset，不裝 ARC）管理每個 repo 兩個 repo 層級的 scale set（<repo>-push、<repo>-pr），以每個 scale set 的 capacity 控制先後（push 優先於 PR），排隊需求用 REST 查，runner 是一個 job 一個 Pod 的 ephemeral JIT runner；listener 用 repo admin 建的 fine-grained PAT，放在叢集裡，推翻 ADR-0002 的「叢集不放 PAT」。 | PAT 要 Administration 寫入與 Actions 讀取，綁在建立者的個人帳號上，人離開或 PAT 到期 CI 就停；listener 沒關 session 就重啟時約 75 秒開不了 session；REST 查排隊會吃 PAT 的 rate limit；同一個 scale set 裡哪個 job 先跑由 GitHub 決定，listener 管不到。 |
| [0002](./0002-ci-runner-as-resident-pods-in-k3s.zh-TW.md) | self-hosted runner 改成 k3s 裡的常駐 Pod，不用 ARC，映像自己建進 bundle | superseded by ADR-0003 | self-hosted runner 改成 k3s 裡 ci-runners namespace 的常駐 Pod，每個 repo 一組 StatefulSet，以一次性的註冊 token 註冊、註冊資訊存在各自的 PVC；不裝 ARC，叢集裡不放 PAT 或 GitHub App 私鑰；runner 映像以官方 actions-runner 映像（依 digest）為底自己建、進 bundle；每天重啟的 CronJob 用獨立、依 digest 釘住的 kubectl 映像；只跑 CI、不放 secret、repo 層級、repo 改成 public 前先移除、公網 DNS、關掉自動更新由版本升級，沿用 ADR-0001。 | repo admin 仍能讓自己改過的 workflow 在 runner Pod 裡執行，同一個 Pod 的 job 共用快取到每天重啟為止；並行數與資源上限是設定值，要手動調；NetworkPolicy 由 k3s 內建的 kube-router 執行，擋不擋得住私有網段與主機 IP 要在主機上用自我檢查實測。 |
| [0001](./0001-self-hosted-ci-runner-on-a-shared-host.zh-TW.md) | self-hosted runner 放在正式主機，只跑 CI、不放 secret、由 Ansible 升版 | superseded by ADR-0002 | 在正式主機上裝一個 repo 層級的 self-hosted runner，只跑 ci.yml 的七個靜態檢查 job，不跑任何部署、不引用任何 secret；runner 的自動更新關掉，由 Ansible 依 versions.yml 升版；runner 執行檔與 apt 套件由 playbook 直接連外下載，不經 bundle；repo 改成 public 之前一定要先移除 runner。 | repo 的每一位 admin 都能讓自己改過的 workflow 在主機上以 gh-runner 身分執行程式，job 之間不互相隔離，runner 上的綠燈不能當安全審核；runner 要在新版發布後約 30 天內手動升版，沒升會離線；隔離設定在主機上實測之前都只是靜態查核。 |
<!-- END_ADR_DASHBOARD -->
