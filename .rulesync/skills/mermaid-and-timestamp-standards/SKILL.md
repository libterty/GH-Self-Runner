---
name: mermaid-and-timestamp-standards
description: >-
  管兩件互不相干的事。一是時戳格式：在 API 回應、匯出檔、報表、log 欄位裡寫時間，或用 Python 產生時間時套用，
  使用者說「時間格式」「時區差了幾小時」時用。二是 Mermaid 語法：在 Markdown 的 mermaid 區塊或 *.mmd 檔畫圖時套用，
  避免在 GitHub、IDE 預覽與 mermaid-cli 之間解析失敗，使用者說「畫流程圖」「畫架構圖」「Mermaid 渲染不出來」時用。
  不適用於資料庫的時間欄位與按日統計（「按日統計對不上」用 database-design-management）、要貼進簡報的圖（用 slide-svg）。
---

# 時戳與 Mermaid 圖的寫法

時戳與 Mermaid 是兩件獨立的事，只做其中一件時只讀那一節。

## 時戳

### 格式

- 對外的時戳（API 回應、匯出檔、給人讀的 log 欄位）用 RFC 3339，也就是 ISO 8601 的子集，**一定帶時區位移**。
  - 可以：`2025-12-19T18:00:06+08:00`、`2025-12-19T10:00:06Z`
  - 不可以：`2025-12-19T18:00:06`（沒有時區，讀的人只能猜）、`2025-12-19T18:00:06+0800`（位移沒有冒號：ISO 8601 的基本格式允許，RFC 3339 不允許，有些解析器會拒收）
- **一個專案只選一種寫法**：全部 UTC（`Z`），或全部用同一個當地時區的位移。選哪一種寫進 `docs/spec/`，整個 API 不混用。混用時，同一個時刻在兩個欄位裡看起來差了幾小時，前端比對與排序會出錯。
- 小數秒的位數也統一（例如一律到秒），不要有的欄位帶毫秒、有的不帶。

### Python 裡怎麼產生

- 一律用帶時區的 datetime：`datetime.now(UTC)`，或 `datetime.now(ZoneInfo(...))` 帶業務所在的時區（例如 `ZoneInfo("Asia/Taipei")`），輸出用 `.isoformat(timespec="seconds")`。注意 UTC 印出來是 `+00:00` 不是 `Z`，兩者同義；專案選了 `Z` 就要在序列化那一層統一換掉，不要兩種字樣並存。
- 不用 `datetime.now()`（沒有時區）與 `datetime.utcnow()`（Python 3.12 起 deprecated，回傳的也是沒有時區的物件）。沒有時區的 datetime 跟有時區的比大小會丟 `TypeError`，`isoformat()` 印出來也不帶位移。

### 按日期分組前先換時區

在資料庫按日統計，或把日期跟時刻並列給人看時，先換成業務所在的時區再取日期，不要直接用 `created_at::date`。寫法與原因見 `database-design-management`〈時間〉。

## Mermaid

### 會讓圖解析失敗的寫法

1. **標籤有括號等特殊字元時，整段用雙引號包起來**：`A["伺服器 (開發環境)"]`。沒有引號的 `A[伺服器 (開發環境)]` 會解析失敗，因為 `(` 是形狀語法的一部分。子圖標題也一樣：`subgraph prod ["正式環境 (主)"]`。
2. **節點不要用全小寫的 `end`**：`start --> end` 會解析失敗，`end` 是子圖的結束關鍵字。寫成 `End`、`END` 或換個字。
3. **連線後面的節點名稱不要以小寫 `o` 或 `x` 開頭**：`dev---ops` 不會報錯，但會被讀成圓頭連線接到一個叫 `ps` 的節點。在前面加空白（`dev--- ops`）或改大寫（`dev---Ops`）。
4. **不用新版才有的語法**，例如 v11.3 起的 `A@{ shape: cyl }` 節點形狀。GitHub、IDE 預覽、mermaid-cli 的版本各不相同，新語法在舊版上整張圖解析失敗。

### 寫法慣例（不會壞，但整個 repo 統一）

1. **一行只寫一個節點宣告或一條連線。** Mermaid 允許 `A --> B --> C` 串接，但分行寫，diff 一行對一個關係，review 時看得出改了哪一條。
2. **標籤內換行用 `<br>`**，不在標籤裡直接換行，也不混用 `<br/>`。
3. **樣式集中在圖的最後**：用 `classDef` 定義，`class A,B Node_DB` 指派；不用 `A:::Node_DB` 寫在節點後面。要換顏色只改一個地方。
4. **class 名稱帶前綴**：節點用 `Node_*`（`Node_DB`、`Node_Service`），子圖用 `Subgraph_*`。
5. **用顏色或形狀表示意思時，放一個圖例子圖**，id 以 `L_` 開頭，只列這張圖實際用到的樣式。沒有圖例，讀者只能猜每種顏色代表什麼。

```mermaid
flowchart LR
  API["API 服務 (FastAPI)"]
  DB[(PostgreSQL)]
  Worker[背景工作]
  API --> DB
  Worker --> DB
  subgraph L_LEGEND [圖例]
    L_SVC[服務]
    L_DB[(資料庫)]
  end
  classDef Node_Service fill:#EEF2F7,stroke:#2E4A6B
  classDef Node_DB fill:#F1F2F6,stroke:#5B6787
  class API,Worker,L_SVC Node_Service
  class DB,L_DB Node_DB
```
