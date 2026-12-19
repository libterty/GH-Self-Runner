---
name: adr-madr
description: >-
  用 MADR 格式寫架構決策記錄（ADR）到 docs/adr/。做了一個難以反悔、有真實替代方案的技術決策，或使用者說
  「寫 ADR」「把這個決定記下來」「為什麼當初這樣選要留紀錄」時使用；也用在一份新決策取代舊 ADR 時。系統現況
  寫 docs/spec/（align-spec），當次需求寫 docs/prd/（create-prd），都不是 ADR。
---

# ADR 撰寫規範（MADR）

ADR 記錄**當時為什麼這樣選**。系統現在怎麼運作寫在 `docs/spec/`；ADR 定案後不再改寫內文，決策變了就寫一份新的。

範本是 `docs/adr/_template.md`，索引是 `docs/adr/README.md`（由腳本產生，不要手改）。

## 什麼時候寫

三個條件**同時成立**才寫：

1. **難以反悔**：之後要改的成本高。
2. **不是顯而易見**：接手的人看到程式碼，很可能會疑惑「為什麼這樣做」。
3. **有真實的取捨**：當時有具體的替代方案，刻意選了其中一個。

只有一個選項、或任何人都會這樣做的事，不寫 ADR。

## 編號與檔名

- 檔名 `docs/adr/NNNN-<kebab-case>.md`。`NNNN` 是目前最大編號加 1，從 `0001` 開始：

  ```bash
  ls docs/adr | grep -E '^[0-9]{4}-' | sort | tail -1
  ```

- 不跳號、不重用。兩支分支同時新增 ADR 會撞號，git 不會報衝突，合併前再對一次 `origin/main` 的最大編號。

## 內容

- **frontmatter 放在檔案第一行**，前面不能有任何東西（包含 HTML 註解）。
- `status`、`date`、`outcome`、`notes` 必填。`outcome` 是結論一句話，`notes` 是代價與影響；兩欄會被抽進索引，寫成讀索引的人一眼看得懂的句子。
- **`outcome` 與 `notes` 的值裡不要用 ASCII 雙引號**，要引用就用「」。值外層的雙引號是 YAML 語法，裡面再出現雙引號容易讓解析出錯。
- `decision-makers`、`consulted`、`informed` 只在有明確的人時才填，沒有就刪掉那一行，不要猜名字。
- **內文用中文，MADR 的 `##` 區塊標題維持英文**（`Context and Problem Statement`、`Considered Options`…），相容標準 ADR 工具。
- `Considered Options` 與 `Pros and Cons of the Options` 至少要有採用的方案與**一個被拒絕的方案**。寫不出被拒絕的方案，通常代表這件事不需要 ADR。
- 用詞與 `docs/concepts/glossary.zh-TW.md` 一致。中文照 `zh-tw-natural-writing`。

## 決策變了

ADR 是歷史紀錄，不改寫內文：

1. 寫一份新編號的 ADR 記錄新決策，`More Information` 用相對連結指回舊的。
2. 舊 ADR 只改 frontmatter 的 `status` 為 `superseded by ADR-NNNN`。

已存在的 ADR 不能刪除或改名，CI 會擋。

## 檢查

commit 時 pre-commit hook 會檢查並重產索引。手動跑：

```bash
bash scripts/docs-governance-adr.sh
```

會擋下的：既有 ADR 被刪改名、檔名格式不對、編號不連續、frontmatter 不在第一行、status 不合法、`outcome` 或 `notes` 是空的。
