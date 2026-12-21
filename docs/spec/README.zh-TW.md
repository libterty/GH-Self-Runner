[English](./README.md) | **繁體中文**

# Spec（系統規格）

Spec 描述**系統現在怎麼運作**，是長期維護的真相來源。讀者是一個沒有前後文、要靠這份文件判斷系統行為的工程師。

這裡不放需求與驗收條件（[`../prd/`](../prd/README.zh-TW.md)）、決策理由與歷史（[`../adr/`](../adr/README.zh-TW.md)）、操作步驟（[`../operations/`](../operations/README.zh-TW.md)）、調查結果（`docs/reports/`，留在本機、不進版控）。

## 建檔

- 一個功能領域一份檔案，檔名用 kebab-case 的領域名。第一份相關的 PRD 落地時才建，不要先建空檔。
- 複製 [`_template.md`](./_template.md)（只有英文）。章節沒有固定，頁面需要哪些就留哪些。常見的頁面是開頭一段，接著是 Overview、How it works、Configuration、Contracts、Limitations、Verification status 這類章節。
- `###` 子標題不編號，用讀者要找的那件事命名。
- 值寫實際值，不要寫「適當的值」。
- 「做錯了不會報錯」的事（測試不會紅、服務看起來正常，但結果是壞的）用粗體的完整句子寫，句子裡要說明錯了會發生什麼。
- 一句最多一個 MUST。
- 沒實際跑過的要標明：「Not verified」（未驗證）、「Static review only」（只靠讀程式碼推論）或「To be confirmed」（待確認）。
- 每份 spec 都有英文頁與結構相同的 `.zh-TW.md` 翻譯，兩邊的施工標籤必須完全一樣。
- 程式碼、註解、測試與英文頁引用章節時寫成 `docs/spec/<頁面>.md#<anchor>`，anchor 是英文標題照 GitHub 規則算出的 slug；zh-TW 頁面則連到 `.zh-TW.md` 頁面與它自己的 anchor。改標題會改到 anchor，所以要一起改所有引用；`tests/test_doc_references.py` 與 `make docs-check` 會列出壞掉的引用。
- 文字寫法照 `align-spec` skill。

## 施工標籤

spec 同時寫已上線的行為與已定案、還沒做的行為。還沒做的段落掛施工標籤，格式固定：

```markdown
`[planned: YYYY-MM-DD-slug]`
```

`slug` 是 PRD 的檔名（不含 `.md`）。zh-TW 頁面使用一模一樣的英文標籤。

| 標在哪 | 涵蓋範圍 |
|---|---|
| 小節正文的第一行 | 整個小節都還沒上線 |
| 條列項目或句尾 | 只涵蓋那個項目與它底下縮排的子項目 |

標籤不要放在標題行：之後拔掉標籤時，標題的 anchor 會跟著變。同一段牽涉多份 PRD 時並排多個標籤，不要合併。

## 領域看板

由 `scripts/docs-governance-spec.sh` 產生，不要手改。這裡列每份 spec 的 `.zh-TW.md` 頁面，英文的 README 列的是英文頁。

<!-- BEGIN_SPEC_DASHBOARD -->
| 領域檔案 | 標題 | 施工中的 PRD |
|---|---|---|
| [`ci-runner.zh-TW.md`](./ci-runner.zh-TW.md) | CI 的 self-hosted runner 共用池 | [`2026-12-21-remove-probe-dispatch`](../prd/2026-12-21-remove-probe-dispatch.md) |
| [`k3s-host.zh-TW.md`](./k3s-host.zh-TW.md) | 主機與 k3s | [`2026-12-21-remove-probe-dispatch`](../prd/2026-12-21-remove-probe-dispatch.md) |
| [`observability.zh-TW.md`](./observability.zh-TW.md) | 觀測元件 | [`2026-12-21-remove-probe-dispatch`](../prd/2026-12-21-remove-probe-dispatch.md) |
<!-- END_SPEC_DASHBOARD -->

## 自動化治理

| 時機 | 做什麼 |
|---|---|
| commit 時（`.githooks/pre-commit`） | 標籤指向的 PRD 不存在或已廢止就擋下；PRD 已實作就從兩種語言的頁面自動拔掉標籤，列出被改的檔案、停下這次 commit，讓你確認後自己 `git add`；重產看板 |
| CI（`make docs-check`） | 同樣的檢查，但不改檔：有該拔的標籤或看板過時就失敗 |
