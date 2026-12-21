[English](./development.md) | **繁體中文**

# 開發流程

給要改這個 repo 的程式、設定或文件的人：怎麼準備環境、哪種變更走哪條路、commit 前要跑什麼、commit 與 PR 怎麼寫。發版見 [`release.zh-TW.md`](./release.zh-TW.md)，一個功能拆成幾支 PR 見 [`stacked-prs.zh-TW.md`](./stacked-prs.zh-TW.md)，寫文件見 [`documentation.zh-TW.md`](./documentation.zh-TW.md)。

## 準備環境

1. 檢查工具：

   ```bash
   make doctor
   ```

   每個工具會標 `[ok]` 或 `[missing]`，缺的會印出安裝指令，不會自己裝。開發要 git、uv、helm、shellcheck、Go、Node.js（rulesync 用 `npx` 跑）、docker 與 buildx。docker 的 daemon 要在跑，不然 Alloy 的驗證測試會失敗。打包與部署另外要 skopeo、python3、OrbStack（`local` 環境用）。Ansible 由 `uvx` 跑 `Makefile` 釘住的版本，不用自己裝。

2. 裝依賴並啟用 pre-commit hook：

   ```bash
   make install
   ```

   這會跑 `uv sync --locked`，並把 `core.hooksPath` 設成 `.githooks/`。之後每個動到文件的 commit 都會跑文件治理與雙語檢查。

3. `make help` 列出所有 target。

## 依變更類型走不同的路

| 變更 | 怎麼走 |
|---|---|
| 新功能，或使用者看得到的行為改變 | PRD → spec → 實作 → 對齊 spec，見下面 |
| 修 bug | 先寫出會失敗的測試或最小重現，再修。spec 寫錯就在同一個變更裡一起改 |
| 重構 | 外部行為不變。先確認既有測試涵蓋要動的地方，不夠就先補測試再動 |
| 只改文件 | 照 [`documentation.zh-TW.md`](./documentation.zh-TW.md)，不需要 PRD |

bug 是指行為跟 [`docs/spec/`](../spec/) 寫的不一樣。spec 沒寫到的行為算功能需求。

### 新功能：PRD、spec、實作、對齊 spec

1. `create-prd`：把需求寫進 [`docs/prd/`](../prd/)，狀態是 `draft`。提出者確認後改成 `confirmed`。
2. `prd-to-spec`：把確認過的行為寫進 [`docs/spec/`](../spec/)，一個功能領域一份。還沒做的行為掛 `` `[planned: YYYY-MM-DD-slug]` `` 標籤。
3. 實作、測試、驗證。
4. `align-spec`：核對實作與 spec，拔掉做完的標籤。兩邊不符時以實作為準，改 spec。PRD 改成 `implemented`，用 `git mv` 移進 `docs/prd/__ARCHIVED__/`。

程式碼字體的名稱是 `.rulesync/skills/` 底下給 agent 用的 skill。不用 agent 的話，照 [`docs/prd/README.zh-TW.md`](../prd/README.zh-TW.md) 與 [`docs/spec/README.zh-TW.md`](../spec/README.zh-TW.md) 做。難以反悔、當時有真正替代方案的決定，另外寫一份 ADR，見 [`docs/adr/README.zh-TW.md`](../adr/README.zh-TW.md)。

### 測試驗不到的變更

單元測試會 mock 掉 GitHub API 與叢集，所以權限、NetworkPolicy、冷啟動、GitHub 的實際行為，只有真的部署才看得到。改動牽涉這些時，部署到 `local`（Mac 上 OrbStack 的機器）打一次真實請求，才算做完。

**用自己的 CLI 登入手動驗證，可能通過了、服務卻會失敗。** 你的帳號通常是管理員，listener 與對帳 job 各用自己的 PAT。CLI 過了只證明設定對，不證明服務有權限這樣呼叫。

外部貢獻者沒有共用池可以測。要實機驗證的項目列在 PR 的 Deployment notes，由維護者在 `local` 補驗。

## 跑檢查

每次 commit 前在 repo 根目錄跑：

```bash
make check
```

它會跑 `format-check`（ruff 的 lint 與格式）、`test`（pytest）、`hygiene-check`（追蹤中的檔案有沒有 key 與憑證）、`shellcheck`、`go-check`（`ci-scheduler/` 的 gofmt、go vet、go test）、`rulesync-check`、`docs-check`、`ansible-check`。最後沒有任何失敗就算通過。ruff 能自己修的，用 `make format` 修。

要拿整條分支檢查文件，而不是只看工作區，就帶上 base：`make docs-check DOCS_BASE=origin/main`。CI 也是這樣做，帶的是 PR 的 base。

CI（[`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)）跑同一套檢查，一律在 GitHub-hosted 的 `ubuntu-latest`，不上共用池：fork 來的 PR 也會觸發它，而且共用池壞掉時，這個 repo 的 CI 還要能跑。

- PR 上只跑它動到的路徑對應的 job；`test` 與 `hygiene` 一定會跑。push 到 `main` 時全部重跑。
- draft PR 不跑任何 job。標成 ready for review 會觸發一次完整的 CI。
- 唯一的必要檢查是 `ci-ok`，它彙整其他 job 的結果。

第二個 workflow [`.github/workflows/compatibility.yml`](../../.github/workflows/compatibility.yml) 會真的部署。改動 role、inventory、映像、`ci-scheduler/`、scripts、playbook、`Makefile` 或 `ansible.cfg` 的 PR，以及 push 到 `main` 時會跑：

- `linux`（約 10 分鐘）：GitHub-hosted 的 `ubuntu-24.04` runner 從零把 k3s 與觀測元件部署到自己身上（`inventories/ci/`），再部署一次，第二次不是 `changed=0` 就失敗；確認 `monitoring` 的每個 Pod 都 `Ready` 而且是 `Guaranteed`；不給 PAT 對共用池跑 dry-run。job 摘要會記下核心、AppArmor、cgroup、CPU、記憶體與可用磁碟。
- `macos`（約 4 分鐘）：照沒裝 docker 的 Mac 那樣跑 `make test`，再跑 `make ansible-check`。

它不用任何 secret，也不會在 GitHub 上註冊任何東西。它還不是必要的 check；合併改到 role 的 PR 前，先看它的結果。

本機還是要跑 `make check`。CI 只跑你動到的部分，而且是以最後一次 push 當時的 base 跑，所以兩支各自綠的 PR 合在一起，`main` 還是可能壞。合併後看一次 `main` 的 CI。

## 分支與合併

- 只有 `main` 一條長命分支。沒有 `dev` 分支，也沒有 release PR。
- 功能分支從 `main` 開，用 commit 的 type 命名，例如 `feat/…`、`fix/…`、`docs/…`。PR 回 `main`，用 **squash merge** 合併。
- 不要直接 push 到 `main`。
- 發版是在 `main` 上打 tag，見 [`release.zh-TW.md`](./release.zh-TW.md)。
- 一個功能拆成幾支 PR 時用 stacked PR，每一支的 base 是下面那支的分支，見 [`stacked-prs.zh-TW.md`](./stacked-prs.zh-TW.md)。

長命分支合併前，先把 `main` 合進來，再檢查 git 不會報衝突的東西，因為兩邊改的是不同檔案，或同一張表的不同列：

| 東西 | 會怎樣 | 怎麼查 |
|---|---|---|
| ADR 編號 | 兩邊各新增同一個編號的 ADR | `ls docs/adr`，對一次最大編號 |
| 索引表（`.rulesync/rules/overview.md` 的文件地圖、各 `README.md` 的表） | 一邊加的列被另一邊的版本蓋掉 | 合併後用 `grep -c` 數列數，跟兩邊相加比 |

## 寫 commit

commit 用精簡版的 [Conventional Commits](https://www.conventionalcommits.org/)：

```text
<type>(<scope>): <subject>

<body>
```

| type | 什麼時候用 |
|---|---|
| `feat` | 新功能、新的可觀察行為 |
| `fix` | 修 bug |
| `docs` | 只改文件 |
| `refactor` | 外部行為不變的程式修改 |
| `test` | 只改測試 |
| `perf` | 效能改善，行為不變 |
| `ci` | CI 設定與 workflow |
| `chore` | 建置、工具、依賴與其他雜項 |
| `style` | 只改格式，不影響邏輯 |

- **scope** 是受影響的模組或文件類別，例如 `runner`、`reconcile`、`spec`、`ci`。範圍橫跨整個 repo 時省略。
- **subject** 用英文、祈使句、小寫開頭、不加句號，50 個字元以內。
- **body** 選填，寫**為什麼**：原因、取捨、依據的決定。不要把 subject 換句話再講一次。
- 一個 commit 是一個單獨看得懂、完整的變更。
- stage 時列出具體路徑，不要用 `git add -A` 或 `git add .`：工作區常有不該進版控的檔案。
- 不要用 `--no-verify` 跳過 hook。hook 失敗就修好問題再 commit。

**機密一律不進版控，加密過的也一樣。** repo 是公開的，公開的加密檔可以被離線暴力破解。inventory 的實際值（`hosts.yml`、`host_vars/<主機>.yml`）與 `inventories/<環境>/ci-runner.vault` 都不進 git，只 commit 範例檔。`make hygiene-check` 會掃 key 與憑證，但不是什麼都認得出來。

## 開 PR

- 標題用 commit 的格式：`<type>(<scope>): <subject>`。
- 描述照 [`.github/pull_request_template.md`](../../.github/pull_request_template.md) 的欄位寫：Related、What changed、How verified、Deployment notes。What changed 第一句講這支 PR 做什麼。How verified 只寫實際跑過的指令與結果。checkbox 只勾做過的。
- Deployment notes 寫主機路徑的變動、inventory 新增的必填值、合併後要重跑哪一支 playbook，以及被服務的 repo 會讀的值有沒有變（scale set 名稱、runner Pod 的環境變數、`examples/consumer-workflows/` 的範本）。沒有就寫「None」。
- 回報 CI 結果時看最新那次 push 的，不要看舊的。
- label 與 issue 的連結見 [`issues-and-labels.zh-TW.md`](./issues-and-labels.zh-TW.md)。

## 改 agent 的規則與 skill

給 agent 的指示只有一個來源：`.rulesync/`。`CLAUDE.md`、`AGENTS.md`、`.agents/`、`.claude/`、`.cursor/` 都是從它產生的：

```bash
make rulesync
```

產生的檔案跟來源一起 commit。直接改產生的檔案，下次產生就會被蓋掉，`make rulesync-check` 也會失敗。rulesync 也會刪掉 `.claude/skills/` 裡沒有來源的 skill，個人用的 skill 放 `~/.claude/skills/`。
