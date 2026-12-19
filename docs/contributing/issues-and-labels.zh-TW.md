[English](./issues-and-labels.md) | **繁體中文**

# 開 issue 與標 label

給在 `libterty/GH-Self-Runner` 開 issue、整理 issue 的人（含 AI agent）：該用哪個範本、每一欄寫到什麼程度、該掛哪個 label。

## 開 issue 之前

- 問題與還沒成形的想法，到 [Discussions](https://github.com/libterty/GH-Self-Runner/discussions) 提，不要開 issue。
- **資安問題不要開公開的 issue。** 用開 issue 時選單裡的「Report a security vulnerability」連結私下回報，見 [`SECURITY.md`](../../SECURITY.md)。
- 先搜尋既有的 issue。每個範本都會要你確認不是重複的。

## 用哪個範本

空白 issue 在 [`.github/ISSUE_TEMPLATE/config.yml`](../../.github/ISSUE_TEMPLATE/config.yml) 關掉了。範本有三個：

| 範本 | 什麼時候用 | 自動掛的 label |
|---|---|---|
| Bug report | 行為跟 [`docs/spec/`](../spec/) 或文件說的不一樣 | `bug` |
| Feature request | 想要新的行為或新的能力 | `feature` |
| Maintenance | 不改使用者看得到的行為：效能、重構、CI、依賴、工具、只改文件、agent 規則 | `maintenance` |

- **spec 沒寫到的行為不算 bug。** 想要它變成別的樣子，開 feature request。
- 效能改善會改到被服務的 repo 看得到的東西（例如名額怎麼分、scale set 名稱）時，算功能，要走 PRD。
- **一個 issue 追一份 PRD。** 一份 PRD 拆成好幾支 PR 時，PR 都連回同一個 issue。
- 用 `gh issue create` 開時不會套用範本，內文要自己照範本的欄位寫，label 用 `--label` 加。

## 每一欄寫到什麼程度

**Bug report**

- **What happened** 與 **Expected behavior**：spec 有寫到的，連到那一節，例如 `docs/spec/ci-runner.md#per-repository-cap`。
- **Steps to reproduce**：編號的步驟。重現不了就寫多久發生一次、當時在做什麼。
- **Environment** 與 **Versions** 一定要填。環境是 `local`（Mac 上 OrbStack 的機器）、正式主機或其他；版本是 GH-Self-Runner 的 commit，以及 `ansible --version` 與 `k3s --version` 的第一行。同一個 bug 換個環境表現可能不一樣：OrbStack 的核心沒有 AppArmor 也沒有 PSI，正式主機可能兩個都有。
- **Command you ran**：完整的指令與參數，例如 `make deploy-site ENV=local ANSIBLE_ARGS=-v`。
- **Error messages and logs**：貼之前先遮掉 key、token、PAT、密碼、主機位址，以及 email 這類個人資料。範本會要你勾選確認。

**Feature request**

- **Problem**：誰遇到什麼問題、不做會怎樣。只寫解法的 issue，之後沒人判斷得了值不值得做、做完算不算解決。
- **Proposal**：想要的行為；容易跟這件事混淆的，寫明不在範圍內。
- **Additional context**：其他 repo 的 issue 寫成 `<owner>/<repo>#N`，GitHub 才會連起來。
- **PRD (maintainers)**：連到 `docs/prd/` 底下的 PRD。PRD 還在分支上時，連到分支上的那個檔案，並在內文寫明分支名稱。

**Maintenance**

- **Why**：什麼東西難改、慢、容易出錯或快到期。效能的話，附上目前的數字與量測方法，或寫明是估計。
- **Scope**：會改什麼，明確不改什麼。
- **Done when**：怎麼判斷做完了。重構的話，寫出鎖住現有行為的是哪些測試。

## 標哪個 label

只用 repo 裡已經有的 label，**不要自己建新的**。真的需要，先在 issue 裡提出來，由維護者建。

| label | 用在 | 什麼時候掛 |
|---|---|---|
| `bug` | issue、PR | 行為跟 spec 不一樣。Bug report 範本會自動掛 |
| `feature` | issue、PR | 新的行為，或一份 PRD 的實作。Feature request 範本會自動掛 |
| `maintenance` | issue、PR | 不改可觀察行為的工作。Maintenance 範本會自動掛 |
| `documentation` | issue、PR | 只改文件、不改行為。手動掛 |
| `dependencies` | PR | 依賴更新。dependabot 會跟下面三個之一一起掛 |
| `go`、`python`、`github-actions` | PR | 依賴更新動到哪個生態系（`ci-scheduler/` 的 Go module、uv 的 lock 檔、workflow 的 action） |
| `question` | issue | 需要有人回答才能往下走。答完就關 |
| `duplicate` | issue | 跟另一個 issue 重複。留言寫是哪一個，再關掉 |
| `wontfix`、`invalid` | issue | 決定不做，或不成立。留言寫原因，再關掉 |
| `help wanted`、`good first issue` | issue | 想找人接手，或適合新人 |
| `stack:<name>` | PR | 同一串 stack 的每支 PR。一串建一次，見 [`stacked-prs.zh-TW.md`](./stacked-prs.zh-TW.md) |

- **每個 issue 至少一個類型 label**：從 `bug`、`feature`、`maintenance`、`documentation`、`question` 裡挑。
- 類型 label 跟變更的 commit type 對應：

  | commit type | label |
  |---|---|
  | `feat` | `feature` |
  | `fix` | `bug` |
  | `perf`、`refactor`、`chore`、`ci`、`build`、`test`、`style` | `maintenance` |
  | `docs` | `documentation` |

- AI agent 照這兩張表自己挑，不用先問。對不上任何一個就不掛，在回報裡說明。
