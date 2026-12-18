---
name: conventional-commits
description: >-
  寫 commit message、決定 commit 怎麼拆、執行 git commit 時使用。格式是 Conventional Commits 的精簡版。
  PR 標題與描述用 generate-pr-message；release 的變更清單用 change-summary。
---

# Commit 規範

## 格式

```
<type>(<scope>): <subject>

<body>
```

- **type**：從下表挑一個。
- **scope**：受影響的模組、服務或文件類別，例如 `api`、`auth`、`prd`、`spec`、`ci`。範圍橫跨整個 repo 時可以省略。
- **subject**：英文、祈使句、小寫開頭、不加句號，50 個字元以內。說清楚做了什麼。
- **body**：選填，英文為主。寫**為什麼**這樣改（原因、取捨、依據的決策），不要把 subject 換句話再講一次。

| type | 什麼時候用 |
|---|---|
| `feat` | 新功能、新的可觀察行為 |
| `fix` | 修 bug |
| `docs` | 只改文件 |
| `refactor` | 外部行為不變的程式重構 |
| `test` | 只新增或修改測試 |
| `perf` | 效能改善，行為不變 |
| `ci` | CI 設定與 workflow |
| `chore` | 建置、工具、依賴、雜項 |
| `style` | 只改格式，不影響邏輯 |

範例：

```
fix(auth): reject tokens without an exp claim

Tokens without exp never expired, so a leaked token stayed valid forever.
The issuer always sets exp, so rejecting missing values breaks no caller.
```

## 怎麼拆

- 一個 commit 對應一個邏輯完整、可以單獨理解的變更。不相關的改動分開。
- 同一次討論產出的幾份高度相關文件（例如一組 ADR）可以放同一個 commit。跨主題的變更要拆開，例如程式邏輯與 CI 設定。
- 只看 `git log --oneline` 的人，要能猜到每個 commit 動了什麼。

## 動手前

1. 同時看 `git status`、`git diff`、`git log --oneline -10`，確認有哪些變更、既有訊息怎麼寫。
2. 確認 git 作者是對的：`git config user.email`。專案對作者 email 有規定（寫在 CLAUDE.md）而不符合時，不要 commit，先提醒使用者設定。
3. **stage 時列出具體路徑，不要 `git add -A` 或 `git add .`**（從範本初始化的第一個 commit 例外，那時工作區只有範本的檔案）。工作區裡常有不相關或沒有來源的檔案（例如別人的本機 skill），一起帶進去會讓 CI 紅，或洩漏不該進版控的內容。加完看一次 `git status --short`。
   `git mv` 之後不要再 `git add` 舊路徑：那會讓整個 `git add` 失敗、一個檔都沒加；用 `;` 串著 commit 時，commit 只收進改名、內容還是舊的。commit 前看一次 `git diff --cached --stat`。
4. 跑 `make check`，不要接 pipe（理由見協作慣例〈執行指令〉）。
5. commit message 用 heredoc 傳，多行格式才不會壞：

   ```bash
   git commit -m "$(cat <<'EOF'
   docs(adr): record the decision to queue audit writes

   Writing audit rows inline added a database round trip to every request.
   EOF
   )"
   ```

6. commit 完 `git show --stat HEAD` 看一次，確認只有自己改的檔案，特別是 `.claude/`、`.cursor/` 底下。

## 不要做的事

- 使用者沒要求就不要 commit。commit 前先用文字說明這次異動的範圍與原因。
- 使用者沒要求就不要 `--amend`、不要 `--no-verify` 跳過 hook。hook 失敗時修好問題再重新 commit。
- 不要直接 commit 到 `main`，從功能分支開 PR。
