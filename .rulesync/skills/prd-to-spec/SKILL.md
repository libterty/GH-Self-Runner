---
name: prd-to-spec
description: >-
  把已確認的 PRD 寫進 docs/spec/，未上線的行為掛施工標籤，讓需求提出者在實作前確認規格。使用者說「PRD 確認了」
  「把 PRD 寫進 spec」「先把規格寫出來再做」，或 PRD 狀態改成「已確認」、還沒開始寫程式時使用。PRD 還是草稿時先回
  create-prd；開發完成要收尾、或只是改寫既有 spec 的文字時用 align-spec。
---

# PRD 寫進 spec

目的：在動手實作前，先把「PRD 做完之後系統會長什麼樣」寫進 spec，讓提出者對照確認。`docs/spec/` 同時放已上線的現況與已定案、還沒做的行為，兩者靠施工標籤區分。

前提：PRD 的 status 是「已確認」。

## 流程

1. **找出受影響的 spec**：讀 PRD 的〈影響範圍〉與 `docs/spec/` 現況。沒有對應的領域檔案就複製 `docs/spec/_template.md` 新建，一個功能領域一份。
2. **把需求轉成系統行為與合約**：寫法以 `align-spec` 的〈文字規則〉〈內容要求〉為準，從第一天就照規則寫，不要等收尾才改。重點：
   - 三個 `##` 外框不增刪、不改名；`###` 子標題用讀者要找的那件事命名，不編號。
   - 一個句子最多一個 MUST／MUST NOT，留給真的會被踩反的那一條，並寫出違反的後果。
   - 不用 emoji 與圖示。散文裡要說還沒做就寫「尚未實作」。
   - 行為有多條分支或取決於前置狀態時用 GIVEN／WHEN／THEN；單純的規則用敘述句。
   - 介面與資料表用程式碼區塊精確定義（TypedDict、JSON、SQL）。
   - 跨系統流程或狀態轉換畫 Mermaid 圖，語法照 `mermaid-and-timestamp-standards`。
3. **掛施工標籤**，格式完全照抄，治理腳本靠它比對：

   ```markdown
   `[待實作: YYYY-MM-DD-slug]`
   ```

   `slug` 是 PRD 的檔名去掉 `.md`。

   | 標在哪 | 涵蓋範圍 |
   |---|---|
   | 標題尾端 | 整個小節 |
   | 條列項目或句尾 | 只有那個項目與它底下縮排的子項目 |

   同一段牽涉多份 PRD 時並排多個標籤，不要合併或改寫既有的標籤。
4. **只改這次 PRD 相關的段落**，其他規格不動。
5. **檢查**：

   ```bash
   bash scripts/docs-governance-spec.sh
   ```

   標籤指向不存在的 PRD 會被擋下；通過後看板會更新。
6. **開一個 subagent 檢查**：spec 有沒有涵蓋 PRD 決策表的每一列與每條驗收條件、有沒有照文字規則、有沒有漏改其他文件（docs/concepts/glossary.zh-TW.md、其他 spec、runbook）。
7. **給提出者預覽**：列出改了哪幾份、每份新增或改變了什麼行為。確認後用 `conventional-commits` 提交（`docs(spec): ...`）。

開發完成後用 `align-spec` 收尾。
