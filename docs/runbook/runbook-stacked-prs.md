# 開 stacked PR

適用對象：要把一個功能拆成幾支互相疊著的 PR 的開發者，需要會用 `git` 與 `gh`。

什麼時候看：一個功能大到要拆成幾支依序 review 的 PR（例如 PRD → spec → 實作 → 對齊 spec），或下面那支剛合併、要把上面那支疊回 `main` 時。

下面的範例用票號 `ABC-123`、四支 PR #101～#104。整體流程：

| 步驟 | 做什麼 | 細節 |
| --- | --- | --- |
| 1 | 由下往上排分支：最底下那支的 base 是 `main`，其他每一支的 base 是它下面那支的分支 | 第 1 節 |
| 2 | 每一支從前一支的分支開，開 PR 時 base 指向前一支 | 第 2 節 |
| 3 | 用 `gh stack link` 把 PR 串成 GitHub stack（參數給 PR 編號，不給分支名稱） | 第 3 節 |
| 4 | 掛同一個 `stack:<票號>` label，讓 PR 清單篩得出同一串 | 第 4 節 |
| 5 | 由下往上合併；每合併一支，就把上面那支改 base 並 rebase 到 `main` | 第 5 節 |

---

## 1. 排好分支與 base

由下往上排：最底下那支的 base 是 `main`，其他每一支的 base 是它下面那支的分支。常見的切法是 PRD → spec → 實作 → 對齊 spec：

| PR | 分支 | base | 內容 |
| --- | --- | --- | --- |
| #101 | `docs/ABC-123-prd` | `main` | PRD |
| #102 | `docs/ABC-123-spec` | `docs/ABC-123-prd` | `prd-to-spec` 的 spec 變更 |
| #103 | `feat/ABC-123-impl` | `docs/ABC-123-spec` | 實作與測試 |
| #104 | `docs/ABC-123-align-spec` | `feat/ABC-123-impl` | `align-spec` 收尾 |

對齊 spec 也可以跟實作放同一支，不一定要另開。

---

## 2. 開分支與 PR

每一支都從前一支的分支開，PR 的 base 設成前一支的分支。

1. 從前一支的分支開新分支（以 #102 為例）：

   ```bash
   git fetch origin
   git switch -c docs/ABC-123-spec origin/docs/ABC-123-prd
   ```

2. 改完、commit、push 之後開 PR，base 指向前一支：

   ```bash
   gh pr create --draft --base docs/ABC-123-prd
   ```

   draft PR 不跑 CI（job 全部 skipped）。要看某一支的 CI，就把它標成 ready：`gh pr ready <N>`。

3. 下一支從這一支的分支開，依此類推。

同一串的 PR 標題都帶同一個票號，格式見 `generate-pr-message` skill。

完成後確認每支的 base：

```bash
for n in 101 102 103 104; do gh pr view $n --json number,baseRefName,headRefName,isDraft --jq '[.number,.baseRefName,.headRefName,.isDraft]|@tsv'; done
```

只有最底下那支的 base 是 `main`。

---

## 3. 串成 GitHub stack

GitHub 的 stack 讓每支 PR 顯示自己在這一串的位置。用官方的 `gh-stack` 擴充套件：

1. 安裝（每台機器一次）：

   ```bash
   gh extension install github/gh-stack
   ```

2. 由下往上給 PR 編號，`--base` 是最底下那支要合進去的分支：

   ```bash
   gh stack link --base main 101 102 103 104
   ```

**參數給 PR 編號，不要給分支名稱。** 給分支名稱時，那條分支會先被 push；它還沒有 PR 的話會直接幫它開一支新的。

不要加 `--open`，它會把整串 PR 都標成 ready for review。

完成後每支 PR 的 base 不變，PR 清單頁會顯示位置（例如 `4/4`）。清單頁看不出哪幾支屬於同一串，要篩出來就做第 4 節。

---

## 4. 用 label 把同一串篩出來

1. 建 label（一串一次）：

   ```bash
   gh label create "stack:ABC-123" --color 5319e7 --description "ABC-123 的 stacked PR（#101 → #104）"
   ```

2. 掛到每一支：

   ```bash
   for n in 101 102 103 104; do gh pr edit $n --add-label "stack:ABC-123"; done
   ```

3. 確認篩得出來：

   ```bash
   gh pr list --search 'is:pr is:open label:stack:ABC-123' --json number --jq '.[].number'
   ```

   應該剛好印出這四支。

label 不會跟著 stack 自動更新，之後加新的 PR 要自己再掛。

---

## 5. 由下往上合併

功能 PR 合進 `main` 用 squash，所以下面那支合併之後，上面那支的分支裡還留著下面那支的原始 commit，要重新疊到 `main` 上：

1. 合併之前，先記下最底下那支（#101）分支目前的 SHA。合併後分支會被刪掉（repo 開了 delete branch on merge），之後就拿不到了：

   ```bash
   git fetch origin
   OLD_BASE=$(git rev-parse origin/docs/ABC-123-prd)
   ```

2. 合併 #101。

3. 先把 #102 的 base 改成 `main`（GitHub 可能已經自動改好，跑一次無妨），再把它重新疊到 `main` 上：

   ```bash
   gh pr edit 102 --base main
   git fetch origin
   git switch docs/ABC-123-spec
   git rebase --onto origin/main "${OLD_BASE}"
   git push --force-with-lease
   ```

   順序是先改 base 再 push：之後跑的 CI 才會以 `main` 為 base。#102 還是 draft 時，這次 push 不跑 CI，要等第 4 步標成 ready 才跑。

4. #102 還是 draft 就標成 ready，觸發一次完整的 CI；等 `ci-ok` 綠了再合併，往上重複：

   ```bash
   gh pr ready 102
   gh pr checks 102 --watch
   ```

   不要重跑 draft 時期留下的 run：重跑沿用當時的 draft 狀態，job 全部 skipped，看起來像通過。

完成後每一支合併時的 diff 只有自己的改動。沒有做第 3 步的 rebase 就直接把 base 改成 `main`，PR 會顯示一堆已經合進去的改動，squash 時還可能出現衝突。

本節是一般的 git 與 gh 操作，沒有在 `gh-stack` 串起來的 stack 上逐步驗證過；`gh-stack` 本身若提供 rebase 指令，以它的說明為準（未驗證）。
