[English](./release.md) | **繁體中文**

# 發版：在 main 打 tag

適用對象：負責發版的維護者，需要會用 `git` 與 `gh`。

什麼時候看：`main` 累積了一批要發的變更，要打 tag；或發錯版號；或要查某個改動從哪一版開始。

**發版不會動到任何主機。** tag 只標記哪個 commit 是哪一版，不會觸發任何部署。部署主機的步驟在 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md)。

整體流程：

| 步驟 | 做什麼 | 細節 |
|---|---|---|
| 1 | 確認 `main` 的 CI 是綠的，本機的 `main` 跑過 `make check` | [發版前檢查](#發版前檢查)第 1、2 步 |
| 2 | 列出這次要發的變更，寫成 release 說明 | [發版前檢查](#發版前檢查)第 3、4 步 |
| 3 | 試算版號，再帶著試算時的 SHA 正式打 tag，並在 `release` environment 核准 | [打 tag](#打-tag) |

發錯版號見[發錯版號](#發錯版號)；查某個改動從哪一版開始見[查某個改動從哪一版開始](#查某個改動從哪一版開始)。

---

## 分支與合併方式

只有 `main` 一條長命分支，沒有 `dev`，也沒有 release PR。

| 分支 | 用途 | 合進來的方式 |
|---|---|---|
| 功能分支（`feat/…`、`fix/…`、`docs/…`） | 一個變更一支 | PR 回 `main`，**squash merge** |
| `main` | 下一版與每個已發的版本 | 只接受功能分支的 PR，不直接 push |

發版就是在 `main` 的某個 commit 上打 tag。`release.yml` 一律 checkout `main`，把 tag 打在 `check` job 執行當下 `main` 的 HEAD。

---

## 發版前檢查

1. 確認 `main` 最新一次 push 的 CI 是綠的：

   ```bash
   gh run list --branch main --workflow ci.yml --limit 3
   ```

   最上面那一筆要是 `completed` 與 `success`。PR 上的 CI 是在比較舊的 base 上跑的，合併後的結果只有 push 到 `main` 那次的 CI 驗過。

2. 在本機的 `main` 上再跑一次 `make check`：

   ```bash
   git fetch origin
   git switch main
   git pull --ff-only origin main
   make check
   ```

   最後沒有任何失敗才往下。CI 跑的是同一套檢查，這一步是確認你本機看到的就是要發的內容。

3. 列出這次要發的變更：

   ```bash
   git log --oneline "$(gh release view --json tagName --jq .tagName)"..origin/main
   ```

   還沒發過任何版時改用 `git log --oneline origin/main`。

4. 用 `change-summary` skill 寫成一個變更一句話的清單，Release 建好之後貼進去。「需要注意」要逐項寫，沒有就寫「這次沒有」：
   - 主機路徑的變動，例如 `/var/lib/gh-self-runner` 底下的目錄。
   - inventory 新增的必填值：`hosts.yml` 與 `host_vars` 要補哪些欄位。
   - 被服務的 repo 會讀的值有沒有變：scale set 名稱、runner Pod 的環境變數、`examples/consumer-workflows/` 的範本。
   - 部署時要重跑哪一支 playbook（`bundle.yml`、`deploy_k3s.yml`、`deploy_observability.yml`、`deploy_runner.yml`，或全部用 `site.yml`）。

---

## 打 tag

1. 先試算一次版號：

   ```bash
   gh workflow run release.yml --ref main -f version=vX.Y.Z -f dry_run=true
   sleep 5
   gh run list --workflow release.yml --limit 3
   ```

   從清單挑**剛剛建立的那一筆**（看建立時間），用它的 ID 跑 `gh run watch <run id>`。直接拿最新一筆可能盯到上一次的 run。job summary 會列出 tag 要指向的 commit、上一個 release，以及這次納入的 commit。

2. 確認無誤後正式建立，把試算時看到的 commit SHA 帶進去：

   ```bash
   gh workflow run release.yml --ref main -f version=vX.Y.Z -f expected_sha=<試算時的 SHA>
   ```

   試算之後有人合併進 `main` 的話，`main` 的 HEAD 對不上，workflow 會直接失敗，tag 不會打在沒人看過的 commit 上。

3. 核准這次 run。`check` job 先跑，寫出跟試算一樣的 summary。負責建立 tag 與 Release 的 `publish` job 用的是 `release` environment（required reviewer 是 `libterty`），所以會停在 **Waiting for review**。到 Actions 頁面打開這次 run（`gh run view <run id> --web`），看過 `check` 的 summary 後，按 **Review deployments**，勾 `release`，再按 **Approve and deploy**。要中止就按 **Reject**，什麼都不會建立。

   試算（`dry_run=true`）會跳過 `publish`，不需要核准。tag 打在 `check` 解析出來的 SHA；等待核准期間就算有人合併進 `main`，`publish` 也只會發出警告。等待核准時這次 run 佔著 `release` 這個 concurrency group：之後的 dispatch（試算也一樣）都會排在它後面，而且排隊中的只會留最新的一筆。

   注意：核准是靠 repo 的設定，不是 workflow 本身。`release` environment 不存在的話，GitHub 會在第一次使用時自動建立一個沒有任何保護規則的 environment，`publish` 就會不經核准直接執行。這個 environment 要把 `libterty` 設成 required reviewer、關閉「Prevent self-review」（發起 run 和核准的都是同一位 maintainer），並且只允許從 `main` 分支部署。用 `gh api repos/libterty/GH-Self-Runner/environments/release` 檢查。

完成後 `gh release view vX.Y.Z` 會顯示 tag、指向的 commit 與自動產生的 release notes。把[發版前檢查](#發版前檢查)第 4 步寫好的清單用 `gh release edit vX.Y.Z --notes-file <檔案>` 換上去，或在網頁上編輯。

版號格式是 `v<major>.<minor>.<patch>`，可以加 `-rc.1` 這類 prerelease 後綴；帶後綴的會標成 prerelease，不會蓋掉 Latest。版號由人決定，workflow 不會從 commit 推算。

要部署這一版，照 [`../operations/deploy.zh-TW.md`](../operations/deploy.zh-TW.md#合併後重新部署)；部署是另一個動作，要另外取得同意。

---

## 發錯版號

workflow 拒絕覆蓋已存在的 tag。真的要重發同一個版號：

1. 刪掉 Release 與 tag：

   ```bash
   gh release delete vX.Y.Z --cleanup-tag --yes
   ```

2. 重跑[打 tag](#打-tag)。

**已經有人 fetch 過的 tag，刪掉之後還留在他們的本機。** 版號發出去超過幾分鐘，改發下一個 patch 版號比較安全。

---

## 查某個改動從哪一版開始

功能分支一律 squash 進 `main`，每個改動在 `main` 上只有一個 commit，所以先找到那個 commit，再看哪些 tag 包含它：

```bash
git log --oneline origin/main -- <檔案路徑>
git tag --contains <commit> --sort=version:refname
```

第一個列出來的 tag 就是開始包含這個改動的版本。要確認的是程式內容而不是 commit，就逐版看檔案：

```bash
for t in $(git tag --sort=version:refname); do
  printf '%s ' "${t}"; git show "${t}:<檔案路徑>" 2>/dev/null | grep -c '<關鍵字>'
done
```

數字從 0 變成非 0 的那個 tag，就是開始包含這段程式的版本。變數與路徑之間一律寫 `"${t}:<路徑>"`：zsh 會把 `$t:p` 這種寫法的 `:p` 當成修飾字。

---

## 規則

| | 規則 |
|---|---|
| 不要 | 直接 push 到 `main` |
| 不要 | 用分支名當 tag 的目標；workflow 會先解析成 commit SHA，試算到打 tag 之間有人合併也移不動它 |
| 不要 | 在 `main` 最新一次 push 的 CI 還沒跑完或是紅的時候發版 |
| 要 | 每次打 tag 前都先取得同意：所有人都看得到。`release` environment 會強制這件事：沒有人核准，`publish` 就不會開始 |
