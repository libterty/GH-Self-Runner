[English](./documentation.md) | **繁體中文**

# 寫文件

給要新增或修改 `docs/` 底下的頁面、README 或 `examples/consumer-workflows/README.md` 的人：哪種文件放哪裡、英文頁與繁體中文翻譯怎麼保持同步、怎麼引用一個章節、哪些檢查會擋。

## 哪種文件放哪裡

| 內容 | 放哪裡 | agent 的 skill |
|---|---|---|
| 一次變更要做什麼、怎樣算完成 | [`docs/prd/`](../prd/) | `create-prd` |
| 系統現在怎麼運作 | [`docs/spec/`](../spec/) | `prd-to-spec`、`align-spec` |
| 為什麼這樣選 | [`docs/adr/`](../adr/) | `adr-madr` |
| 第一次上手的步驟 | [`docs/getting-started/`](../getting-started/) | `runbook` |
| 部署、維運、修故障的步驟 | [`docs/operations/`](../operations/) | `runbook` |
| 系統某一塊怎麼運作、網域詞彙 | [`docs/concepts/`](../concepts/) | `runbook` |
| 開發、發版與協作慣例 | [`docs/contributing/`](./) | `runbook` |
| 文件用的圖 | [`docs/images/`](../images/) | |
| 一次調查、量測、比較的結果 | `docs/reports/`，留在本機，不進版控 | `report` |

PRD、spec、ADR 怎麼新增，以及腳本會檢查的格式，寫在各目錄的 README：[`docs/prd/README.zh-TW.md`](../prd/README.zh-TW.md)、[`docs/spec/README.zh-TW.md`](../spec/README.zh-TW.md)、[`docs/adr/README.zh-TW.md`](../adr/README.zh-TW.md)。

- **文件跟程式碼或設定衝突時，以程式碼為準。** 回頭改文件。
- 文件只描述現況。敘述不成立就直接改寫，不要保留原文、在上面加註推翻：疊幾次之後，同一頁會有好幾段互相矛盾的敘述，照字面做的人就會做錯。
- PRD 與 ADR 是歷史記載，裡面提到的檔案路徑可能已經不存在。
- 一個決定同時寫在 PRD、spec、ADR，決定改了，就把每份受影響的頁面從頭到尾重讀一次。搜尋舊關鍵字會漏掉換了說法、意思一樣的句子。

## 兩種語言保持同步

英文頁是正本，旁邊的 `page.zh-TW.md` 是它的繁體中文翻譯。`docs/` 底下每個 `.md`、根目錄的 `README.md` 與 `CONTRIBUTING.md`、`examples/consumer-workflows/README.md` 都要成對。以下不用：

- `_template.md`
- `docs/prd/` 的 PRD 只有英文（那裡的 README 與 `playbook.md` 要成對）
- `docs/reports/` 與 `docs/plans/` 不進版控
- `LICENSE`、`CODE_OF_CONDUCT.md`、`SECURITY.md`、`MAINTAINERS.md` 只有英文
- `.github/`，以及產生出來的 `AGENTS.md` 與 `CLAUDE.md`

每一對的規則：

- 第一行（有 frontmatter 的話放在 frontmatter 後面）是切換列。英文頁是 `**English** | [繁體中文](./page.zh-TW.md)`，zh-TW 頁是 `[English](./page.md) | **繁體中文**`。
- 英文頁只連英文頁，切換列是唯一的例外。zh-TW 頁連到的頁面有 `.zh-TW.md` 時，一律連 `.zh-TW.md`。
- 兩頁的結構要一樣：各層標題的數量、fenced code block 的數量、圖片目標、施工標籤、frontmatter 的 `status` 與 `date` 都相同。
- **兩種語言在同一個變更裡一起改。** 只改一邊，檢查就會失敗。改名與刪除也要兩個檔案一起。
- 先寫英文頁，再逐句翻成中文。中文照 `zh-tw-natural-writing` skill 寫。
- 圖片放 `docs/images/`，兩種語言共用，所以圖裡的文字是英文。alt 文字要翻。
- 書面文件不用 emoji。要強調就用粗體，或用「注意：」「關鍵：」開頭。

改成英文的過渡期間，[`docs/.i18n-pending`](../.i18n-pending) 列出還沒有英文版的頁面。清單上的頁面可以少其中一個檔案、內容可以還是中文，也不受同步規則限制。兩個檔案都有了就刪掉那一列；成對的頁面還留在清單上，檢查會失敗。頁面還在清單上時，英文頁連它的 `.zh-TW.md`。

## 引用一個章節

引用章節時寫路徑加 anchor，例如 `docs/spec/ci-runner.md#resource-limits`。anchor 照 GitHub 的規則由標題算出來：轉小寫、去掉標點、空白換成 `-`、中文字保留，重複的標題依序加上 `-1`、`-2`。

- 程式碼、註解、測試與英文頁，用英文頁與它的 anchor。zh-TW 頁連 `.zh-TW.md` 與它自己的 anchor。
- 不要把施工標籤或其他之後會變的東西放進標題：anchor 會跟著變。
- 改標題就會改 anchor。同一個變更裡把所有引用一起改；`make docs-check` 與 `tests/test_doc_references.py` 會列出斷掉的。
- 還在過渡清單上的頁面用舊寫法引用：`.zh-TW.md` 頁的路徑後面接用〈〉括起來的標題。每一頁有了英文版之後，這些引用會換成 anchor。

## 檢查你的修改

```bash
make docs-check DOCS_BASE=origin/main
```

| 檢查 | 做什麼 |
|---|---|
| `scripts/docs-governance-prd.sh check` | 相對於 base 的 PRD 檔名鎖、每份進行中 PRD 的格式、只能是英文、看板是最新的 |
| `scripts/docs-governance-spec.sh check` | 每個施工標籤指向存在且沒有撤回的 PRD、沒有殘留已實作 PRD 的標籤、看板是最新的 |
| `scripts/docs-governance-adr.sh check` | 從 base 以來沒有刪除或改名既有的 ADR、檔名、編號連續、必要的 frontmatter、索引是最新的 |
| `python3 scripts/docs_i18n.py links` | 每個相對連結與圖片目標都存在，包括 `#anchor` |
| `python3 scripts/docs_i18n.py check` | 頁面成對、切換列、連結規則、結構一致，以及兩種語言一起改 |

沒有 `DOCS_BASE` 時，同步檢查只看還沒 commit 的修改；帶上它，檢查會涵蓋整條分支，CI 就是這樣跑。`make install` 啟用的 pre-commit hook 會對 stage 的內容跑治理腳本與雙語檢查；連結檢查只在 `make docs-check` 跑。hook 也會重新產生 PRD、spec、ADR 的看板並加進 commit，所以不要手改看板。它拔掉已實作 PRD 的施工標籤時，會列出改到的檔案並停下這次 commit，讓你檢查後自己 `git add`。
