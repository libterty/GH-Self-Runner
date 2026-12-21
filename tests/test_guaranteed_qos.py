"""QoS: the observability components are Guaranteed, the shared pool's Pods are Burstable, and both
sides set requests and limits in full.

Kubernetes makes a Pod Guaranteed only if every container and init container in the Pod has cpu and
memory with
requests == limits. So looking at the values' resources is not enough: render the Pods the chart
really produces, and check the
sidecars the chart injects itself (Alloy's config-reloader, Grafana's dashboard and alert sidecars)
and the
init containers together.

The shared pool (runner, listener, reconcile) is deliberately Burstable: requests are lower than
limits, so when the node is tight the kubelet slows and
evicts them first (k3s Memory QoS writes memory.high only for non-Guaranteed Pods). The runner Pod
is built by the listener from
ci-scheduler/internal/kube/pod.go, so this reads the golden file locked by pod_test.go; the listener
and reconcile render
the templates of roles/github_runner.

The observability render borrows the fixtures of test_lgtm_charts
(helm pull the chart pinned in versions.yml, verify sha256).
It needs helm and the internet: when helm is absent locally the whole file is skipped
(test_lgtm_charts skips at import time),
and on CI (CI=true) a missing helm or a failed download fails the test, so a skip cannot count as a
pass.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from helpers import ROOT, group_vars, pool_vars, render_docs
from test_lgtm_charts import RELEASES as LGTM_RELEASES

# charts and rendered are pytest fixtures: they are found only when imported
from test_lgtm_charts import Rendered, charts, rendered  # noqa: F401

Doc = dict[str, Any]
GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"

# Exception list: containers in the observability components where requests == limits cannot be set,
# one reason per entry.
# The key is (helm release, workload, container). Empty means all are done;
# before adding an entry, first confirm the chart really has no field to set it.
EXCEPTIONS: dict[tuple[str, str, str], str] = {}


def _cpu_m(value: str | int) -> float:
    text = str(value)
    return float(text[:-1]) if text.endswith("m") else float(text) * 1000


def _memory_mi(value: str | int) -> float:
    text = str(value)
    for suffix, factor in (("Ki", 1 / 1024), ("Mi", 1), ("Gi", 1024), ("Ti", 1024**2)):
        if text.endswith(suffix):
            return float(text[: -len(suffix)]) * factor
    return float(text) / 1024**2


@dataclass(frozen=True)
class Pod:
    """The Pod template of one workload: source, name, and the resources of its containers and init
    containers."""

    source: str
    name: str
    containers: dict[str, Doc] = field(default_factory=dict)
    init_containers: dict[str, Doc] = field(default_factory=dict)


def _pod_spec(doc: Doc) -> Doc | None:
    if doc["kind"] in {"Deployment", "StatefulSet", "DaemonSet"}:
        return dict(doc["spec"]["template"]["spec"])
    if doc["kind"] == "CronJob":
        return dict(doc["spec"]["jobTemplate"]["spec"]["template"]["spec"])
    if doc["kind"] == "Pod":
        return dict(doc["spec"])
    return None


def _pods_of(source: str, docs: list[Doc]) -> Iterator[Pod]:
    for doc in docs:
        spec = _pod_spec(doc)
        if spec is None:
            continue
        yield Pod(
            source=source,
            name=f"{doc['kind']}/{doc['metadata']['name']}",
            containers={c["name"]: c.get("resources", {}) for c in spec.get("containers", [])},
            init_containers={
                c["name"]: c.get("resources", {}) for c in spec.get("initContainers", [])
            },
        )


def _violations(pods: list[Pod]) -> list[tuple[str, str, str, str]]:
    """Places that are not Guaranteed: cpu or memory without both requests and limits set, or the
    two not equal."""
    found = []
    for pod in pods:
        for kind, group in (("container", pod.containers), ("init", pod.init_containers)):
            for name, resources in group.items():
                requests, limits = resources.get("requests", {}), resources.get("limits", {})
                for key, parse in (("cpu", _cpu_m), ("memory", _memory_mi)):
                    if key not in requests or key not in limits:
                        reason = f"{kind} {key} does not set both requests and limits"
                    elif parse(requests[key]) != parse(limits[key]):
                        reason = (
                            f"{kind} {key} requests {requests[key]} "
                            f"does not equal limits {limits[key]}"
                        )
                    else:
                        continue
                    found.append((pod.source, pod.name, name, reason))
    return found


# ---------------------------------------------------------------------------
# Observability components: Guaranteed (helm render)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def observability_pods(rendered: dict[str, Rendered]) -> list[Pod]:  # noqa: F811
    found: list[Pod] = []
    for release in LGTM_RELEASES:
        found += _pods_of(release, rendered[release].docs)
    return found


def test_the_render_covers_every_observability_release(observability_pods: list[Pod]) -> None:
    """Sample count check: if nothing was rendered, the set difference below is empty too and looks
    the same as everything passing."""
    containers = sum(len(p.containers) + len(p.init_containers) for p in observability_pods)
    print(f"{len(observability_pods)} workloads, {containers} containers (including init)")
    assert {p.source for p in observability_pods} == set(LGTM_RELEASES)
    assert len(observability_pods) >= 3
    # Alloy's config-reloader and Grafana's two sidecars (native sidecars, in initContainers)
    # are injected by the chart and must be counted too: Loki, Grafana, Alloy, the reloader and two
    # sidecars, 6 in total
    assert containers >= 6


def test_every_observability_container_has_requests_equal_to_limits(
    observability_pods: list[Pod],
) -> None:
    found = _violations(observability_pods)
    unlisted = [v for v in found if (v[0], v[1], v[2]) not in EXCEPTIONS]
    print(
        f"{len(found)} violations, of which {len(found) - len(unlisted)} are in the exception list"
    )
    assert not unlisted, "\n".join(" / ".join(v) for v in unlisted)


def test_every_exception_is_still_needed(observability_pods: list[Pod]) -> None:
    needed = {(v[0], v[1], v[2]) for v in _violations(observability_pods)}
    stale = sorted(set(EXCEPTIONS) - needed)
    assert not stale, f"these exception list entries no longer violate, remove them: {stale}"
    assert all(reason.strip() for reason in EXCEPTIONS.values())


# ---------------------------------------------------------------------------
# Shared pool: Burstable, with all three resources set (the quota rejects a Pod that does not set
# them)
# ---------------------------------------------------------------------------


def _runner_vars() -> dict[str, Any]:
    return {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "playbook_dir": "/repo",
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_tools_image": "gh-self-runner-tools:0123456789ab",
        "github_runner_node_ip": "192.0.2.10",
        "github_runner_listener_pat_sha256": "0" * 64,
    }


def _pool_pods() -> list[Pod]:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["pod"]
    found = list(_pods_of("runner", [golden]))
    for template in ("ci-listener.yaml.j2", "ci-reconcile.yaml.j2"):
        found += _pods_of("static", render_docs("github_runner", template, **_runner_vars()))
    return found


def test_the_pool_pods_are_the_runner_the_listener_and_the_reconcile_job() -> None:
    names = sorted(p.name for p in _pool_pods())
    assert names == ["CronJob/ci-reconcile", "Deployment/ci-listener", "Pod/runner-abc12"]


@pytest.mark.parametrize(
    "name", ["Pod/runner-abc12", "Deployment/ci-listener", "CronJob/ci-reconcile"]
)
def test_every_pool_container_sets_all_three_resources_and_stays_burstable(name: str) -> None:
    (pod,) = [p for p in _pool_pods() if p.name == name]
    assert pod.containers
    for container, resources in {**pod.containers, **pod.init_containers}.items():
        for side in ("requests", "limits"):
            assert set(resources.get(side, {})) >= {"cpu", "memory", "ephemeral-storage"}, (
                name,
                container,
                side,
            )
    # requests are lower than limits: when the node is tight the shared pool yields first (the
    # observability components are Guaranteed)
    assert _violations([pod]), f"{name} became Guaranteed"


def test_the_runner_pod_resources_are_the_ones_group_vars_declare() -> None:
    """The values in pod.go are copied from group_vars (the comment there says to change group_vars
    first).

    The two sides must match for the quota to add up correctly.
    """
    (pod,) = [p for p in _pool_pods() if p.name == "Pod/runner-abc12"]
    (resources,) = pod.containers.values()
    declared = group_vars("github_runner.yml")["github_runner_pod_resources"]
    for side in ("requests", "limits"):
        assert _cpu_m(resources[side]["cpu"]) == declared[side]["cpu_millicores"], side
        assert _memory_mi(resources[side]["memory"]) == declared[side]["memory_mib"], side
        assert (
            _memory_mi(resources[side]["ephemeral-storage"])
            == declared[side]["ephemeral_storage_mib"]
        ), side


def test_the_quantity_parsers_agree_on_equivalent_spellings() -> None:
    assert _memory_mi("1Gi") == _memory_mi("1024Mi") == _memory_mi("1048576Ki")
    assert _cpu_m("1") == _cpu_m("1000m") == 1000
    assert _cpu_m("0.5") == 500
    assert re.fullmatch(r"\d+", str(int(_memory_mi("2Gi"))))
