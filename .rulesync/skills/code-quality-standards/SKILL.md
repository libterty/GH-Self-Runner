---
name: code-quality-standards
description: >-
  寫或審 Python 程式碼與測試時套用：型別註記與 `Any`、錯誤處理、註解與 docstring、import 時不可以有的副作用、
  依賴怎麼宣告在 `pyproject.toml`、某個測試該不該寫、mock 到哪一層、測試替身怎麼模擬錯誤、需要真資料庫的測試放哪裡、
  ruff／mypy／coverage 門檻怎麼用、`make check` 或 CI 紅燈怎麼查。
  使用者說「這個測試要不要寫」「清掉沒用的測試」「coverage 不夠」「本機綠 CI 紅」「mypy 報錯」「品質關卡」
  「加一個依賴」「一 import 就去連資料庫」時一定要用。
  不適用於 log 寫法（logging-standards）、檔名與目錄（file-naming-conventions）、
  FastAPI 的 import 路徑、組裝與分層（python-fastapi-development）、資料庫與 migration（database-design-management）、
  要不要引入某個 design pattern（design-pattern-selection）。
---

# 程式碼品質與測試

這份管型別、錯誤處理、註解，以及「這個測試該不該寫」。

實際生效的規則值（行寬、啟用哪些 ruff 規則、mypy 多嚴格、coverage 門檻）一律直接讀 `pyproject.toml` 的 `[tool.ruff]`、`[tool.mypy]`、`[tool.pytest.ini_options]`、`[tool.coverage.*]`。不要在文件或 skill 裡抄一份設定：複本會漂移，讀的人以為自己知道規則，等 CI 紅了才發現不是。

## 品質關卡

指令一律在 repo 根目錄跑。

| 指令 | 做什麼 |
|---|---|
| `make format` | ruff 自動修正格式與能自動修的 lint |
| `make test` | 跑 pytest，**不量 coverage** |
| `make check` | 合併前的完整關卡，跑哪些項目見 `Makefile` 的 `check` target |

每一項實際跑什麼看 `Makefile`，CI 跑哪些步驟看 `.github/workflows/ci.yml`。推之前跑 `make check`。

下面幾種做法會讓本機綠、CI 紅：

- **只格式化自己改的檔。** format-check 檢查的是 `Makefile` 裡列的整批目錄，不只你改的檔。看到 `would be reformatted` 列出你以為不是你的檔案，先用 `git log --oneline origin/main..HEAD -- <檔案>` 查它是不是這條分支帶進來的，不要當成既有問題略過。
- **只跑 `make test`。** coverage 門檻只在帶 `--cov` 時檢查，`make test` 全綠不代表 `make test-cov` 會過。
- **把檢查接 pipe 再接 `&&`。** 結束碼會變成 pipe 最後那個指令的，檢查失敗照樣往下走，見協作慣例〈執行指令〉（`.rulesync/rules/working-agreements.md`）。`Makefile` 已經設了 `pipefail`，這條管的是在 shell 直接打的指令。

**CI 紅在沒改到的測試、本機卻是綠的**：先比對 CI log 裡裝到的套件版本與 `uv.lock`。CI 沒照 lock 檔裝（例如用 `uv pip install -e .` 而不是 `uv sync --locked`）時，`pyproject.toml` 只寫下限，CI 裝到的是 PyPI 當下的最新版，上游一出新版，所有 PR 會一起紅。重現時另建一個 venv 裝 CI 那一版，不要動專案的 `.venv`。如果是測試寫死了舊版套件的行為（常見於 fake／mock 類套件），改測試，不要急著釘版本。

## Coverage 門檻

| 項目 | 做法 |
|---|---|
| 門檻在哪 | `pyproject.toml` 的 `[tool.coverage.report] fail_under`，範本已經填了預設值 |
| 量什麼 | 看 `[tool.coverage.run] branch`。branch coverage 與 statement coverage 的數字不能互相比，改了 `branch` 要重新推導門檻 |
| 怎麼啟用 | `--cov` 旗標，也就是 `make test-cov`（`make check` 含這一項） |
| 為什麼不放進 `addopts` | 放進去之後單跑一個測試檔也會用全套門檻評斷，跟被測的東西無關就失敗 |
| 排除自動產生的程式碼 | 設在 `[tool.coverage.run]` 的 `omit` |

- 新專案從第一支程式碼就照門檻寫測試。
- 接手既有、測試不足的程式時，第一次把門檻改成實測值，不用期望值。比現實高的門檻第一天就讓所有 PR 紅，接著就會被人刪掉。
- **之後只能往上調。** 往上調的方法是去測沒被測到的程式碼，不是移動那條線。為了讓測試過而調低門檻，就算調完仍高於某個歷史值，也違反這條。
- 剩下沒覆蓋的部分如果都是沒有呼叫端的程式碼，那就是天花板。要不要再往上，是「這段程式碼留不留」的決定，不是寫測試的問題。
- 新增可部署的程式碼（新的服務、新的 worker 進入點）時，同一個變更就附上測試。

## 型別註記

- 每個函式的參數與回傳值都要標型別。用 Python 3.12 的寫法：`list[str]`、`dict[str, int]`、`X | None`，不用 `typing.List`、`Optional`。
- `# type: ignore` 一律帶錯誤碼與原因：`# type: ignore[attr-defined]  # 套件沒有型別 stub`。
- **子類別不能削弱父類別的欄位型別。** 需要放寬就放寬父類別。在子類別的 override 上掛 `# type: ignore[assignment]`，就等於承認違反了這條。

### `Any`

`Any` 等於對那個值關掉型別檢查。目標是零個 `Any`，每一處都要在旁邊註解為什麼找不到具體型別。

可以接受的情況：

```python
# JSONB 欄位：每筆紀錄的內容不同，本來就沒有固定 schema
payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
```

第三方套件沒有型別時，用 `cast()` 或帶錯誤碼的 `# type: ignore`，並寫原因。

其他情況找出真正的型別：

| 情況 | 改用 |
|---|---|
| 參數其實是某個 ORM model | 那個 model 類別；會循環 import 時放在 `if TYPE_CHECKING:` 底下 |
| 回傳值的形狀固定 | `TypedDict`、`dataclass` 或 Pydantic model |
| 可能是幾種型別之一 | `A \| B`，或描述共用介面的 `Protocol` |
| 泛型容器 | `TypeVar`，或 Python 3.12 的 `class Repo[T]:` 寫法 |
| 任意 JSON | `dict[str, Any]`，加註解 |

```python
# 不好：函式讀了 .status，參數就不是「任何東西」；回傳值的形狀也是固定的
def handle_existing(order: Any) -> dict[str, Any]: ...
```

```python
# 好
from __future__ import annotations
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from <套件>.models.order import Order

class HandleResult(TypedDict):
    status: str
    order_id: str

def handle_existing(order: Order) -> HandleResult: ...
```

commit 前自查：`grep -rn ": Any" src/ | grep -v "dict\[str, Any\]"`。

## 錯誤處理

- 只 catch 你預期而且會處理的例外型別。不用裸 `except:`，也不寫 `except Exception: pass`。
- 轉換例外時用 `raise NewError(...) from e`，保留原本的 traceback。
- 自訂例外類別只在有人會依型別分流處理時才加。不要為了讓結構看起來完整，先蓋一層「丟出再翻譯」的機制，門檻見 software-engineering-principles〈只做目前需求要的（YAGNI）〉。
- 回給 client 的錯誤不帶 stack trace、SQL、內部路徑，細節留在內部 log（見 security-hints）。log 的寫法照 logging-standards。

```python
# 路由層：把領域例外對應成 HTTP 狀態碼
try:
    order = await service.get_order(order_id)
except OrderNotFoundError:
    raise HTTPException(status_code=404) from None
except DatabaseError:
    logger.exception("order_lookup_failed", order_id=order_id)
    raise HTTPException(status_code=500) from None
```

## 註解與 docstring

- 註解寫「為什麼」，不寫程式碼已經說了的「做什麼」。
- 公開的函式與類別寫 docstring：做什麼、參數、回傳值、會丟哪些例外。改簽名時一起改 docstring，參數名稱要對得上。
- 不留註解掉的程式碼，git 有歷史。

```python
def apply_discount(price: Decimal, rate: Decimal) -> Decimal:
    """回傳折扣後的價格。

    Args:
        price: 原價，不可為負數。
        rate: 折扣比例，0.1 表示打九折。

    Raises:
        ValueError: price 為負數，或 rate 不在 0 到 1 之間。
    """
```

## import 不可以有副作用

module 層（import 時就會執行的程式碼）不可以：

- 呼叫外部 API 或雲端服務、讀 secret
- 建資料庫 engine 或連線池
- 讀或寫 `os.environ`
- 設定 logger
- 啟動執行緒或背景工作

這些全部放進明確的初始化函式，由進入點呼叫：CLI 與 worker 的 `main()`、Web 服務的 app factory、serverless handler 的第一行（用旗標確保只做一次）。Web API 專案的組裝寫法另外照 python-fastapi-development。

import 時的副作用把「載入程式碼」跟「啟動程式」綁在一起：測試一 import 就去連資料庫；設定在 import 那一刻就凍結，測試改環境變數已經來不及；import 的先後順序變成沒寫出來的依賴。

判準：在沒有網路、沒有資料庫、沒有憑證的環境下，`python -c "import <套件>.<進入點模組>"` 要能成功，而且不發出任何請求、不連資料庫、不印 log。這個指令要等照 `pyproject.toml` `[tool.uv]` 的註解把專案改成可安裝之後才成立；範本是 `package = false`，在那之前只會得到 `ModuleNotFoundError`。

## 依賴宣告

- 唯一的宣告來源是 `pyproject.toml`。不新增 `requirements.txt` 或任何第二份清單。
- 執行期需要的放 `[project] dependencies`；只有某個可部署單元執行期才需要的，放 `[project.optional-dependencies]` 對應的 extra；pytest、ruff、mypy 這類開發工具放 `[dependency-groups]` 的 `dev`。判準是執行期需不需要，不是測試會不會用到。
- 改完 `pyproject.toml` 跑 `uv lock`，`uv.lock` 一起 commit。CI 用 `uv sync --locked` 時，lock 檔沒同步會直接失敗；用 `--frozen` 時不檢查，會照舊的 lock 檔裝。

## 測試：該不該寫

先問一句：**刪掉這個測試，我寫的程式碼出 bug 時會不會沒人發現？** 不會的話，這個測試是雜訊。

測試驗的是你的程式碼在邊界上的行為：轉換、分支、錯誤處理、你定下的契約。不驗語言或第三方套件有沒有照它的文件運作。

### 決策樹

```
這個行為是你的程式碼實作的嗎？
├─ 不是（框架、套件、re-export）→ 不寫
└─ 是 → 裡面有轉換、分支或錯誤處理嗎？
    ├─ 沒有（單純賦值、原樣傳遞）→ 不寫
    └─ 有 → 寫
        ├─ 轉換 → 斷言輸出的形狀與值
        ├─ 分支 → 每個分支各一個
        ├─ 錯誤處理 → 斷言例外型別與帶出的資訊
        └─ 契約邊界 → 斷言不合法的值會被拒絕
```

Pydantic model：

```
這個 model 有自己的邏輯嗎？
├─ 沒有 → 不寫（既有的空洞測試刪掉）
└─ 有
    ├─ @field_validator → 測驗證規則
    ├─ @model_validator → 測跨欄位驗證
    ├─ @field_serializer → 測輸出格式
    ├─ @computed_field → 測計算
    └─ 複雜的預設值 → 測預設值邏輯
```

### 不要寫的

- Pydantic 內建行為：缺必填欄位會丟 `ValidationError`、型別轉換、`model_dump()` 能用。
- 沒有自訂邏輯的資料類別與例外類別：`str(err) == "msg"`、`isinstance(err, Exception)`、欄位等於傳進去的值。
- re-export：共用模組的測試只寫一份，放在共用模組那邊，引用它的地方不重測。引用端在上面加了自己的邏輯（例如多一個 validator）時，只測加上去的那段。
- 框架的預設行為：FastAPI 對不合法的 body 回 422、SQLAlchemy 的欄位存得進讀得出。

### 要寫的

```python
# 自訂 validator：重複的值要去掉
def test_dedupes_tags() -> None:
    req = CreateOrderRequest(sku="A1", tags=["gift", "gift", "rush"])
    assert req.tags == ["gift", "rush"]

# 自訂的業務規則
def test_wildcard_must_be_the_only_item() -> None:
    with pytest.raises(ValidationError, match="wildcard_must_be_the_only_item"):
        AccessPolicyRequest(allowed_actions=["*", "read"])

# 錯誤包裝：下游逾時要變成服務自己的錯誤型別
async def test_gateway_timeout_becomes_payment_error() -> None:
    service = PaymentService(gateway=TimingOutGateway())
    with pytest.raises(PaymentError) as exc_info:
        await service.charge(ORDER)
    assert exc_info.value.reason == "gateway_timeout"

# 分支：沒有優惠券時，收據不帶 discount 欄位
def test_receipt_omits_discount_without_coupon() -> None:
    assert "discount" not in to_receipt(ORDER_WITHOUT_COUPON)

# 契約邊界：Literal 判別欄位只收列出來的值
def test_order_event_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError, match="status"):
        OrderEvent(order_id="o1", status="unknown")
```

### mock 下一層

| 測試對象 | mock 什麼 | 驗什麼 |
|---|---|---|
| 路由 | service | HTTP 契約：狀態碼、header、回應格式 |
| service | repository、外部 API client | 轉換、錯誤處理、流程編排 |
| 外部 API client | HTTP transport（例如 `httpx.MockTransport`） | request 怎麼組、回應怎麼解析、錯誤怎麼對應 |

- 協作者從建構子注入，測試傳 fake 進去。替換協作者的唯一辦法是 monkeypatch 模組屬性時，代表協作者在 module 層就建好了、沒有接縫：先改設計，改成由進入點建立再傳進建構子（見〈import 不可以有副作用〉）。
- service 的單元測試不用真的 repository 或真的下游服務，否則失敗時分不出是哪一層壞了。
- **測試替身要拋跟真實 SDK 一樣的錯誤型別，行為也要一樣。** 例如雲端物件儲存在呼叫端沒有「列出物件」權限時，讀不存在的物件回的是「拒絕存取」，不是「找不到」。假的實作一律回「找不到」，於是處理「找不到」的分支在單元測試全過，部署之後真實 SDK 丟的是拒絕存取，那個分支根本走不到。假物件要拋真實 SDK 的例外類別，例如 botocore 的 `ClientError` 帶對應的錯誤碼，不要拋 `KeyError` 這類真實 SDK 不會丟的例外。

### 需要真資料庫的測試

一律放 `tests/live/`。CI 把「沒資料庫」與「有資料庫」的測試分成兩條路跑時，分流看的是資料夾。放錯位置的測試在沒資料庫的那條會被 skip，又不在有資料庫那條跑的資料夾裡，結果兩邊都沒跑，CI 照樣是綠的。

範本的 CI 沒有帶資料庫的 job。加第一個 live 測試的 PR，要同時在 `.github/workflows/ci.yml` 新增帶資料庫的 job，並把它加進 `ci-ok` 的 `needs`；否則 live 測試在 CI 永遠被 skip。

- 檔案層級用 `pytestmark = pytest.mark.skipif(not DB_URL, reason="...")`，skip 原因的字串固定不改。這樣沒資料庫的那條可以用 `pytest -rs` 印出 skip 原因，看到這個字串就失敗，抓出放錯位置的測試。
- 只連本機或測試專用的資料庫。測試一開始先檢查連線目標，不符就拒絕執行。
- 寫入包在交易裡，結束時 rollback；資料用一眼看得出是測試用的識別碼。
- 只檢查 SQL 怎麼組、不需要連線的測試不放這裡。

### 檢查型測試

把文件上的規則寫成測試（AST 掃描、比對兩個集合）時：

- **先斷言掃到東西。** 路徑寫錯、名稱填反時，掃描結果是空集合，「沒有違反」照樣通過。加一條斷言：掃到的檔案數或項目數大於零。比對集合的檢查要印出樣本數與失敗數，理由見 CLAUDE.md〈驗證信心的層級〉。
- **既有違反用 allowlist 記下來，清單只能刪不能加。** 再加一條測試：清單裡的項目已經修好卻沒刪時失敗，免得它之後掩護同一位置的新違反。
- **新增或修改「順序」「存在」這類斷言時，用突變測試證明它抓得到。** 把原始碼改壞，跑測試，再還原。綠燈不代表檢查有在跑。
  - 跑突變的子行程要帶 `PYTHONDONTWRITEBYTECODE=1`。Python 用 mtime 與檔案大小判斷 `.pyc` 有沒有過期；突變腳本在同一秒內改寫同一個檔、大小只差幾個位元組時，會沿用舊的 bytecode，突變根本沒生效，結果被記成「沒抓到」。另一個症狀是還原之後測試仍然紅。
  - 這個錯只會往一個方向錯：測試失敗不可能是快取造成的，所以「抓到」可信，「沒抓到」要懷疑。已經懷疑時，先 `find . -name __pycache__ -type d -prune -exec rm -rf {} +` 再跑一次。

### 測試檔的組織

- 一個被測模組一個測試檔，檔名規則見 file-naming-conventions。
- 檔頭 docstring 寫測什麼，以及哪些東西刻意不測、為什麼。
- 重複的建構寫成小 helper（`_make_service()`）或 fixture。

### 清理既有測試

刪掉這些：

- 只斷言欄位值等於輸入（Pydantic model 或資料類別）
- 只斷言標準繼承的 `isinstance`
- 只斷言沒有自訂 `__str__` 的例外訊息
- 測 Pydantic 內建行為：必填、型別、`model_dump()`
- 重複共用模組那邊已經有的測試
- 測框架的預設行為

刪完之後 coverage 掉到門檻以下，代表那段程式碼只有空洞測試在碰。補一條測它真正行為的測試，或確認它沒有呼叫端之後把程式碼刪掉。

### 單元測試能證明到哪裡

單元測試全綠只證明邏輯對。權限、SDK 內部行為、冷啟動要怎麼驗，以及個人帳號的 CLI 驗證為什麼會假通過，見 CLAUDE.md〈驗證信心的層級〉（來源是 `.rulesync/rules/overview.md`）。

## 收尾清單

- [ ] 在 repo 根目錄跑 `make check` 全過，結束碼沒有被 pipe 吃掉
- [ ] 新程式碼有測試，coverage 門檻沒有調低
- [ ] 沒有新的 `Any`，或每一個都有註解說明
- [ ] `# type: ignore` 都帶錯誤碼與原因
- [ ] import 新模組沒有副作用
- [ ] 新依賴寫在 `pyproject.toml`，`uv.lock` 已更新
- [ ] 沒有只在測框架或 Pydantic 內建行為的測試
- [ ] 測試替身拋的是真實 SDK 的例外型別
- [ ] 讀資料庫網址的測試都在 `tests/live/`
- [ ] 檢查型測試有「掃到東西」的斷言
