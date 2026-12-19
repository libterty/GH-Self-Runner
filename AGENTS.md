Please also reference the following rules as needed. The list below is provided in TOON format, and `@` stands for the project root directory.

rules[1]:
  - path: @.agents/memories/working-agreements.md
    description: 協作慣例：溝通方式、執行指令的習慣、哪些動作要當次授權、怎麼回報狀態
    applyTo[1]: **/*

# Additional Conventions Beyond the Built-in Functions

As this project's AI coding tool, you must follow the additional conventions below, in addition to the built-in functions.

<!-- 這份由 rulesync 從 .rulesync/rules/overview.md 產生。要改請改那份，再跑 make rulesync；直接改 CLAUDE.md 會被蓋掉，CI 也會擋。 -->

# CLAUDE.md

**GH-Self-Runner**：GitHub Actions 的 self-hosted runner 共用池。用 Ansible 從 Mac 經 SSH 在一台 Linux 主機上裝好 k3s，把 listener、runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s。目前服務的 repo 只有一個 private 的驗證 repo，repo 清單放在不進版控的 `inventories/<環境>/host_vars/<主機>.yml`。這個 repo 的 Python 只有測試與工具，沒有應用程式。專案介紹與開發流程見 [`README.md`](./README.md)；動手前先讀 [`docs/concepts/glossary.md`](./docs/concepts/glossary.md) 建立網域詞彙，用容易歧義的詞之前先對照它的 `_Avoid_` 清單。

## 文件權威順序

- **系統現況以 `docs/spec/` 為準。** 每份 spec 固定三節（核心名詞定義／系統行為與約束／相依與資料合約），子標題不編號，引用時寫標題名稱。
- **任何文件與實際程式碼或設定衝突時，以程式碼與設定為準**，然後回頭修文件。
- `docs/prd/` 是當次需求與驗收條件，`docs/adr/` 是決策當時的理由。兩者都是歷史記載：裡面提到的檔案路徑可能已經不存在，不要照著去找。
- **不要讀 `docs/prd/__ARCHIVED__/`**，除非使用者明確要你看已封存的需求。進行中的需求只看 `docs/prd/` 根目錄。
- 文件只描述現況。敘述不成立就直接改掉，**不要用「保留原文、上方加註推翻」的疊層寫法**：疊久了同一主題會有好幾段互相矛盾的敘述並存，照字面做就會做錯。

## 開發新需求：PRD → spec → 實作 → 對齊

新功能一律走這個循環，不要直接改程式，也不要另開一份隨手的規格文件。bug fix 與 refactor 不走。

```
想法 -[create-prd]-> PRD（草稿→已確認） -[prd-to-spec]-> spec 掛施工標籤 -> 實作 -[align-spec]-> 拔標籤、PRD 標已實作並封存
```

1. `create-prd`：把需求問成標準 PRD，寫進 `docs/prd/`，狀態留在「草稿」，提出者確認後才改「已確認」。
2. `prd-to-spec`：已確認的 PRD 寫進 `docs/spec/`（一個功能領域一份），還沒做的行為掛 `` `[待實作: YYYY-MM-DD-slug]` ``。
3. 實作、測試、驗證，見 `development-workflow` skill。
4. `align-spec`：核對實作與 spec，拔掉做完的標籤（不符時以實作為準改 spec），PRD 標「已實作」並 `git mv` 進 `docs/prd/__ARCHIVED__/`。

## 驗證信心的層級

單元測試會 mock 掉外部服務、SDK 與 GitHub API，所以**權限、SDK 內部行為、冷啟動、網路設定這類問題只有真的部署、打真實請求才看得到**。改動牽涉這些時，測試全過不代表能上線，要在部署環境打一次真實請求才算驗證完成。

注意：**用個人帳號的 CLI 手動驗證會給出假通過。** 個人身分通常是管理員，服務用的是自己的身分（listener 與探測各用一把 PAT）。CLI 全過只證明「設定對了」，不證明「服務有權限這樣呼叫」；少一條權限的症狀常常是每個請求都 4xx 或 5xx，看起來像下游壞了。

另外三種「功能看起來正常、設定檢查乾淨、資源狀態健康」的陷阱，各要靠不同的東西抓：

| 要抓什麼 | 靠什麼 |
|---|---|
| 預設值不對（某個選項的預設只開了一半的功能） | 跟參考實作或官方文件**逐欄位比對設定** |
| 權限不足 | **走服務自己身分的真實請求** |
| 規則類設定有一條寫錯 | 跑**完整的測試矩陣**，不要抽樣 |

量一個觀測點得到的結論，不要直接套到其他點上：同一個函式的不同出口、同一個設定的不同環境，行為可能不一樣。寫比對兩個集合的檢查時，一定要同時印出樣本數與失敗數；兩邊都是空集合時差集也是空的，看起來跟「完全一致」一模一樣。

## 上線與環境

| 環境 | 角色 | 規則 |
|---|---|---|
| `local` | Mac 上 OrbStack 的 arm64 機器 | 可以自己部署，用來驗權限、冷啟動、網路這類單元測試看不到的東西 |
| 新主機 | 正式環境，還沒到 | 部署規則等主機到了再定 |

- **部署一律從 Mac 經 SSH 跑 Ansible**，不把 repo 放到主機上跑。映像在 Mac 上打包（airgap），由 Ansible 複製到主機匯入 k3s。
- 機密一律不進版控，加密過的也一樣（repo 會公開，公開的加密檔可以被離線暴力破解）。CI runner 的兩把 PAT（listener、探測）由 `make ci-pat-store` 用 ansible-vault 加密成 `inventories/<環境>/ci-runner.vault`，`.gitignore` 擋住，只放在管理者的 Mac，要另外備份。vault 密碼也只在 Mac 上，主機與 CI 都沒有它。部署時 `deploy_runner.yml` 在 Mac 上解密，經 SSH 的連線送到主機。其他機密（例如 Grafana 的管理者密碼）只在叢集裡。
- 明文的 inventory 實際值（`hosts.yml`、`host_vars/<主機>.yml`）不進版控，只 commit 範例檔。
- 共用池只服務 **private** repo：public repo 的 fork PR 能在 runner Pod 裡執行任意程式碼。

## 分支、commit、PR

- **只用 `main` 一條分支。** 功能分支從 `main` 開，PR 回 `main`（squash merge）；release 直接在 `main` 上打 tag，步驟見 [`docs/contributing/release.md`](./docs/contributing/release.md)。
- commit 照 `conventional-commits` skill：英文、祈使句。stage 時列出路徑，不要 `git add -A`。commit 前跑 `make check`。
- PR 標題與描述用 `generate-pr-message` skill。一個功能拆成好幾支互相疊著的 PR 時，照 [`docs/contributing/stacked-prs.md`](./docs/contributing/stacked-prs.md)。
- release 說明、changelog 這類「一個變更一句話」的清單用 `change-summary` skill。
- 長命分支合併 `main` 前後，檢查 git 不會報衝突的撞號（ADR 編號、索引表的列），見 [`.rulesync/skills/development-workflow/SKILL.md`](./.rulesync/skills/development-workflow/SKILL.md#合併前檢查會靜默撞號的東西)。
- CI（`.github/workflows/ci.yml`）跑的就是 `make check` 的全部項目，一律在 GitHub-hosted 的 `ubuntu-latest`，不上共用池：這個 repo 會公開，fork 的 PR 不能碰到共用池。commit 前仍要在本機跑 `make check`，不要等 CI 才發現。給被服務的 repo 用的 workflow 範本在 `examples/consumer-workflows/`。

## 寫文件

| 內容 | 放哪 | 用哪支 skill |
|---|---|---|
| 這次要做什麼、怎樣算完成 | `docs/prd/` | `create-prd` |
| 系統現在怎麼運作 | `docs/spec/` | `prd-to-spec`、`align-spec` |
| 為什麼這樣選 | `docs/adr/` | `adr-madr` |
| 照著做就能完成一件事 | `docs/getting-started/`、`docs/operations/` | `runbook` |
| 讀完知道這塊怎麼運作的概念說明 | `docs/concepts/` | `runbook` |
| 開發、發版與協作慣例 | `docs/contributing/` | `runbook` |
| 一次調查、量測、比較的結果 | `docs/reports/`（留在本機，不進版控） | `report` |
| 網域詞彙與用語邊界 | `docs/concepts/glossary.md` | |

- 中文照 `zh-tw-natural-writing` 寫。書面文件不用 emoji，要強調就用粗體或「注意：」「關鍵：」開頭。
- 報告是歷史紀錄，結論被推翻時在檔頭追加「後續進度」，原文留著。
- 一個設計決定同時寫在 PRD、spec、ADR 時，改了決定就把每份受影響的文件從頭逐句重讀。只 grep 舊關鍵字會漏掉措辭不精確、影響範圍漏列這類不含舊詞的地方。

## AI 規則與 skill

- **`.rulesync/` 是唯一的來源。** `CLAUDE.md`、`.claude/rules/`、`.claude/skills/`、`.cursor/` 都由 `make rulesync` 產生，直接改會被蓋掉，`make rulesync-check` 也會擋。
- rulesync 會刪掉 `.claude/skills/` 裡沒有來源的 skill。個人用、不屬於這個專案的 skill 放 `~/.claude/skills/`。
- 寫或改 CLAUDE.md、rule、skill 時用 `writing-agent-instructions` skill。

## 文件地圖

| 需要什麼 | 去哪找 |
|---|---|
| 專案介紹、開發流程、指令 | `README.md`、`make help` |
| 網域詞彙 | `docs/concepts/glossary.md` |
| 進行中的需求 | `docs/prd/` |
| 系統現況規格 | `docs/spec/` |
| 架構決策 | `docs/adr/` |
| 操作步驟（部署、維運、常見故障） | `docs/operations/` |
| 合併後重新部署、只重跑一段、確認已生效、移除、換環境 | `docs/operations/deploy.md` |
| 共用池的部署、日常檢查、調並行數、升版、換 PAT、回退、全部移除 | `docs/operations/runner-pool.md` |
| 部署與共用池的常見故障、什麼時候要停下來 | `docs/operations/troubleshooting.md` |
| 主機與帳號的前提、第一次部署 | `docs/getting-started/requirements.md`、`docs/getting-started/quick-start.md` |
| 把一個 repo 加進共用池或拿掉 | `docs/getting-started/onboard-a-repository.md` |
| 共用池的架構圖解 | `docs/concepts/architecture.md` |
| inventory、共用池、觀測元件的變數與預設值，機密放在哪裡 | `docs/configuration/`（`inventory.md`、`runner-pool.md`、`observability.md`、`secrets.md`） |
| 開發環境、測試與檢查、寫文件的慣例 | `docs/contributing/development.md`、`docs/contributing/documentation.md` |
| 被服務的 repo 要放的 workflow 範本（探測、隔離的自我檢查） | `examples/consumer-workflows/` |
| 調查與量測報告、工作計畫 | 本機的 `docs/reports/`、`docs/plans/`，不進版控；要長期留的結論寫進 spec、ADR 或 runbook |
| 協作慣例（溝通、執行、授權邊界） | `.rulesync/rules/working-agreements.md`（產生 `.claude/rules/working-agreements.md`） |
| 這份文件的來源 | `.rulesync/rules/overview.md`，改完跑 `make rulesync` |
