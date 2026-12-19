#!/usr/bin/env python3
"""ci-ok in ci.yml: aggregate the result of every job.

Branch protection requires only this one check.

Allow list: changes must be success. Every other job must be success; the only acceptable
skipped is a pull request where the path filter found no change (the changes output is
'false'). Any other result (failure, cancelled, skipped without a reason) fails: print the
reason and exit 1.
Reads the NEEDS_JSON (the workflow's toJSON(needs)) and EVENT_NAME (github.event_name)
environment variables.
The decision lives in ci_ok(), a pure function that tests/test_ci_workflow.py imports directly.
"""

from __future__ import annotations

import json
import os
import sys

# Jobs that have a path filter; each maps one-to-one to a filter name under changes in ci.yml
# (locked by tests/test_ci_workflow.py).
# Only these jobs may be skipped legitimately because the PR did not touch their paths;
# test and hygiene always run.
PATH_FILTERED = frozenset({"ansible", "docs", "agent-config", "shell", "go"})


def ci_ok(needs: object, event: str) -> list[str]:
    """Return the reasons the check fails; an empty list means it passes."""
    if not isinstance(needs, dict) or not needs:
        return ["needs is not an object or is empty"]
    problems: list[str] = []

    def entry(name: str) -> dict:
        value = needs.get(name)
        return value if isinstance(value, dict) else {}

    changes_ok = entry("changes").get("result") == "success"
    if not changes_ok:
        problems.append(f"changes did not succeed ({entry('changes').get('result')!r})")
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
            problems.append(f"{job} was skipped without a valid reason")
            continue
        problems.append(f"{job} result is {result!r}")
    return problems


def main() -> int:
    try:
        needs = json.loads(os.environ.get("NEEDS_JSON", ""))
    except json.JSONDecodeError as error:
        print(f"ci-ok: NEEDS_JSON is not JSON ({error})")
        return 1
    problems = ci_ok(needs, os.environ.get("EVENT_NAME", ""))
    for problem in problems:
        print(f"ci-ok: {problem}")
    if problems:
        return 1
    print(f"ci-ok: all {len(needs)} jobs passed or were legitimately skipped by the path filter")
    return 0


if __name__ == "__main__":
    sys.exit(main())
