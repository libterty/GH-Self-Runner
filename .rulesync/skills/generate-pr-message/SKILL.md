---
name: generate-pr-message
description: >-
  產生單一 PR 的標題與描述。使用者說「寫 PR 描述」「開 PR」「PR title」，或你要用 gh pr create 開 PR 時使用。
  release 的變更清單與多個 PR 的彙整用 change-summary；commit message 用 conventional-commits。
---

# PR 標題與描述

## 1. 收集資訊

**先確定這支 PR 的 base**：一般功能 PR 的 base 是 `main`，stacked PR 的 base 是下面那支的分支，不要一律當成 `main`。

```bash
git branch --show-current
gh pr view --json baseRefName --jq .baseRefName 2>/dev/null   # PR 已經開了的話
```

使用者給了起點 commit 就用它，否則用 base 分支：

```bash
BASE=origin/main   # 或使用者給的 commit、stack 裡下面那支的分支
git fetch origin
git log --oneline "$BASE"..HEAD
git diff --stat "$BASE"...HEAD
git diff "$BASE"...HEAD
```

完整 diff 只拿來分析，不要整段貼出來。

## 2. 標題

```
<type>(<scope>): <subject>
```

專案有票號系統時加在最前面：`<票號>: <type>(<scope>): <subject>`。票號從分支名或 commit 訊息找；找不到就問一次，不要編。專案沒有票號系統就不加，也不用問。

- type 與 scope 的規則同 `conventional-commits`。
- 英文、祈使句、不加句號。只有專有的業務名詞可以用中文。

## 3. 描述

照 `.github/pull_request_template.md` 的欄位寫，中文。

- **第一行一句話講這支 PR 做什麼。** 變更複雜時，後面再補 reviewer 需要的細節：為什麼這樣改、取捨、沒做的部分。
- 「怎麼驗證的」只寫實際跑過的指令與結果。只有部署後才驗得到的（權限、外部服務、冷啟動）寫明驗了沒有。
- 證據很長（測試輸出、評測數字、截圖）時，描述只寫結論，完整證據另外貼成 PR 留言。
- 「需要注意」寫 migration、設定或環境變數變更、外部契約變更、部署順序。沒有就寫「無」。
- 範本的 checkbox 依實際做過的勾，沒做的不要勾。
- 不用 emoji。不確定的內容不要寫成事實，以 diff 為準。

## 4. 輸出

先給使用者看標題與描述，確認後再用 `gh pr create --base <base> --title ... --body-file ...` 開。stacked PR 另外照 `docs/contributing/stacked-prs.zh-TW.md` 掛 label 與串 stack。
