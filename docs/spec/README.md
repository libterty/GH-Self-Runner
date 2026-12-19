# Spec（系統規格）

Spec 描述**系統現在怎麼運作**，是長期維護的真相來源。讀者是一個沒有前後文、要靠這份文件判斷系統行為的工程師。

這裡不放需求與驗收條件（[`../prd/`](../prd/)）、決策理由與歷史（[`../adr/`](../adr/)）、操作步驟（[`../operations/`](../operations/)）、調查結果（`docs/reports/`，留在本機、不進版控）。

## 建檔

- 一個功能領域一份檔案，檔名用 kebab-case 的領域名。第一份相關的 PRD 落地時才建，不要先建空檔。
- 複製 [`_template.md`](./_template.md)。固定三個 `##` 外框：`## 1. 核心名詞定義`、`## 2. 系統行為與約束`、`## 3. 相依與資料合約`，不得增刪或改名。底下的 `###` 子標題不編號，用讀者要找的那件事命名。
- 寫法照 `align-spec` skill 的文字規則。

## 施工標籤

spec 同時寫已上線的行為與已定案、還沒做的行為。還沒做的段落掛施工標籤，格式固定：

```markdown
`[待實作: YYYY-MM-DD-slug]`
```

`slug` 是 PRD 的檔名（不含 `.md`）。

| 標在哪 | 涵蓋範圍 |
|---|---|
| 標題尾端 | 整個小節都還沒上線 |
| 條列項目或句尾 | 只涵蓋那個項目與它底下縮排的子項目 |

同一段牽涉多份 PRD 時並排多個標籤，不要合併。

## 領域看板

由 `scripts/docs-governance-spec.sh` 產生，不要手改。

<!-- BEGIN_SPEC_DASHBOARD -->
| Domain file | Title | PRDs in progress |
|---|---|---|
| [`ci-runner.zh-TW.md`](./ci-runner.zh-TW.md) | CI 的 self-hosted runner 共用池 | None |
| [`k3s-host.zh-TW.md`](./k3s-host.zh-TW.md) | 主機與 k3s | None |
| [`observability.zh-TW.md`](./observability.zh-TW.md) | 觀測元件 | None |
<!-- END_SPEC_DASHBOARD -->

## 自動化治理

| 時機 | 做什麼 |
|---|---|
| commit 時（`.githooks/pre-commit`） | 標籤指向的 PRD 不存在或已廢止就擋下；PRD 已實作就自動拔掉標籤，列出被改的檔案、停下這次 commit，讓你確認後自己 `git add`；重產看板 |
| CI（`make docs-check`） | 同樣的檢查，但不改檔：有該拔的標籤或看板過時就失敗 |
