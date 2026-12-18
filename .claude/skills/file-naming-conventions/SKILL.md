---
name: file-naming-conventions
description: >-
  要新建或改名檔案與目錄、還沒決定叫什麼或放哪裡時套用：Python 模組與套件用 snake_case、測試檔怎麼對應被測模組、 Protocol
  檔放哪裡、shell 腳本的檔名，以及 Web API
  專案的分層目錄（routers／services／repositories／schemas／clients）。
  使用者說「這個檔案叫什麼」「要放哪個目錄」「命名規則」時使用。只改既有檔案的內容時不需要。 不適用於 PRD、spec、ADR、runbook、report
  的檔名（看各自的 skill），也不適用於程式內的變數與函式命名（照 PEP 8）。
---
# 檔案與目錄命名

## 基本規則

- Python 模組與套件目錄一律 snake_case。檔名有連字號就不能 import。
- 程式碼放 `src/<套件>/`，測試放 `tests/`，需要真資料庫的測試放 `tests/live/`。

## 分層命名

這一節只適用於 Web API 專案。資料管線、CLI、函式庫照自己的結構命名，不要為了套這張表硬拆出 routers、services 這幾層。

分層目錄用複數；檔名的單複數與後綴照下表。

| 分層 | 目錄 | 檔名 | 後綴 | 正確 | 錯誤 |
|---|---|---|---|---|---|
| 路由（API 端點） | `routers/` | 複數 | 無 | `orders.py` | `order.py` |
| Service（業務邏輯） | `services/` | 單數 | `_service` | `order_service.py` | `order.py` |
| Repository（資料存取） | `repositories/` | 單數 | `_repository` | `order_repository.py` | `order_repo.py` |
| Model（SQLAlchemy） | `models/` | 單數 | 無 | `order.py` | `orders.py` |
| Schema（Pydantic 的 request 與 response） | `schemas/` | 單數 | 無 | `order.py` | `orders.py` |
| Client（外部 API） | `clients/` | 單數 | `_client` | `payment_client.py` | `payment.py` |

為什麼這樣分：

- 路由檔對應 URL 上的資源集合（`/orders`），所以用複數。
- service、repository、client 一檔一個主要類別。後綴讓 `services/order_service.py` 跟 `models/order.py`、`schemas/order.py` 在搜尋結果與編輯器分頁上分得開。
- 同一個資源的 request 與 response schema 放同一個檔，用類別名稱區分：`CreateOrderRequest`、`OrderResponse`。

## Protocol

- Protocol 定義在使用它的那一側，由需要協作者的模組決定介面長什麼樣，不放在實作那一側。
- 單一 Protocol 放在使用端的同層目錄，檔名用 `_protocol` 後綴，例如 `services/payment_gateway_protocol.py`。同一個 app 有好幾個 Protocol 時，收進同層的一個 `ports.py`。
- 不建 `protocols/`、`interfaces/` 這種集中目錄。
- 多個模組共用的 Protocol 放共用層，例如 `src/<套件>/core/`。
- 什麼時候才定 Protocol，見 software-engineering-principles〈只做目前需求要的（YAGNI）〉。

## 測試檔

- 一個被測模組一個測試檔，用被測模組的名稱命名：`order_service.py` 的測試是 `tests/test_order_service.py`。不用領域概念命名（`test_order.py`），否則看檔名猜不到它測哪個模組。
- 需要真資料庫的測試放 `tests/live/`，檔名可以加 `_live` 後綴（`test_order_repository_live.py`），方便搜尋。
- 多個測試檔共用的 fixture 放 `conftest.py`；只給一個檔用的 helper 留在那個檔裡，名稱加底線開頭。

## Python 以外

| 種類 | 規則 | 例子 |
|---|---|---|
| shell 腳本 | kebab-case，副檔名 `.sh` | `scripts/docs-governance-prd.sh` |
| PRD、spec、ADR、runbook、report | 照各自的 skill：create-prd、prd-to-spec、adr-madr、runbook、report | |
