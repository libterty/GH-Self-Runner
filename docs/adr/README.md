# 架構決策記錄（ADR）

這裡記錄難以反悔、而且當時有真實取捨的技術決策，格式採 [MADR](https://adr.github.io/madr/)。寫法見 `adr-madr` skill。

ADR 記的是**當時為什麼這樣選**。系統現在怎麼運作寫在 [`../spec/`](../spec/)，兩者不互相取代。

## 新增一份 ADR

1. 複製 [`_template.md`](./_template.md)，檔名 `NNNN-<kebab-case>.md`，`NNNN` 是目前最大編號加 1，從 `0001` 開始。
2. 填 frontmatter：`status`、`date`、`outcome`（結論一句話）、`notes`（代價與影響）。`outcome` 與 `notes` 會被抽進下面的索引。
3. commit 時 `.githooks/pre-commit` 會檢查並重產索引；CI 的 `make docs-check` 會再檢查一次。不要手改索引。

## 狀態

| status | 意思 |
|---|---|
| `proposed` | 草擬中，還沒定案 |
| `accepted` | 已定案，目前有效 |
| `rejected` | 評估過、決定不採用。留著是讓之後的人知道這個方向已經評估過 |
| `deprecated` | 曾經有效、現在不再是期望的方向，而且沒有單一的後繼 ADR |
| `superseded by ADR-NNNN` | 被另一份特定的 ADR 取代 |

決策改了就寫一份新的 ADR，把舊的 status 改成 `superseded by ADR-NNNN`。既有的 ADR 不能刪除或改名，CI 會擋；內文也不改寫，這一條靠 review 守。

## 索引（新到舊）

<!-- BEGIN_ADR_DASHBOARD -->
目前還沒有 ADR。
<!-- END_ADR_DASHBOARD -->
