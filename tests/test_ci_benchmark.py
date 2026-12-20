"""scripts/ci_benchmark.py: queue time, job duration and minutes per runner kind and event class.

Only the pure functions are tested; no test calls the GitHub API.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from typing import Any

import pytest
from helpers import ROOT


def _module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "ci_benchmark", ROOT / "scripts" / "ci_benchmark.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up in sys.modules while the class is being created
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bench = _module()

REPO = "owner/demo"


def _job(
    labels: list[str],
    created: str = "2026-12-19T10:00:00Z",
    started: str | None = "2026-12-19T10:00:30Z",
    completed: str | None = "2026-12-19T10:02:00Z",
    conclusion: str | None = "success",
    runner: str | None = "runner-1",
    status: str | None = None,
) -> dict[str, Any]:
    return {
        "id": 1,
        "labels": labels,
        "created_at": created,
        "started_at": started,
        "completed_at": completed,
        "status": status or ("completed" if completed else "in_progress"),
        "conclusion": conclusion,
        "runner_name": runner,
    }


def _run(event: str, path: str = ".github/workflows/ci.yml") -> dict[str, Any]:
    return {"id": 10, "event": event, "path": path}


@pytest.mark.parametrize(
    ("labels", "kind"),
    [
        (["demo-push"], "pool"),
        (["demo-pr"], "pool"),
        (["ubuntu-latest"], "github-hosted"),
        (["self-hosted", "linux"], "github-hosted"),
        (["other-push"], "github-hosted"),
    ],
)
def test_a_job_is_on_the_pool_only_when_its_label_is_one_of_the_two_scale_sets(labels, kind):
    assert bench.runner_kind(labels, REPO, prefix="") == kind


def test_the_scale_set_prefix_is_part_of_the_name():
    assert bench.runner_kind(["ci-demo-push"], REPO, prefix="ci-") == "pool"
    assert bench.runner_kind(["demo-push"], REPO, prefix="ci-") == "github-hosted"


@pytest.mark.parametrize(
    ("event", "klass"),
    [("push", "push"), ("workflow_dispatch", "push"), ("pull_request", "pr"), ("schedule", "pr")],
)
def test_events_are_grouped_like_the_listener_priority(event, klass):
    """push and workflow_dispatch are priority 0, everything else 1 (docs/spec/ci-runner.md)."""
    assert bench.event_class(event) == klass


def test_queue_and_duration_come_from_the_job_timestamps():
    sample = bench.job_sample(_job(["demo-push"]), _run("push"), REPO, prefix="")
    assert sample.kind == "pool"
    assert sample.klass == "push"
    assert sample.queue_seconds == 30
    assert sample.duration_seconds == 90
    assert sample.outcome == "measured"


@pytest.mark.parametrize(
    ("job", "outcome"),
    [
        (
            _job(
                ["demo-pr"],
                started=None,
                completed="2026-12-19T10:01:00Z",
                conclusion="cancelled",
                runner=None,
            ),
            "cancelled_before_start",
        ),
        (_job(["demo-pr"], conclusion="skipped", runner=None), "skipped"),
        (_job(["demo-pr"], completed=None, conclusion=None), "incomplete"),
    ],
)
def test_jobs_without_both_timings_are_counted_not_measured(job, outcome):
    sample = bench.job_sample(job, _run("pull_request"), REPO, prefix="")
    assert sample.outcome == outcome
    assert sample.duration_seconds is None


@pytest.mark.parametrize(
    ("job", "outcome"),
    [
        # GitHub fills started_at on jobs no runner took (ghrest.Job.RunnerTook)
        (_job(["demo-pr"], conclusion="cancelled", runner=None), "cancelled_before_start"),
        (
            _job(["demo-pr"], completed=None, conclusion=None, runner=None, status="queued"),
            "incomplete",
        ),
        (_job(["demo-pr"], completed=None, conclusion=None, status="queued"), "incomplete"),
    ],
)
def test_a_timestamp_alone_does_not_mean_a_runner_took_the_job(job, outcome):
    sample = bench.job_sample(job, _run("pull_request"), REPO, prefix="")
    assert sample.outcome == outcome
    assert sample.queue_seconds is None
    assert sample.duration_seconds is None


def test_a_job_cancelled_after_a_runner_took_it_is_measured():
    sample = bench.job_sample(
        _job(["demo-pr"], conclusion="cancelled"), _run("pull_request"), REPO, prefix=""
    )
    assert sample.outcome == "measured"
    assert sample.duration_seconds == 90


@pytest.mark.parametrize(
    "path",
    [".github/workflows/ci-probe.yml", ".github/workflows/ci-probe.yml@refs/heads/main"],
)
def test_probe_runs_are_excluded_with_or_without_a_ref_in_the_path(path):
    """GitHub may append @<ref> to a run's path (ghrest.Run.IsProbe strips it)."""
    summary = bench.summarize(
        [(_run("workflow_dispatch", path=path), [_job(["demo-push"])])],
        REPO,
        prefix="",
        exclude=frozenset({"ci-probe.yml"}),
    )
    assert summary["excluded_runs"] == 1
    assert summary["jobs"] == 0


def test_percentiles_use_the_nearest_rank_and_report_the_count():
    stats = bench.describe([float(v) for v in range(1, 101)])
    assert stats == {"count": 100, "p50": 50.0, "p95": 95.0}
    assert bench.describe([]) == {"count": 0, "p50": None, "p95": None}
    assert bench.describe([7.0]) == {"count": 1, "p50": 7.0, "p95": 7.0}


def test_billed_minutes_round_each_job_up():
    """GitHub bills a hosted job in whole minutes, rounded up per job."""
    assert bench.billed_minutes([1, 60, 61, 0]) == 1 + 1 + 2 + 0


def test_the_summary_splits_by_kind_and_class_and_counts_missing_data():
    runs = [
        (
            _run("push"),
            [
                _job(["demo-push"], started="2026-12-19T10:00:10Z"),
                _job(["ubuntu-latest"], started="2026-12-19T10:00:05Z"),
            ],
        ),
        (
            _run("pull_request"),
            [
                _job(["demo-pr"], started=None, conclusion="cancelled", runner=None),
                _job(["demo-pr"], conclusion="skipped", runner=None),
            ],
        ),
        (
            _run("workflow_dispatch", path=".github/workflows/ci-probe.yml"),
            [
                _job(["demo-push"]),
            ],
        ),
    ]
    summary = bench.summarize(runs, REPO, prefix="", exclude=frozenset({"ci-probe.yml"}))
    rows = {(r["kind"], r["class"]): r for r in summary["groups"]}
    assert rows[("pool", "push")]["queue_seconds"]["count"] == 1
    assert rows[("pool", "push")]["queue_seconds"]["p50"] == 10.0
    assert rows[("github-hosted", "push")]["queue_seconds"]["p50"] == 5.0
    assert rows[("pool", "pr")]["cancelled_before_start"] == 1
    assert rows[("pool", "pr")]["skipped"] == 1
    assert rows[("pool", "pr")]["queue_seconds"]["count"] == 0
    assert summary["excluded_runs"] == 1
    assert summary["pool_billed_minutes"] == 2  # 90 s rounds up to 2 minutes


def test_the_report_never_prints_the_repository_name_unless_asked():
    summary = bench.summarize(
        [(_run("push"), [_job(["demo-push"])])], REPO, prefix="", exclude=frozenset()
    )
    text = bench.render_markdown(summary, label="example/repo")
    assert "owner/demo" not in text and "demo-push" not in text
    assert "example/repo" in text
    assert "| pool | push | 1 |" in text
    data = json.dumps(bench.public_json(summary, label="example/repo"))
    assert "owner/demo" not in data
