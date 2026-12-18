# 開 issue 與標 label

給在 `libterty/GH-Self-Runner` 開 issue、整理 issue 的人（含 AI agent）。讀完知道該用哪個範本、每一欄要寫到什麼程度、該掛哪個 label。

## 用哪個範本

開 issue 時有五個範本，空白 issue 已關掉（`.github/ISSUE_TEMPLATE/config.yml`）：

| 範本 | 什麼時候用 | 自動掛的 label |
|---|---|---|
| 功能 | 新功能，通常是一份 PRD 的實作 | `feature` |
| Bug | 實際行為跟 `docs/spec/` 寫的不一樣 | `bug` |
| 效能 | 排隊時間、並行數、記憶體、部署時間；要附量測或寫明是推測 | `performance` |
| 重構 | 外部行為不變的程式重整 | `refactor` |
| 雜項 | 工具、CI、依賴、打包這類不改共用池行為的工作 | `chore` |

- **一個 issue 追一份 PRD。** 一份 PRD 拆成好幾支 PR 時，PR 都連回同一個 issue。
- **spec 沒寫到的行為不算 bug。** 想要它變成別的樣子，開功能需求。
- **重構、雜項不走 PRD**；效能改善會改到被服務的 repo 看得到的行為（例如名額怎麼分、scale set 名稱）時，照功能走 PRD。
- 資安漏洞不要開公開的 issue，用 config 裡的「資安問題」連結私下回報。
- 用 `gh issue create` 開時不會套用範本，內文要自己照範本的欄位寫，label 用 `--label` 加。

## 每一欄寫到什麼程度

- **為什麼要做**（功能範本的第一欄）：寫誰遇到什麼問題、不做會怎樣。只寫解法、不寫問題的 issue，之後沒人判斷得了要不要做、做完算不算解決。
- **對應的 PRD**：連到檔案。PRD 還在分支上時連到分支上的那個檔案，並在內文寫明分支名稱。
- **相依**：跨 repo 的寫成 `<owner>/<repo>#N`（例如被服務的 repo 的 issue），GitHub 才會連起來。
- **完成的條件**：照 PRD〈驗收條件〉，只有部署到主機之後才驗得到的項目要標出來。
- **Bug 的環境與版本**：一定要填。環境是 `local`（Mac 上 OrbStack 的機器）或正式主機；版本是 GH-Self-Runner 的 commit、`ansible --version` 與 `k3s --version` 的第一行。同一個 bug 在不同環境的表現可能不一樣，例如 OrbStack 的核心沒有 AppArmor 與 PSI，正式主機可能有。
- **log**：貼之前先遮掉 key、token、PAT、密碼、主機位址與個人資料。

## 標哪個 label

只用 repo 裡已經有的 label，**不要自己建新的**；真的需要新的，先在 issue 裡提出來，由 repo 的管理者建。`feature`、`performance`、`refactor`、`chore` 不是 GitHub 預設的 label，範本會自動掛它們，所以 repo 一建好就要由管理者先建這四個，不然範本掛不上。

| label | 用在 | 什麼時候掛 |
|---|---|---|
| `feature` | issue、PR | 新功能、一份 PRD 的實作。功能範本會自動掛 |
| `performance` | issue、PR | 效能的問題或改善。效能範本會自動掛 |
| `refactor` | issue、PR | 外部行為不變的程式重整。重構範本會自動掛 |
| `chore` | issue、PR | 工具、CI、依賴、打包這類雜項。雜項範本會自動掛 |
| `bug` | issue、PR | 實際行為跟 spec 不一樣。Bug 範本會自動掛 |
| `documentation` | issue、PR | 只改文件、不改行為（PRD、spec、runbook、guide 的修訂）。手動掛 |
| `question` | issue | 需要有人回答才能往下走的問題，答完就關 |
| `duplicate` | issue | 跟另一個 issue 重複。掛完留言寫是哪一個，再關掉 |
| `wontfix`、`invalid` | issue | 決定不做、或不成立。掛完留言寫原因，再關掉 |
| `help wanted`、`good first issue` | issue | 想找人接手、適合新人的 |

- **一個 issue 至少一個類型 label**：`feature`、`bug`、`performance`、`refactor`、`chore`、`documentation`、`question` 擇一。
- 類型跟 commit 的 type 對得上：`feat` → `feature`、`fix` → `bug`、`perf` → `performance`、`refactor` → `refactor`、`chore`／`ci` → `chore`、`docs` → `documentation`。
- AI agent 開 issue 時照上表自動挑，不用先問；對不上任何一個就不掛，在回報裡說明。
