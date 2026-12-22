[English](./README.md) | **繁體中文**

# PRD（需求文件）

PRD 記錄**一次變更要做什麼、不做什麼、怎樣算做完**。它是一份需求提案，不描述系統現況：現況在 [`../spec/`](../spec/README.zh-TW.md)，決策理由在 [`../adr/`](../adr/README.zh-TW.md)。

PRD 只用英文寫，沒有 `.zh-TW.md` 翻譯。只有這份 README 與 [playbook](./playbook.zh-TW.md) 有繁體中文頁。

PRD 定案（`confirmed`）之後不再改需求內容，需求變了就開一份新的 PRD。定案後只能改兩樣東西：frontmatter 的 status，以及 `align-spec` 收尾時註明哪些已完成、哪些還沒做。

## 建檔

- 用 `create-prd` skill 建立，或複製 [`_template.md`](./_template.md)（只有英文）。提問清單與邊界審查見 [`playbook.zh-TW.md`](./playbook.zh-TW.md)。
- 檔名 `YYYY-MM-DD-<kebab-case>.md`，日期是建檔日。**檔名是主鍵，建立後不能改名也不能刪除**：spec、ADR、其他 PRD 都用檔名指向它，改了不會報錯，只會留下死連結。寫錯要作廢就把 status 改成 `withdrawn`。
- 送出前跑 `bash scripts/docs-governance-prd.sh validate <檔案>`。

## 狀態

status 寫在 frontmatter，只有五種值（英文原樣，不翻譯）：

| status | 意思 | 檔案在哪 |
|---|---|---|
| `draft` | 草稿，還在釐清需求 | 根目錄 |
| `confirmed` | 已確認，需求提出者已定案，可以跑 `prd-to-spec` 把行為寫進 spec | 根目錄 |
| `partially-implemented` | 部分已實作，一部分上線、其餘的 spec 段落仍掛著施工標籤 | 根目錄 |
| `implemented` | 已實作，全部 merge，驗收條件都驗過（包在功能開關後面的，在開關打開的環境驗過即可），`align-spec` 收尾時標記 | 同一次異動搬進 `__ARCHIVED__/` |
| `withdrawn` | 已廢止，實作前就被取代或取消；在文件頂端寫明被哪份取代 | 不會再有人動它時搬進 `__ARCHIVED__/` |

根目錄只放還沒結案的 PRD，所以根目錄的檔案清單就是待辦清單。

## 搬進 `__ARCHIVED__/` 要順手做的事

封存用 `git mv docs/prd/<名>.md docs/prd/__ARCHIVED__/<名>.md`，**檔名要一模一樣**。檔名鎖只放行「原檔名多一層 `__ARCHIVED__/`」這一種搬法，順手改名或搬到更深的目錄會被擋下。

搬一層之後，所有用路徑指向它的地方都要改：

| 引用來源 | 舊 | 新 |
|---|---|---|
| `docs/` 底下其他目錄（`spec/`、`adr/`、`operations/`…） | `../prd/<名>.md` | `../prd/__ARCHIVED__/<名>.md` |
| `docs/prd/` 根目錄的其他 PRD | `./<名>.md` | `./__ARCHIVED__/<名>.md` |
| 程式碼註解、測試、腳本（從 repo 根算） | `docs/prd/<名>.md` | `docs/prd/__ARCHIVED__/<名>.md` |
| 被搬的那份，指向 `docs/` 其他目錄 | `../spec/…` | `../../spec/…` |
| 被搬的那份，指向仍在根目錄的 PRD | `./<名>.md` | `../<名>.md` |
| 被搬的那份，指向已封存的 PRD | `./__ARCHIVED__/<名>.md` | `./<名>.md` |
| 其他已封存的 PRD，指向被搬的這份 | `../<名>.md` | `./<名>.md` |

改完用 `grep -rn "<名>" . --exclude-dir=.git` 確認只剩新路徑。**漏改的相對連結不會讓任何檢查失敗**，要等有人點下去才發現是死連結。

## 需求看板

由 `scripts/docs-governance-prd.sh` 依每份 PRD 的 status 產生，不要手改。只掃根目錄。

<!-- BEGIN_PRD_DASHBOARD -->
### confirmed
| 日期 | 標題 | 檔案 |
|---|---|---|
| 2026-12-22 | Ship an AppArmor profile for runner Pods on hosts that have AppArmor | [`2026-12-22-apparmor-profile-for-runner-pods.md`](./2026-12-22-apparmor-profile-for-runner-pods.md) |

<!-- END_PRD_DASHBOARD -->

## 自動化治理

`scripts/docs-governance-prd.sh` 由兩個地方呼叫：

| 時機 | 做什麼 |
|---|---|
| commit 時（`.githooks/pre-commit`，`make install` 會啟用） | 檔名鎖、清掉範本的 `<!-- -->` 註解、驗證格式、重產看板並加進這次 commit |
| CI（`make docs-check`） | 檔名鎖（對 PR 的 base 比）、驗證根目錄每份 PRD、只准英文、看板是否最新；不改檔 |

格式驗證檢查：五個必填區塊（Background and goals、Non-goals、Requirements、Scope of change、Acceptance criteria）有內容、有 Given-When-Then 決策表、status 合法、驗收條件是 checkbox、沒有殘留的 `TODO:` 佔位文字、檔名格式正確。
