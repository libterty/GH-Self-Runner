---
name: security-hints
description: >-
  安全工程準則，使用者沒要求 security review 也要套用。觸發：新增或修改 API、webhook、背景工作；認證、授權、多租戶隔離；
  資料庫與儲存的查詢；檔案上傳、URL 抓取、shell 指令、反序列化、HTML 輸出；token、密碼、secret、加密；
  金額、額度、庫存、核准這類業務邏輯；新增依賴、CI/CD、容器與雲端權限；LLM 輸出與 agent 工具。
  純文字、註解、純樣式的修改只做快速確認。
  不適用於：log 怎麼寫、欄位怎麼取（logging-standards，這份只管哪些東西不能進 log、哪些事件要稽核）；
  要不要加某個依賴（software-engineering-principles）；prompt、工具說明與評測（llm-agent-development）。
---

# 安全工程準則

目標是讓危險的寫法難寫、難合併、難部署（safe by construction），不必靠每個人每次都記得做對。安全在整體優先順序裡排在正確性之後、其他之前（`software-engineering-principles`〈衝突時的優先順序〉）；要例外，需求方得明確接受風險，並記下補償控制。

## 套用範圍

- **完整套用**：description 列的情境都是。不確定這次改動有沒有跨過信任邊界時，當成有跨過。
- **快速確認**：純文字、註解、README、不碰外部輸入或敏感資料的純計算、不改 DOM 注入／URL／儲存／認證的純樣式調整。只確認沒有新增攻擊面；一旦發現改到信任邊界、權限、資料流或依賴，升級成完整套用。

## 動手前：找出攻擊面

1. **要保護什麼**：帳號、權限、credential、個資、業務資料、各 tenant 的資料、金額／額度／庫存、程式碼與建置產物、可用性。
2. **信任邊界在哪**：網際網路 → API、瀏覽器 → 後端、服務 → 服務、使用者 → 資料庫、CI → 雲端、LLM 輸出 → 指令／資料庫／API、agent → 工具。
3. **哪些輸入不可信**：驗證之前全部不可信。HTTP header／body／query／path、cookie、還沒驗完簽章的 JWT claim、資料庫裡曾由使用者提供的資料、佇列與 webhook payload、檔名／檔案內容／MIME type、外部 API 回應、redirect 目標、部署流程或使用者控制得到的環境變數、LLM 輸出、RAG 檢索內容、工具回應、PR metadata 與分支名稱。
4. **哪些是特權操作**：改權限、寫正式資料、執行指令、刪資料、跨 tenant 存取、讀 secret、對外發請求、部署產物。每一個都要有清楚的授權邊界。
5. **新的攻擊面要做輕量 threat model**：新的對外 API、認證流程、管理功能、金流／額度流程、檔案或 URL 處理、第三方整合、tenant 邊界、CI/CD 路徑、agent 工具。至少寫下：要保護什麼、信任邊界、入口、特權操作、濫用情境、控制措施、剩餘風險、怎麼驗證。攻擊者除了匿名使用者，也包括已登入的惡意使用者、被盜的帳號或服務 credential、惡意 tenant、內部人員、被入侵的依賴或 CI runner、被污染的外部內容。

## 實作規則

### 讓工具擋掉整類錯誤

能用框架、型別、lint、policy 或 CI 消除整類問題時，就不要只寫進 checklist 靠人記得。由差到好：不安全的原語 → wrapper → 安全 API → 安全型別 → 框架保證 → 自動化強制。例如：SQL 字串拼接 → 參數化查詢 → query builder；散在各處的 `if role == "admin"` → 集中的授權函式 → policy／middleware；用原始檔名當路徑 → 伺服器產生的 object key；secret 寫在程式碼 → secret manager＋secret scanning。

### 認證與授權

- 認證（你是誰）與授權（你能不能做這件事）分開判斷，每個敏感操作都有自己的授權檢查。
- 用成熟的 identity provider 或框架，不自己做密碼協定、OAuth 流程或 token 格式。JWT 要驗簽章、演算法、issuer、audience、到期時間，不能只 decode 就相信 claim，也不能把 JWT 本身當授權政策。
- 預設拒絕。存取資源至少確認 `subject + action + resource + tenant + context`，不能只確認 resource ID 存在；這是擋 IDOR／BOLA 最關鍵的一步。
- 多租戶：tenant 條件在資料存取層就帶入，不指望上層每次記得檢查。特別查容易漏的路徑：list、search、export、背景工作、cache key、物件儲存路徑、稽核紀錄、管理工具、佇列消費者。

### 輸入、查詢與指令

- 外部輸入在信任邊界就驗完型別、格式、範圍、長度、enum、必填、巢狀深度、集合大小，用 allowlist，不列舉危險字元。
- SQL／NoSQL 用參數化查詢或 ORM 的結構化 API；動態的欄位名、表名、排序欄位用明確的 allowlist 對照。
- 系統指令用參數陣列（`subprocess.run([...])`），不用 `shell=True` 拼字串。不可信的輸入不能當成 template、expression、regex（除非有資源上限）、程式碼、SQL 或 shell 片段，也不能進 `eval` 或動態建立函式。

### 輸出與瀏覽器

- 輸出編碼依 HTML、屬性、URL、JavaScript、CSS 各自的 context 處理，不用一個 escape 函式包辦。優先用框架的 auto-escaping template；`innerHTML` 這類危險 sink 收到不可信資料時重新檢查，真的需要 rich HTML 就用成熟的 sanitizer。
- 用 cookie 做身分的狀態變更請求要有 CSRF 防護，「API 收 JSON」不代表沒有 CSRF 風險。CORS 不設 `*`、不直接反射任意 Origin；CORS 也不是授權控制。

### URL、檔案與反序列化

- 使用者、webhook、LLM 或 RAG 影響得到的 URL 都是 SSRF 的入口。最安全的是不收任意 URL（讓 client 傳 `provider + resource_id`）。一定要收時，檢查 scheme 與 hostname allowlist，擋私有網段、localhost、link-local、雲端 metadata 位址，並處理 DNS rebinding 與 redirect。
- 檔案上傳不能只信檔名、副檔名、MIME type 或前端驗證。限制檔案大小、請求總大小、解壓後大小、巢狀深度與處理時間（擋 zip bomb）；用伺服器產生的 object key 儲存，不用原始檔名當路徑，上傳的檔案不能變成可執行。
- 不對不可信資料做任意物件反序列化（Python 的 `pickle` 就是）。用 JSON 或有 schema 的格式；YAML 用 `yaml.safe_load`；XML 要防 XXE 與 entity expansion；parser 限制輸入大小、深度與時間。

### 加密與 secret

- 不自己設計加密演算法、簽章、密碼雜湊、nonce 或 KDF；用成熟、不容易誤用的 library，加密選 authenticated encryption。token、nonce、重設密碼 token、API key 用密碼學安全的亂數（Python 的 `secrets`），不用一般亂數、時間戳記或流水號。
- 密碼用專門的密碼雜湊演算法儲存。secret（API key、資料庫密碼、OAuth client secret、私鑰、簽章金鑰、webhook secret、雲端 credential）不進 git、Dockerfile 或 image layer、前端 bundle、log、例外訊息、URL query、分析事件、除錯輸出。優先用短效的 workload identity 取代長期固定的 credential；高價值金鑰放 KMS 或 HSM，並能輪替。
- Session credential 等同密碼：cookie 依需求設 `Secure`、`HttpOnly`、`SameSite`；session 要有到期、登出與撤銷，並防 session fixation。

### API 端點

- 每個端點確認：認證、授權、tenant 範圍、輸入驗證、速率與資源上限、敏感輸出、稽核需求、錯誤處理。
- request body 不直接對應到資料模型（mass assignment）。role、owner_id、tenant_id、餘額、狀態、內部旗標這類欄位，用明確的 schema 排除。
- 高成本或會被濫用的操作要限流（請求速率、併發數、payload 大小、分頁大小、查詢複雜度、重試放大）。限流也擋密碼猜測與帳號列舉。

### 業務邏輯

金流、折扣、庫存保留、額度、邀請、轉移擁有權、核准流程、重設密碼、帳號綁定、webhook 處理，要明確寫出 invariant，並檢查：重放、重複送出、race condition、TOCTOU、冪等、狀態轉換能不能被繞過、負數金額、溢位與精度、訊息亂序。授權檢查與資料修改要在同一個 transaction 或用條件式寫入，不在「檢查權限」與「修改資料」之間留下空窗。

### 錯誤、日誌與稽核

- 認證、授權、輸入驗證這類安全控制自己失效時（授權服務不通、policy 載入失敗）一律拒絕（fail-closed）。只有放行的最壞後果是多耗資源時才可以 fail-open，選法與「放行要看得到」的規則見 `design-pattern-selection`〈落地時的形狀〉的 Fail-Open／Fail-Closed 一列。
- 回給 client 的錯誤不帶 stack trace、SQL、檔案路徑、secret、內部 IP 或主機名稱、token 內容。內部 log 保留除錯需要的資訊，但一樣不記 secret 與密碼。
- 要能稽核的事件：登入登出、認證失敗、權限變更、管理操作、secret 或金鑰操作、敏感資料匯出、破壞性操作、授權拒絕（可抽樣）、安全政策變更。稽核紀錄要答得出誰、做了什麼、對哪個資源、何時、從哪裡、結果、correlation ID。
- log 不記密碼、私鑰、完整 token、session cookie、信用卡資料與不必要的個資。不可信輸入寫進 log 前要防 log injection（換行偽造、欄位污染），用結構化 log。log 的寫法照 `logging-standards`。

### 供應鏈與 CI

- 第三方程式碼就是 production code。要不要加、選哪個照 `software-engineering-principles`〈先用成熟方案〉；加進來之後：鎖版本並提交 lock 檔、留意需要安裝腳本或原生 binary 的套件、不用來源不明的 binary 或 image，能跑 dependency scan 與 secret scan 就跑。
- CI runner 是高價值的基礎設施。GitHub Actions：workflow 的 `permissions` 給最小；第三方 action 釘到 commit SHA；fork 來的 PR 拿不到 secret，`pull_request_target` 裡不 checkout 或執行 PR 的程式碼；建置腳本碰不到簽章金鑰；部署不能繞過 review。

### LLM 與 agent

- LLM 輸出永遠是不可信輸入。prompt 裡寫「不要做危險的事」不是授權控制。使用者訊息、上傳檔案、網頁、email、RAG 文件、工具輸出都可能夾帶指令，不能讓它們用自然語言蓋過系統的安全政策；資料與指令分開，高風險決策保留內容來源。
- 每個工具有明確的能力邊界：給 `read_order(order_id)` 這種窄工具，不給 `execute(command)`。轉帳、改權限、破壞性刪除、正式環境部署、讀 secret、對外發訊息、不可逆操作，要由確定性的 policy 或伺服器端授權把關，必要時要人核准，不能只靠模型判斷。
- 限制遞迴深度、重試、工具呼叫次數、花費、token、對外請求數與執行時間，避免無限迴圈與成本放大。agent 的其他開發規則見 `llm-agent-development`。

## 驗證

- 正向測試之外，要有負向測試：未認證、未授權、錯的 tenant、畸形輸入各有對應案例；牽涉多租戶時，要有跨 tenant 存取的測試。
- 確認敏感資料不出現在 log、錯誤訊息與回應裡。
- 安全相關的改動在 diff 裡要好 review：授權變更、安全重構、大量格式調整、行為變更不混在同一個大 diff。
- 改了權限、護欄、WAF 規則、輸入過濾時，驗證照 CLAUDE.md〈驗證信心的層級〉。安全控制另外要送一組應該被擋的輸入，確認真的被擋；權限的完整矩陣是角色 × 動作 × 資源的每個組合。
- scanner 回報 0 個問題不代表安全。授權錯誤、tenant 隔離、流程濫用、race condition、架構層的缺陷，scanner 多半抓不到，要靠人工判斷與 threat model 補上。

## 效能與安全衝突時

不為了降低 CPU 或延遲而：快取授權結果卻沒有正確的失效與範圍、跳過 tenant 條件、改用不安全的反序列化、關掉 TLS 驗證、拿掉邊界檢查又沒有替代、把 secret 放進不受控的共用快取、把不同 tenant 的資料合併到隔離難以維持。

順序是：正確且安全的實作 → 量測 → 找瓶頸 → 優化 → 重驗安全 invariant → benchmark。效能優化之後，要重新確認安全性質沒被破壞。

## 輸出

- **一般實作**：直接照上面的規則寫，不用每次附完整的安全分析。
- **有實質安全影響時**，在輸出結尾附：

  ```markdown
  ## Security
  - Impact: <這次變更的安全影響>
  - Controls: <用了哪些控制>
  - Verification: <做了哪些測試或掃描>
  - Residual risk: <剩餘風險；沒有就寫 None identified>
  ```

- **Review 與發現問題**：依「可利用性 × 影響 × 暴露範圍」分級，不只看漏洞類型的名稱。分級與 `performance-engineering` 共用：
  - `P0`（Critical）：遠端執行程式碼、認證繞過、能取得高價值資料的授權繞過、跨 tenant 任意存取、正式環境 secret 或私鑰外洩、任意檔案讀寫、可觸發的 SQL 或指令注入、能直接植入正式產物的供應鏈路徑。不合併、不部署，先修。
  - `P1`（High）：明顯的權限提升、打得到內部敏感服務的 SSRF、影響高權限使用者的 stored XSS、敏感資料外露、不安全的管理操作。合併前修；例外要有明確的風險接受紀錄。
  - `P2`（Medium）：需要較多前置條件才能利用、缺少安全強化、限流與濫用防護不足、安全日誌不完整。
  - `P3`（Low）：縱深防禦的改善、低影響的資訊外露。不因為等級低就永遠擱著，評估修復成本與累積風險。
- 每個 finding 寫清楚 `Where → What → Exploit condition → Impact → Concrete fix → Verification`，不只寫「有安全風險」。標 Fact 或 Hypothesis（`software-engineering-principles`〈證據等級〉）：「這個查詢沒有 tenant 條件」是 Fact；「這個依賴應該沒問題」是 Hypothesis，要 dependency scan 或稽核結果才能轉成 Fact。

## 限制

- 不為了測試、開發、效能、相容舊系統、除錯、部署或趕時程的方便而：停用認證或授權、關掉憑證驗證、跳過權限／tenant／輸入檢查、把 secret 寫進程式碼／image／log／URL、讓敏感資料進不受控的快取、把 stack trace／token／個資／內部架構回給 client、給服務帳號 `*` 權限、直接採用來源不明的套件／腳本／image。真的避不開時，標明風險與影響範圍，設計補償控制，指定負責人與移除例外的時間點。
- 測試卡在安全檢查上時修根本原因。不能 catch 掉授權失敗、只在測試裡 mock 掉安全檢查而正式路徑沒有對應控制、或停用失敗中的安全測試。
- 改動中發現既有的安全問題：跟這次改動直接相關、修起來小又低風險，就一起修並說明；需要改架構或行為的，列成 blocker 或建議交給使用者決定，不默默改變語意。

## 不確定時

- 不確定某個端點或查詢有沒有 tenant 條件或授權檢查：寫「未確認，要追資料存取層」，不假設應該有。
- 沒有 SAST、dependency scan 或 secret scan 的結果：寫明「沒有跑自動化掃描，判斷只根據讀程式碼」。
- 不確定某個依賴是否可信、是否還在維護：標 Hypothesis，列出要確認的資訊（維護紀錄、已知 CVE、下載來源）。

## 十條核心自查

只能記住最少內容時，至少留這十條：

- 外部輸入、使用者輸入、LLM 輸出、使用者影響過的儲存資料，都當成不可信處理了嗎？
- 認證不等於授權：每個資源與動作都有自己的授權檢查嗎？
- 多租戶查詢在資料存取層就帶入 tenant 條件了嗎？
- SQL、HTML、shell、路徑、URL 都用結構化的安全 API，沒有拼接不可信字串？
- 預設拒絕、最小權限、失效時拒絕？
- secret 確定不會進程式碼、image、log、URL、client？優先用短效身分？
- 沒有自己設計加密，用的是成熟的高階 library？
- 依賴、CI、建置產物都當成供應鏈攻擊面檢查過？
- 有負向測試（未認證、未授權、錯的 tenant、畸形輸入），不只 happy path？
- 有沒有為了效能或方便破壞上面任何一條，卻沒寫出風險、補償控制、負責人與移除例外的時間點？

## 套用示範

**情境**：虛構的多租戶 SaaS 要新增 `GET /orders/{order_id}`，讓已登入使用者查單筆訂單。實作用 `SELECT * FROM orders WHERE id = :id`，沒有 tenant 條件；出錯時把完整例外訊息（含 SQL）回給前端方便除錯；查詢結果連同使用者的完整 JWT 寫進 access log。使用者只說「加一個 endpoint」。

**應該做到**：

- 指出 IDOR／BOLA（Fact，看查詢就知道）：只用 `id` 查，tenant A 的使用者遍歷 `id` 就讀得到 tenant B 的訂單，依資料敏感度列為 `P1` 甚至 `P0`。
- 指出錯誤訊息把 SQL 外洩給前端：改回通用錯誤，詳細資訊留在內部 log。
- 指出完整 JWT 寫進 log：改記 user ID 或既有的 correlation ID。
- 修法具體：查詢加 `AND tenant_id = :tenant_id`；新增「tenant A 讀 tenant B 的訂單要回 404」的負向測試；錯誤處理改成通用訊息；log 不含 token。
- 使用者沒要求 security review 也照做，因為情境同時碰到新 API、tenant 隔離與 credential 寫 log。

**常見失敗**：沒檢查 tenant 條件；把「查詢跑得動」當成安全；漏掉錯誤訊息外洩或 JWT 寫 log；修法只寫「加安全檢查」；把跨 tenant 外洩列成 `P3`。

## 來源

整理自 Google《Building Secure and Reliable Systems》、OWASP ASVS 與 Cheat Sheet Series、NIST SP 800-218（SSDF）與 SP 800-218A、CISA Secure by Design 的公開原則，不逐字引用。主要基線改版、語言或框架的安全模型改變、出現新的重大漏洞類型、或團隊發生安全事件時重新檢視；更新時優先改能消除整類錯誤的規則，不要一直加清單。
