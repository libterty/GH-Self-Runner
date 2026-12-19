**English** | [繁體中文](./README.zh-TW.md)

# Architecture Decision Records (ADR)

This directory records technical decisions that are hard to reverse and had a real trade-off at the time. The format is [MADR](https://adr.github.io/madr/). See the `adr-madr` skill for how to write one.

An ADR records **why the choice was made then**. How the system works today is written in [`../spec/`](../spec/); the two do not replace each other.

## Adding an ADR

1. Copy [`_template.md`](./_template.md) to `NNNN-<kebab-case>.md`. `NNNN` is the highest existing number plus one, starting at `0001`.
2. Fill in the frontmatter: `status`, `date`, `outcome` (the decision in one sentence) and `notes` (the cost and impact). `outcome` and `notes` are copied into the index below.
3. Write the translation as `NNNN-<kebab-case>.zh-TW.md` with the same `status` and `date`, and translated `outcome` and `notes`. A translation does not take a number of its own.
4. On commit, `.githooks/pre-commit` checks the files and regenerates the index; CI runs `make docs-check` to check again. Do not edit the index by hand.

## Status

| status | Meaning |
|---|---|
| `proposed` | Being drafted, not decided yet |
| `accepted` | Decided and currently in force |
| `rejected` | Evaluated and decided against. It stays so that nobody has to evaluate the same direction again |
| `deprecated` | Was in force, is no longer the desired direction, and has no single successor ADR |
| `superseded by ADR-NNNN` | Replaced by one specific ADR |

When a decision changes, write a new ADR and set the old one's status to `superseded by ADR-NNNN`. An existing ADR can never be deleted or renamed; CI blocks that. Its body is not rewritten either, in either language; that rule is kept by review.

## Index (newest first)

<!-- BEGIN_ADR_DASHBOARD -->
| ADR | Title | Status | Outcome | Consequences |
|---|---|---|---|---|
| [0005](./0005-grafana-sidecars-owned-by-the-runner-role.md) | CI 的 dashboard 與告警規則由 github_runner role 放成 ConfigMap，Grafana 的 sidecar 收進去，移除時先刪規則、確認、才刪 ConfigMap | `accepted` | CI 的 Grafana dashboard 與五條告警規則改成 github_runner role 擁有的帶 label ConfigMap（monitoring namespace），由 Grafana chart 的 dashboard 與告警 sidecar 收進去，observability 不再帶任何 CI 內容；sidecar 是原生 sidecar，RBAC 用自己建的只讀 configmaps 的 Role（rbac.useExistingRole），不用 chart 帶 secrets 的 ClusterRole；移除時先換成只有 deleteRules 的 ConfigMap、確認 Grafana 已經沒有規則才刪 ConfigMap，再刪 dashboard 與空的 CI 資料夾；CI 資料夾由 dashboard ConfigMap 的 annotation 決定，provider 不寫死資料夾。 | Grafana 的 Pod 多兩個 container（各 128Mi），本機要多約 256Mi；chart 14.7.1 的 init 版告警 sidecar 沒有 reload 的 URL 與帳密，要用 env 與 envValueFrom 補，之後換 chart 版本要重新對照；移除時要 kubectl exec 進 sidecar 呼叫 Grafana 的 API，Grafana 還是沒有 sidecar 的舊版時移除會停在最後一步；deleteRules、原生 sidecar 的啟動順序已在 local 驗過，資料夾改由 annotation 決定之後還沒驗。 |
| [0004](./0004-encrypted-secrets-in-repo-with-ansible-vault.md) | 機密目錄的值與 CI runner 的 PAT 用 ansible-vault 格式加密放進 repo，只在 Mac 上用 VaultLib 加解密 | `accepted` | 機密目錄的值與 CI runner 的 GitHub PAT 用 ansible-vault 格式整檔加密後放進 repo（每個環境一份 secrets.vault，PAT 另存 inventories/<正式環境>/ci-runner.vault），推翻「機密不進版控」；加解密只在管理者的 Mac 上用 Python 在行程內呼叫 ansible 的 VaultLib，不用 ansible-vault CLI、不用 sops＋age；vault 密碼一組共用、放密碼管理工具、至少 20 字元，主機、CI、make check 都沒有它。 | git 歷史裡的舊密文用舊密碼永遠解得開，vault 密碼外洩時這些值要當成已外洩，但換值的流程還沒有；ENV 給錯且機密目錄與 Secret 都不見時會用別的環境的值建 Secret；PAT 在主機上仍以環境變數存在於那次部署的行程；整檔加密，diff 看不出改了哪個值。 |
| [0003](./0003-own-listener-with-two-repo-level-scale-sets.md) | CI runner 改由自己寫的 listener 管理每個 repo 兩個 repo 層級的 scale set，靠 capacity 決定先後，PAT 放進叢集 | `accepted` | CI runner 改成自己寫的 listener（用 actions/scaleset，不裝 ARC）管理每個 repo 兩個 repo 層級的 scale set（<repo>-push、<repo>-pr），以每個 scale set 的 capacity 控制先後（push 優先於 PR），排隊需求用 REST 查，runner 是一個 job 一個 Pod 的 ephemeral JIT runner；listener 用 repo admin 建的 fine-grained PAT，放在叢集裡，推翻 ADR-0002 的「叢集不放 PAT」。 | PAT 要 Administration 寫入與 Actions 讀取，綁在建立者的個人帳號上，人離開或 PAT 到期 CI 就停；listener 沒關 session 就重啟時約 75 秒開不了 session；REST 查排隊會吃 PAT 的 rate limit；同一個 scale set 裡哪個 job 先跑由 GitHub 決定，listener 管不到。 |
| [0002](./0002-ci-runner-as-resident-pods-in-k3s.md) | self-hosted runner 改成 k3s 裡的常駐 Pod，不用 ARC，映像自己建進 bundle | superseded by ADR-0003 | self-hosted runner 改成 k3s 裡 ci-runners namespace 的常駐 Pod，每個 repo 一組 StatefulSet，以一次性的註冊 token 註冊、註冊資訊存在各自的 PVC；不裝 ARC，叢集裡不放 PAT 或 GitHub App 私鑰；runner 映像以官方 actions-runner 映像（依 digest）為底自己建、進 bundle；每天重啟的 CronJob 用獨立、依 digest 釘住的 kubectl 映像；只跑 CI、不放 secret、repo 層級、repo 改成 public 前先移除、公網 DNS、關掉自動更新由版本升級，沿用 ADR-0001。 | repo admin 仍能讓自己改過的 workflow 在 runner Pod 裡執行，同一個 Pod 的 job 共用快取到每天重啟為止；並行數與資源上限是設定值，要手動調；NetworkPolicy 由 k3s 內建的 kube-router 執行，擋不擋得住私有網段與主機 IP 要在主機上用自我檢查實測。 |
| [0001](./0001-self-hosted-ci-runner-on-a-shared-host.md) | self-hosted runner 放在正式主機，只跑 CI、不放 secret、由 Ansible 升版 | superseded by ADR-0002 | 在正式主機 上裝一個 repo 層級的 self-hosted runner，只跑 ci.yml 的七個靜態檢查 job，不跑任何部署、不引用任何 secret；runner 的自動更新關掉，由 Ansible 依 versions.yml 升版；runner 執行檔與 apt 套件由 playbook 直接連外下載，不經 bundle；repo 改成 public 之前一定要先移除 runner。 | repo 的每一位 admin 都能讓自己改過的 workflow 在主機上以 gh-runner 身分執行程式，job 之間不互相隔離，runner 上的綠燈不能當安全審核；runner 要在新版發布後約 30 天內手動升版，沒升會離線；隔離設定在主機上實測之前都只是靜態查核。 |
<!-- END_ADR_DASHBOARD -->
