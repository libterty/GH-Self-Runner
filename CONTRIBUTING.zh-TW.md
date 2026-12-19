[English](./CONTRIBUTING.md) | **繁體中文**

# 參與貢獻

謝謝你幫忙 GH-Self-Runner。這頁是精簡版，細節在 [`docs/contributing/`](docs/contributing/development.zh-TW.md)。

## 參與的方式

- **問題與想法：** 到 [Discussions](https://github.com/libterty/GH-Self-Runner/discussions) 開討論。還沒成形的問題不要開 issue。
- **bug、功能需求與維護工作：** 用範本開 issue。label 與 issue 怎麼連到 PR，見 [`docs/contributing/issues-and-labels.zh-TW.md`](docs/contributing/issues-and-labels.zh-TW.md)。
- **程式與文件：** 開 PR 到 `main`。比小修正大的變更，先開 issue，做法談好了再動手寫。

## 準備環境

先檢查工具，再裝依賴並啟用 pre-commit hook：

```bash
make doctor    # 每個工具標 [ok] 或 [missing]，不會自己裝
make install   # uv sync --locked，並把 core.hooksPath 設成 .githooks/
```

要哪些工具、為什麼要，見 [`docs/contributing/development.zh-TW.md#準備環境`](docs/contributing/development.zh-TW.md#準備環境)。

## 跑檢查

每次 commit 前在 repo 根目錄跑：

```bash
make check
```

它會跑 ruff、pytest、hygiene-check、shellcheck、`ci-scheduler/` 的 Go 檢查、rulesync-check、docs-check、ansible-check。

CI 在 GitHub-hosted 的 runner 上跑同一套檢查，但 PR 上只跑你動到的路徑對應的 job（`test` 與 `hygiene` 一定會跑）。draft PR 什麼都不跑，標成 ready for review 才會跑。所以本機還是要跑 `make check`。細節見 [`docs/contributing/development.zh-TW.md#跑檢查`](docs/contributing/development.zh-TW.md#跑檢查)。

## 分支與 commit

- 只有 `main` 一條分支。功能分支從 `main` 開，PR 回 `main`，用 squash merge 合併。
- commit 與 PR 標題用 Conventional Commits，英文、祈使句：`<type>(<scope>): <subject>`。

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

scope、subject、body 的規則見 [`docs/contributing/development.zh-TW.md#寫-commit`](docs/contributing/development.zh-TW.md#寫-commit)。

## 文件

英文是正本。每一頁旁邊都有繁體中文翻譯（`*.zh-TW.md`），兩邊在同一支 PR 一起改；只改一邊，`make docs-check` 會失敗。見 [`docs/contributing/documentation.zh-TW.md`](docs/contributing/documentation.zh-TW.md)。

## 新功能

新功能或可觀察行為的改變，走 PRD → spec → 實作 → 對齊 spec。難以反悔、當時有真正替代方案的決定，另外寫一份 ADR。修 bug、重構、只改文件走比較短的路。見 [`docs/contributing/development.zh-TW.md#依變更類型走不同的路`](docs/contributing/development.zh-TW.md#依變更類型走不同的路)。

## 在實機上測試

單元測試會 mock 掉 GitHub API 與叢集，所以權限、NetworkPolicy、冷啟動只有真的部署才看得到。外部貢獻者沒有共用池可以測。要實機驗證的項目列在 PR 的 Deployment notes，由維護者在 `local` 補驗。

## PR

- 照 [PR 範本](.github/pull_request_template.md) 填：Related、What changed、How verified、Deployment notes。
- How verified 只寫實際跑過的指令與結果，checkbox 只勾做過的。
- 機密一律不進版控，加密過的也一樣。
- 一支 PR 只做一件事。一個功能拆成幾支 PR 時，照 [`docs/contributing/stacked-prs.zh-TW.md`](docs/contributing/stacked-prs.zh-TW.md)。

## 資安

漏洞不要在公開的 issue、PR 或討論裡回報，照 [`SECURITY.md`](SECURITY.md) 做。

## 給 agent 的指示

`AGENTS.md`、`CLAUDE.md`，以及 `.agents/`、`.claude/`、`.cursor/` 底下的檔案，都是從 `.rulesync/` 產生的。改來源再跑 `make rulesync`，不要直接改產生的檔案。

## 行為準則

所有參與的人都要遵守 [Code of Conduct](CODE_OF_CONDUCT.md)。
