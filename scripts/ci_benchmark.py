#!/usr/bin/env python3
"""Collect job queue time, job duration and minutes from the GitHub REST API for one repository.

Splits every job by runner kind (the shared pool or GitHub-hosted) and by event class (push or
pr), using the same rules as the listener and the reconcile job (docs/spec/ci-runner.md):

- A job ran on the pool when its labels are exactly one of the repository's two scale sets,
  `<prefix><name>-push` or `<prefix><name>-pr`. Anything else counts as GitHub-hosted.
- push and workflow_dispatch are the push class (priority 0); every other event is the pr class.
- Queue time is created_at to started_at of the job; duration is started_at to completed_at.
  Waiting on `needs` and on concurrency is not part of either.
- A runner took a job only when started_at and created_at are set, the job names a runner, and its
  status is in_progress or completed: GitHub fills started_at on queued jobs too
  (ghrest.Job.RunnerTook).
- A run's path may end in @<ref>; it is cut off before matching an excluded workflow.

Jobs that cannot be measured are counted, not dropped: skipped, cancelled before they started, and
not finished yet. Runs of the excluded workflows are left out and counted. The default is
ci-probe.yml: the pool no longer dispatches it (v0.4.0), but history from earlier versions still
holds its synthetic runs. Only the latest attempt of each run is read.

Minutes are each job's duration rounded up to a whole minute, the way GitHub bills a hosted job.
For pool jobs that is the GitHub-hosted minutes those jobs would have been billed at the same
duration; the real hosted duration may differ.

The report never contains the repository name; it uses --label instead.

Usage:
    GH_TOKEN=$(gh auth token) python3 scripts/ci_benchmark.py OWNER/NAME \\
        --since 2026-12-01 --until 2026-12-14 [--label example/repo] [--json out.json]

The token needs Actions read on the repository. The run list API returns at most 1000 runs for one
query; the script warns when a window has more, so split the window.
The pure functions are imported by tests/test_ci_benchmark.py.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

API = "https://api.github.com"
PUSH_EVENTS = frozenset({"push", "workflow_dispatch"})
DEFAULT_EXCLUDE = frozenset({"ci-probe.yml"})
RUN_LIST_LIMIT = 1000
KINDS = ("pool", "github-hosted")
CLASSES = ("push", "pr")


@dataclass(frozen=True)
class JobSample:
    kind: str
    klass: str
    outcome: str
    queue_seconds: float | None
    duration_seconds: float | None


def runner_kind(labels: list[str], repo: str, prefix: str) -> str:
    name = repo.split("/", 1)[1]
    scale_sets = {f"{prefix}{name}-push", f"{prefix}{name}-pr"}
    return "pool" if len(labels) == 1 and labels[0] in scale_sets else "github-hosted"


def event_class(event: str) -> str:
    return "push" if event in PUSH_EVENTS else "pr"


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def runner_took(job: dict) -> bool:
    """Same as ghrest.Job.RunnerTook in ci-scheduler."""
    if not job.get("started_at") or not job.get("created_at"):
        return False
    if not job.get("runner_id") and not job.get("runner_name"):
        return False
    return job.get("status") in ("in_progress", "completed")


def workflow_file(path: str) -> str:
    """The workflow's file name, without the @<ref> GitHub may append to a run's path."""
    return os.path.basename(path.split("@", 1)[0])


def job_sample(job: dict, run: dict, repo: str, prefix: str) -> JobSample:
    created, started, completed = (
        _time(job.get(k)) for k in ("created_at", "started_at", "completed_at")
    )
    conclusion = job.get("conclusion")
    queue = duration = None
    if conclusion == "skipped":
        outcome = "skipped"
    elif not runner_took(job):
        outcome = "cancelled_before_start" if conclusion == "cancelled" else "incomplete"
    else:
        queue = (started - created).total_seconds()
        if completed:
            duration = (completed - started).total_seconds()
        outcome = "measured" if duration is not None else "incomplete"
    return JobSample(
        kind=runner_kind(job.get("labels") or [], repo, prefix),
        klass=event_class(run.get("event", "")),
        outcome=outcome,
        queue_seconds=queue,
        duration_seconds=duration,
    )


def describe(values: list[float]) -> dict:
    """Count, p50 and p95 by the nearest-rank method (no interpolation)."""
    if not values:
        return {"count": 0, "p50": None, "p95": None}
    ordered = sorted(values)

    def rank(q: float) -> float:
        return ordered[max(1, math.ceil(q * len(ordered))) - 1]

    return {"count": len(ordered), "p50": rank(0.5), "p95": rank(0.95)}


def billed_minutes(durations: Iterable[float]) -> int:
    return sum(math.ceil(d / 60) for d in durations)


def summarize(
    runs: Iterable[tuple[dict, list[dict]]], repo: str, prefix: str, exclude: frozenset[str]
) -> dict:
    samples: list[JobSample] = []
    excluded = 0
    for run, jobs in runs:
        if workflow_file(run.get("path", "")) in exclude:
            excluded += 1
            continue
        samples += [job_sample(job, run, repo, prefix) for job in jobs]
    groups = []
    for kind in KINDS:
        for klass in CLASSES:
            mine = [s for s in samples if s.kind == kind and s.klass == klass]
            groups.append(
                {
                    "kind": kind,
                    "class": klass,
                    "queue_seconds": describe(
                        [s.queue_seconds for s in mine if s.queue_seconds is not None]
                    ),
                    "duration_seconds": describe(
                        [s.duration_seconds for s in mine if s.duration_seconds is not None]
                    ),
                    **{
                        o: sum(s.outcome == o for s in mine)
                        for o in ("cancelled_before_start", "skipped", "incomplete")
                    },
                }
            )

    def minutes(kind: str) -> int:
        return billed_minutes(
            s.duration_seconds for s in samples if s.kind == kind and s.duration_seconds is not None
        )

    return {
        "repo": repo,
        "jobs": len(samples),
        "excluded_runs": excluded,
        "groups": groups,
        "pool_billed_minutes": minutes("pool"),
        "hosted_billed_minutes": minutes("github-hosted"),
    }


def public_json(summary: dict, label: str) -> dict:
    return {**summary, "repo": label}


def _seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def render_markdown(summary: dict, label: str) -> str:
    lines = [
        f"Repository: {label}. Jobs: {summary['jobs']}. "
        f"Excluded runs (probe): {summary['excluded_runs']}.",
        "",
        "| Runner | Class | Queue n | Queue p50 s | Queue p95 s | Duration n | Duration p50 s "
        "| Duration p95 s | Cancelled before start | Skipped | Incomplete |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for g in summary["groups"]:
        q, d = g["queue_seconds"], g["duration_seconds"]
        lines.append(
            f"| {g['kind']} | {g['class']} | {q['count']} | {_seconds(q['p50'])} | "
            f"{_seconds(q['p95'])} | {d['count']} | {_seconds(d['p50'])} | "
            f"{_seconds(d['p95'])} | {g['cancelled_before_start']} | {g['skipped']} | "
            f"{g['incomplete']} |"
        )
    lines += [
        "",
        f"Pool job minutes, each job rounded up to a whole minute: "
        f"{summary['pool_billed_minutes']}.",
        f"GitHub-hosted job minutes, each job rounded up: {summary['hosted_billed_minutes']}.",
    ]
    return "\n".join(lines)


def _get(token: str) -> Callable[[str, dict], dict]:
    def get(path: str, params: dict) -> dict:
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    return get


def _pages(get: Callable[[str, dict], dict], path: str, key: str, params: dict) -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        body = get(path, {**params, "per_page": 100, "page": page})
        batch = body.get(key) or []
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def fetch(
    get: Callable[[str, dict], dict], repo: str, since: str, until: str
) -> list[tuple[dict, list[dict]]]:
    params = {"created": f"{since}..{until}", "status": "completed"}
    first = get(f"/repos/{repo}/actions/runs", {**params, "per_page": 1})
    if first.get("total_count", 0) > RUN_LIST_LIMIT:
        print(
            f"warning: {first['total_count']} runs in the window; the API returns at most "
            f"{RUN_LIST_LIMIT}. Split the window.",
            file=sys.stderr,
        )
    runs = _pages(get, f"/repos/{repo}/actions/runs", "workflow_runs", params)
    return [
        (
            run,
            _pages(
                get, f"/repos/{repo}/actions/runs/{run['id']}/jobs", "jobs", {"filter": "latest"}
            ),
        )
        for run in runs
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repo", help="OWNER/NAME")
    parser.add_argument("--since", required=True, help="start date, YYYY-MM-DD")
    parser.add_argument("--until", required=True, help="end date, YYYY-MM-DD (inclusive)")
    parser.add_argument(
        "--label",
        default="repository",
        help="name printed instead of the repository (default: repository)",
    )
    parser.add_argument(
        "--scale-set-prefix", default="", help="the listener's scaleSetPrefix (default: empty)"
    )
    parser.add_argument(
        "--exclude-workflow",
        action="append",
        default=None,
        help="workflow file name to leave out; repeatable (default: ci-probe.yml)",
    )
    parser.add_argument("--json", help="also write the numbers to this file")
    args = parser.parse_args(argv)
    if args.repo.count("/") != 1:
        parser.error("repo must be OWNER/NAME")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Set GH_TOKEN (for example GH_TOKEN=$(gh auth token)).", file=sys.stderr)
        return 2
    exclude = frozenset(args.exclude_workflow) if args.exclude_workflow else DEFAULT_EXCLUDE
    runs = fetch(_get(token), args.repo, args.since, args.until)
    summary = summarize(runs, args.repo, args.scale_set_prefix, exclude)
    print(render_markdown(summary, args.label))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as out:
            json.dump(public_json(summary, args.label), out, indent=2)
            out.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
