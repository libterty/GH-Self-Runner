"""移除共用池時，在 Grafana 的 alerts sidecar 容器裡呼叫 Grafana 的 API。

用法（Ansible 用 `kubectl exec --stdin ... -- python3 - <指令> <參數>` 把這個檔案從 stdin 送進去）：
  alert-rules-gone <uid>[,<uid>...]   每條規則都要查不到（404）
  dashboard-gone <uid>                dashboard 要查不到（404）
  delete-empty-folder <標題>           依標題找資料夾，裡面什麼都沒有才刪；找不到就當作已經完成

為什麼在容器裡跑：monitoring 的 NetworkPolicy 只收同 namespace 的連線，Grafana 的映像是 distroless
（沒有 shell 與 curl），而 k8s-sidecar 的映像有 Python。帳密從容器自己的環境變數 REQ_USERNAME 與
REQ_PASSWORD 讀（observability 的 values 從 admin 的 Secret 設給這個 sidecar），不經過 Ansible，
任何輸出都不印帳密。只用標準函式庫。

結束碼：0 完成；1 還沒（規則或 dashboard 還在，呼叫端會重試）；2 錯誤（連不上、非預期的狀態碼、
參數不對、沒給 uid）；3 資料夾裡還有東西，沒有刪。
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

OK, WAITING, ERROR, NOT_EMPTY = 0, 1, 2, 3
TIMEOUT_SECONDS = 15


class ApiError(Exception):
    """不是預期的 HTTP 狀態碼，或連不上。"""


def _call(method, path):
    """回傳 (狀態碼, 解析後的 JSON 或 None)。404 照樣回傳；其他 HTTP 錯誤與連線失敗丟 ApiError。"""
    base = os.environ.get("GRAFANA_URL", "http://localhost:3000")
    login = "{}:{}".format(os.environ["REQ_USERNAME"], os.environ["REQ_PASSWORD"])
    request = urllib.request.Request(
        base + path,
        method=method,
        headers={"Authorization": "Basic " + base64.b64encode(login.encode()).decode()},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, error.read()
    except (urllib.error.URLError, OSError) as error:
        raise ApiError(f"{method} {path} 連不上：{error}") from None
    if status == 404:
        return status, None
    if not 200 <= status < 300:
        raise ApiError(f"{method} {path} 回 {status}")
    try:
        return status, json.loads(body) if body else None
    except ValueError:
        raise ApiError(f"{method} {path} 回的不是 JSON") from None


def _split(values):
    return [item for value in values for item in value.split(",") if item]


def alert_rules_gone(args):
    uids = _split(args)
    if not uids:
        # 沒有 uid 時什麼都沒查，不能當成「全部確認過了」
        print("沒有給任何 uid")
        return ERROR
    remaining = []
    for uid in uids:
        status, _ = _call("GET", "/api/v1/provisioning/alert-rules/" + urllib.parse.quote(uid))
        if status != 404:
            remaining.append(uid)
    print(
        "查了 {} 條規則，還在的 {} 條{}".format(
            len(uids), len(remaining), "：" + ", ".join(remaining) if remaining else ""
        )
    )
    return WAITING if remaining else OK


def dashboard_gone(args):
    uids = _split(args)
    if len(uids) != 1:
        print("要給一個 dashboard uid")
        return ERROR
    status, _ = _call("GET", "/api/dashboards/uid/" + urllib.parse.quote(uids[0]))
    print("dashboard {} {}".format(uids[0], "已經不在" if status == 404 else "還在"))
    return OK if status == 404 else WAITING


def _contents(uid):
    """資料夾裡有什麼：dashboard、子資料夾、告警規則、library panel；回傳說明文字的清單。"""
    quoted = urllib.parse.quote(uid)
    found = []
    _, search = _call("GET", "/api/search?limit=5000&folderUIDs=" + quoted)
    found += [
        "{} {}".format(item.get("type", "item"), item.get("title", item.get("uid")))
        for item in search or []
    ]
    _, subfolders = _call("GET", "/api/folders?parentUid=" + quoted)
    found += ["folder {}".format(item.get("title", item.get("uid"))) for item in subfolders or []]
    _, rules = _call("GET", "/api/v1/provisioning/alert-rules")
    found += [
        "alert rule {}".format(rule.get("uid"))
        for rule in rules or []
        if rule.get("folderUID") == uid
    ]
    _, library = _call("GET", "/api/library-elements?folderFilterUIDs=" + quoted)
    elements = ((library or {}).get("result") or {}).get("elements") or []
    found += ["library element {}".format(item.get("name", item.get("uid"))) for item in elements]
    return found


def delete_empty_folder(args):
    titles = _split(args)
    if len(titles) != 1:
        print("要給一個資料夾標題")
        return ERROR
    title = titles[0]
    _, folders = _call("GET", "/api/folders?limit=1000")
    matches = [folder for folder in folders or [] if folder.get("title") == title]
    if not matches:
        print(f"資料夾 {title} 已經不在")
        return OK
    uid = matches[0]["uid"]
    contents = _contents(uid)
    if contents:
        print(
            "資料夾 {} 裡還有 {} 項，沒有刪：{}".format(title, len(contents), "; ".join(contents))
        )
        return NOT_EMPTY
    # 不帶 forceDeleteRules：裡面有告警規則時 Grafana 自己也會拒絕
    _call("DELETE", "/api/folders/" + urllib.parse.quote(uid))
    print(f"資料夾 {title} 已刪除")
    return OK


COMMANDS = {
    "alert-rules-gone": alert_rules_gone,
    "dashboard-gone": dashboard_gone,
    "delete-empty-folder": delete_empty_folder,
}


def main(argv):
    # 容器的 locale 不一定是 UTF-8，輸出有中文
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] not in COMMANDS:
        print("指令要是 {} 其中之一".format("、".join(COMMANDS)))
        return ERROR
    try:
        return COMMANDS[argv[0]](argv[1:])
    except ApiError as error:
        print(str(error))
        return ERROR
    except KeyError as error:
        # 環境變數沒有帳密（chart 沒有替這個 sidecar 設）：只說缺哪個名稱，不印任何值
        print(f"容器的環境變數少了 {error}")
        return ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
