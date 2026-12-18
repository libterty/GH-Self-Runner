"""QoS：觀測元件是 Guaranteed，共用池的 Pod 是 Burstable，兩邊都把 requests 與 limits 寫齊。

Kubernetes 要 Pod 是 Guaranteed，Pod 裡每個 container 與 init container 的 cpu 與 memory 都要
requests == limits。所以光看 values 的 resources 不夠，要 render 出 chart 實際產生的 Pod，連 chart
自己注入的 sidecar（Alloy 的 config-reloader、Grafana 的 dashboard 與告警 sidecar）與
init container 一起查。

共用池（runner、listener、探測）刻意是 Burstable：requests 比 limits 低，節點吃緊時 kubelet 先拖慢、
先逐出它們（k3s 的 Memory QoS 只對非 Guaranteed 的 Pod 寫 memory.high）。runner Pod 由 listener 依
ci-scheduler/internal/kube/pod.go 建，這裡讀 pod_test.go 鎖住的 golden 檔；listener 與探測 render
roles/github_runner 的模板。

觀測元件的 render 借用 test_lgtm_charts 的 fixture
（helm pull versions.yml 釘的 chart、核對 sha256）。
需要 helm 與外網：本機沒有 helm 時整個檔案略過（test_lgtm_charts 在 import 時就略過），
CI（CI=true）沒有或下載不到就失敗，略過不能當成通過。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from helpers import ROOT, group_vars, render_docs
from test_lgtm_charts import RELEASES as LGTM_RELEASES

# charts 與 rendered 是 pytest 的 fixture：import 進來才找得到
from test_lgtm_charts import Rendered, charts, rendered  # noqa: F401

Doc = dict[str, Any]
GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"

# 例外清單：觀測元件裡改不了 requests == limits 的 container，一筆一個理由。
# key 是 (helm release, 工作負載, container)。空的就是全部都做到了；
# 加一筆之前要先確認 chart 真的沒有欄位可以設。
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
    """一個工作負載的 Pod 範本：來源、名稱、container 與 init container 的 resources。"""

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
    """不是 Guaranteed 的地方：cpu 或 memory 沒有同時設 requests 與 limits，或兩者不相等。"""
    found = []
    for pod in pods:
        for kind, group in (("container", pod.containers), ("init", pod.init_containers)):
            for name, resources in group.items():
                requests, limits = resources.get("requests", {}), resources.get("limits", {})
                for key, parse in (("cpu", _cpu_m), ("memory", _memory_mi)):
                    if key not in requests or key not in limits:
                        reason = f"{kind} 的 {key} 沒有同時設 requests 與 limits"
                    elif parse(requests[key]) != parse(limits[key]):
                        reason = (
                            f"{kind} 的 {key} requests {requests[key]} 不等於 limits {limits[key]}"
                        )
                    else:
                        continue
                    found.append((pod.source, pod.name, name, reason))
    return found


# ---------------------------------------------------------------------------
# 觀測元件：Guaranteed（helm render）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def observability_pods(rendered: dict[str, Rendered]) -> list[Pod]:  # noqa: F811
    found: list[Pod] = []
    for release in LGTM_RELEASES:
        found += _pods_of(release, rendered[release].docs)
    return found


def test_the_render_covers_every_observability_release(observability_pods: list[Pod]) -> None:
    """樣本數檢查：什麼都沒 render 出來時，下面的差集也是空的，看起來跟全部通過一樣。"""
    containers = sum(len(p.containers) + len(p.init_containers) for p in observability_pods)
    print(f"{len(observability_pods)} 個工作負載、{containers} 個 container（含 init）")
    assert {p.source for p in observability_pods} == set(LGTM_RELEASES)
    assert len(observability_pods) >= 3
    # Alloy 的 config-reloader 與 Grafana 的兩個 sidecar（原生 sidecar，在 initContainers 裡）
    # 是 chart 注入的，也要算進來：Loki、Grafana、Alloy、reloader、兩個 sidecar 共 6 個
    assert containers >= 6


def test_every_observability_container_has_requests_equal_to_limits(
    observability_pods: list[Pod],
) -> None:
    found = _violations(observability_pods)
    unlisted = [v for v in found if (v[0], v[1], v[2]) not in EXCEPTIONS]
    print(f"違反 {len(found)} 筆，其中 {len(found) - len(unlisted)} 筆在例外清單")
    assert not unlisted, "\n".join(" / ".join(v) for v in unlisted)


def test_every_exception_is_still_needed(observability_pods: list[Pod]) -> None:
    needed = {(v[0], v[1], v[2]) for v in _violations(observability_pods)}
    stale = sorted(set(EXCEPTIONS) - needed)
    assert not stale, f"例外清單裡這些已經不違反了，請刪掉：{stale}"
    assert all(reason.strip() for reason in EXCEPTIONS.values())


# ---------------------------------------------------------------------------
# 共用池：Burstable，三種資源都寫齊（quota 會拒絕沒寫的 Pod）
# ---------------------------------------------------------------------------


def _runner_vars() -> dict[str, Any]:
    return {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("github_runner.yml"),
        "playbook_dir": "/repo",
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_tools_image": "gh-self-runner-tools:0123456789ab",
        "github_runner_node_ip": "192.0.2.10",
        "github_runner_listener_pat_sha256": "0" * 64,
    }


def _pool_pods() -> list[Pod]:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["pod"]
    found = list(_pods_of("runner", [golden]))
    for template in ("ci-listener.yaml.j2", "ci-probe.yaml.j2"):
        found += _pods_of("static", render_docs("github_runner", template, **_runner_vars()))
    return found


def test_the_pool_pods_are_the_runner_the_listener_and_the_probe() -> None:
    names = sorted(p.name for p in _pool_pods())
    assert names == ["CronJob/ci-probe", "Deployment/ci-listener", "Pod/runner-abc12"]


@pytest.mark.parametrize("name", ["Pod/runner-abc12", "Deployment/ci-listener", "CronJob/ci-probe"])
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
    # requests 比 limits 低：節點吃緊時共用池先讓（觀測元件是 Guaranteed）
    assert _violations([pod]), f"{name} 變成 Guaranteed 了"


def test_the_runner_pod_resources_are_the_ones_group_vars_declare() -> None:
    """pod.go 的值從 group_vars 抄過去（那邊的註解寫著先改 group_vars）。

    兩邊要一樣，quota 才算得對。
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
