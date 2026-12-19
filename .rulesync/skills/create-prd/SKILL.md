---
name: create-prd
description: >-
  把一個新功能的想法問成標準 PRD，寫進 docs/prd/。使用者說「建立 PRD」「寫需求文件」「我想做一個新功能」，
  或要開始一個新功能卻還沒有 PRD 時使用。bug fix、refactor、純文件修改不需要 PRD；PRD 已經確認、要寫進
  spec 時改用 prd-to-spec。
---

# 建立 PRD

PRD 是一份**變更提案**：這次要做什麼、不做什麼、怎樣算做完。它不描述系統現況（那是 `docs/spec/`），也不記錄決策理由（那是 `docs/adr/`）。

寫的時候守住三件事：

- **不自己補**。使用者沒講到的系統邊界與相依，一律當成未知，直接問。
- **驗收條件非黑即白**。每一條都要能寫成測試斷言，不用形容詞。
- **文件是拿來查的**。一句話一個事實，不寫開場白；一段最多粗一個關鍵字，讓人掃得到。

## 流程

1. **問需求**：照 `docs/prd/playbook.md#1-requirements-discovery` 的七個問題分批問。需求探索一次只問 2～3 題，比協作慣例的上限（四題）少，因為這些是開放式問題。使用者一開始就回答過的題目跳過。
2. **審邊界**：讀 `README.md` 與 `docs/spec/` 相關的檔案，再照 `docs/prd/playbook.md#2-boundary-review` 的面向追問：錯誤處理、上下游、權限與資料隔離、相容性。
3. **建草稿**：複製 `docs/prd/_template.md` 成 `docs/prd/YYYY-MM-DD-<kebab-case>.md`（日期用 `date +%F` 取），status 留「草稿」。照範本註解把答案填進各區塊。
4. **補邊界條件**：重看 Given-When-Then 表，錯誤路徑、併發衝突、重複請求、權限不足各有沒有一列。沒有就補。
5. **驗證**：

   ```bash
   bash scripts/docs-governance-prd.sh validate docs/prd/<檔名>.md
   ```

   沒過就修到過。commit 時 pre-commit hook 會清掉範本的 HTML 註解並重產看板。
6. **交出去**：用 `conventional-commits` 寫 commit（`docs(prd): ...`），要開 PR 就用 `generate-pr-message`。

## 最後一定要給的清單

結束前列一份**風險與未決事項**：這次無法自己驗證、或仍沒把握的相依與假設，每條寫清楚要問誰或怎麼確認。真的沒有，就明講「這份 PRD 沒有已知的未決風險」。

## 之後

- 提出者確認後，status 改「已確認」，接著跑 `prd-to-spec`。
- PRD 定案之後不再改需求內容，只會改 status 與收尾時的完成註記。需求變了就開新的 PRD，舊的標「已廢止」並在頂端寫明被哪份取代。檔名是主鍵，不能改名也不能刪除。
