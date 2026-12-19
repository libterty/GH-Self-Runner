[English](./stacked-prs.md) | **繁體中文**

# Stacked PR

適用對象：要把一個功能拆成幾支互相疊著的 PR 的開發者，需要會用 `git` 與 `gh`。

什麼時候看：一個功能大到要拆成幾支依序 review 的 PR（例如 PRD、spec、實作、對齊 spec），或下面那支剛合併、要把上面那支移到 `main` 上時。

下面的範例用一串叫 `per-repo-cap` 的 stack，有四支 PR，#101～#104。整體流程：

| 步驟 | 做什麼 | 細節 |
|---|---|---|
| 1 | 由下往上排分支：最底下那支的 base 是 `main`，其他每一支的 base 是它下面那支的分支 | [排好分支與 base](#排好分支與-base) |
| 2 | 每一支從下面那支的分支開，開 PR 時 base 指向那支分支 | [開分支與 PR](#開分支與-pr) |
| 3 | 用 `gh stack link` 把 PR 串成 GitHub stack，參數給 PR 編號，不給分支名稱 | [串成 GitHub stack](#串成-github-stack) |
| 4 | 每一支都掛同一個 `stack:<name>` label，讓 PR 清單篩得出這一串 | [用 label 把同一串篩出來](#用-label-把同一串篩出來) |
| 5 | 由下往上合併；每合併一支，就把上面那支的 base 改成 `main` 並 rebase | [由下往上合併](#由下往上合併) |

---

## 排好分支與 base

由下往上排：最底下那支的 base 是 `main`，其他每一支的 base 是它下面那支的分支。常見的切法是 PRD、spec、實作、對齊 spec：

| PR | 分支 | base | 內容 |
|---|---|---|---|
| #101 | `docs/per-repo-cap-prd` | `main` | PRD |
| #102 | `docs/per-repo-cap-spec` | `docs/per-repo-cap-prd` | `prd-to-spec` 的 spec 變更 |
| #103 | `feat/per-repo-cap` | `docs/per-repo-cap-spec` | 實作與測試 |
| #104 | `docs/per-repo-cap-align-spec` | `feat/per-repo-cap` | `align-spec` 收尾 |

對齊 spec 也可以跟實作放同一支，不一定要另開。

---

## 開分支與 PR

每一支都從下面那支的分支開，PR 的 base 設成那支分支。

1. 從下面那支的分支開新分支（以 #102 為例）：

   ```bash
   git fetch origin
   git switch -c docs/per-repo-cap-spec origin/docs/per-repo-cap-prd
   ```

2. 改完、commit、push 之後開 PR，base 指向下面那支：

   ```bash
   gh pr create --draft --base docs/per-repo-cap-prd
   ```

   draft PR 不跑 CI（job 全部 skipped）。要看某一支的 CI，就把它標成 ready：`gh pr ready <N>`。

3. 下一支從這一支的分支開，依此類推。

每一支 PR 有自己的 Conventional Commits 標題，Related 都連到同一個 issue。

完成後確認每支的 base：

```bash
for n in 101 102 103 104; do gh pr view $n --json number,baseRefName,headRefName,isDraft --jq '[.number,.baseRefName,.headRefName,.isDraft]|@tsv'; done
```

只有最底下那支的 base 是 `main`。

---

## 串成 GitHub stack

GitHub 的 stack 讓每支 PR 顯示自己在這一串的位置。用官方的 `gh-stack` 擴充套件：

1. 安裝（每台機器一次）：

   ```bash
   gh extension install github/gh-stack
   ```

2. 由下往上給 PR 編號，`--base` 是最底下那支要合進去的分支：

   ```bash
   gh stack link --base main 101 102 103 104
   ```

**參數給 PR 編號，不要給分支名稱。** 給分支名稱時，它會先 push 那條分支；那條分支還沒有 PR 的話，會直接幫它開一支新的。

不要加 `--open`，它會把整串 PR 都標成 ready for review。

完成後每支 PR 的 base 不變，PR 清單頁會顯示位置（例如 `4/4`）。清單頁看不出哪幾支屬於同一串，要篩出來就掛 label。

---

## 用 label 把同一串篩出來

1. 建 label（一串一次）：

   ```bash
   gh label create "stack:per-repo-cap" --color 5319e7 --description "Stacked PRs for the per-repository cap (#101 to #104)"
   ```

2. 掛到每一支：

   ```bash
   for n in 101 102 103 104; do gh pr edit $n --add-label "stack:per-repo-cap"; done
   ```

3. 確認篩得出來：

   ```bash
   gh pr list --search 'is:pr is:open label:stack:per-repo-cap' --json number --jq '.[].number'
   ```

   應該剛好印出這四支。

label 不會跟著 stack 自動更新，之後加新的 PR 要自己再掛。

---

## 由下往上合併

功能 PR 合進 `main` 用 squash，所以下面那支合併之後，上面那支的分支裡還留著下面那支的原始 commit，要重新疊到 `main` 上：

1. 合併之前，先記下最底下那支（#101）分支目前的 SHA。分支一被刪掉（手動刪，或 GitHub 的 delete branch on merge），就拿不到了：

   ```bash
   git fetch origin
   OLD_BASE=$(git rev-parse origin/docs/per-repo-cap-prd)
   ```

2. 合併 #101。

3. 先把 #102 的 base 改成 `main`（GitHub 可能已經自動改好，再跑一次無妨），再把它重新疊到 `main` 上：

   ```bash
   gh pr edit 102 --base main
   git fetch origin
   git switch docs/per-repo-cap-spec
   git rebase --onto origin/main "${OLD_BASE}"
   git push --force-with-lease
   ```

   先改 base 再 push，之後跑的 CI 才會以 `main` 為 base。#102 還是 draft 時，這次 push 不跑 CI，要等下一步標成 ready 才跑。

4. #102 還是 draft 就標成 ready，觸發一次完整的 CI；等 `ci-ok` 綠了再合併，往上重複：

   ```bash
   gh pr ready 102
   gh pr checks 102 --watch
   ```

   不要重跑 draft 時期留下的 run：重跑沿用當時的 draft 狀態，job 又全部 skipped，看起來像通過。

完成後每一支合併時的 diff 只有自己的改動。沒有做第 3 步的 rebase 就直接把 base 改成 `main`，PR 會顯示一堆已經合進去的改動，squash 時還可能衝突。

這一節是一般的 git 與 gh 操作，沒有在用 `gh-stack` 串起來的 stack 上逐步驗證過；`gh-stack` 本身若有 rebase 指令，以它的說明為準（未驗證）。
