#!/usr/bin/env python3
"""ci.yml 的 ci-ok：彙總每個 job 的結果。branch protection 只要求這一個 check。

允許清單：changes 必須 success；其他 job 必須 success，唯一能接受的 skipped 是 PR 上
path filter 判定沒變（changes 的輸出是 'false'）。其他結果（failure、cancelled、沒有理由的 skipped）
一律不通過，印出原因並以 1 結束。
讀環境變數 NEEDS_JSON（workflow 的 toJSON(needs)）與 EVENT_NAME（github.event_name）。
判斷在 ci_ok()（純函式，tests/test_ci_workflow.py 直接 import 測）。
"""

from __future__ import annotations

import json
import os
import sys

# 有 path filter 的 job，跟 ci.yml 裡 changes 的 filter 名稱一一對應
# （tests/test_ci_workflow.py 鎖住）。
# 只有這些 job 能因為「PR 沒碰到它的路徑」而合法跳過；test、hygiene 每次都要跑。
PATH_FILTERED = frozenset({"ansible", "docs", "agent-config", "shell", "go"})


def ci_ok(needs: object, event: str) -> list[str]:
    """回傳不通過的原因，空清單代表通過。"""
    if not isinstance(needs, dict) or not needs:
        return ["needs 不是物件或是空的"]
    problems: list[str] = []

    def entry(name: str) -> dict:
        value = needs.get(name)
        return value if isinstance(value, dict) else {}

    changes_ok = entry("changes").get("result") == "success"
    if not changes_ok:
        problems.append(f"changes 沒有成功（{entry('changes').get('result')!r}）")
    filters = entry("changes").get("outputs")
    filters = filters if isinstance(filters, dict) else {}

    for job in sorted(set(needs) - {"changes"}):
        result = entry(job).get("result")
        if result == "success":
            continue
        if result == "skipped":
            by_path = job in PATH_FILTERED and filters.get(job) == "false"
            if changes_ok and event == "pull_request" and by_path:
                continue
            problems.append(f"{job} 被跳過，但這一次沒有合法的理由")
            continue
        problems.append(f"{job} 的結果是 {result!r}")
    return problems


def main() -> int:
    try:
        needs = json.loads(os.environ.get("NEEDS_JSON", ""))
    except json.JSONDecodeError as error:
        print(f"ci-ok：NEEDS_JSON 不是 JSON（{error}）")
        return 1
    problems = ci_ok(needs, os.environ.get("EVENT_NAME", ""))
    for problem in problems:
        print(f"ci-ok：{problem}")
    if problems:
        return 1
    print(f"ci-ok：{len(needs)} 個 job 全部通過或依 path filter 合法跳過")
    return 0


if __name__ == "__main__":
    sys.exit(main())
