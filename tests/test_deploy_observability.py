"""Preconditions of deploy_observability.yml: when run alone and the order is wrong it must stop
instead of installing halfway.

Read-only checks that k3s is Ready, infra's helm is present, and the manifests and charts
directories under infra_deploy_dir exist
(all left by deploy_k3s.yml). Under --check a failed read only warns: a dry run does not really
install,
so the directories may not exist yet.
Install intent: import lgtm_images first, then unconditionally install Loki, Grafana and Alloy
(observability_fs).
"""

from __future__ import annotations

from typing import Any

import pytest
from helpers import (
    ROOT,
    include_role_args,
    jinja_env,
    module_of,
    playbook_plays,
    render_string,
    when_holds,
)

DEPLOY_OBSERVABILITY = ROOT / "deploy_observability.yml"
Task = dict[str, Any]


def _play() -> dict[str, Any]:
    plays = playbook_plays(DEPLOY_OBSERVABILITY)
    assert len(plays) == 1
    return plays[0]


def _pre() -> list[Task]:
    return _play()["pre_tasks"]


def _named(prefix: str) -> Task:
    matches = [t for t in _pre() if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} matched {len(matches)} times"
    return matches[0]


def test_deploy_observability_runs_as_root_on_every_host() -> None:
    play = _play()
    assert play["hosts"] == "all"
    assert play["become"] is True


def test_deploy_observability_pre_tasks_are_read_only_and_run_in_a_dry_run_too() -> None:
    read_modules = {"ansible.builtin.command", "ansible.builtin.stat"}
    reads = [t for t in _pre() if module_of(t) in read_modules]
    assert len(reads) == 3  # k3s Ready, helm, the two directories
    for task in reads:
        assert task["check_mode"] is False, task["name"]
        if module_of(task) == "ansible.builtin.command":
            assert task["changed_when"] is False, task["name"]
            argv = task["ansible.builtin.command"]["argv"]
            assert argv[:3] == ["k3s", "kubectl", "wait"], "only a read-only wait or get is allowed"
    # pre_tasks contain no module that changes the host
    assert {module_of(t) for t in _pre()} <= {
        "ansible.builtin.command",
        "ansible.builtin.stat",
        "ansible.builtin.set_fact",
        "ansible.builtin.assert",
        "ansible.builtin.debug",
    }


def test_deploy_observability_checks_k3s_helm_and_the_two_directories() -> None:
    ready = _named("Check that k3s is Ready")
    argv = ready["ansible.builtin.command"]["argv"]
    assert "--for=condition=Ready" in argv and "node" in argv
    helm = _named("Look at the helm of GH-Self-Runner")
    assert helm["ansible.builtin.stat"]["path"] == "{{ infra_helm_path }}"
    dirs = _named("Look at the directories")
    assert dirs["loop"] == ["{{ infra_deploy_dir }}/manifests", "{{ infra_deploy_dir }}/charts"]
    assert dirs["ansible.builtin.stat"]["path"] == "{{ item }}"


def _stat(exists: bool = True, **extra: Any) -> dict[str, Any]:
    kinds = {"isreg": True, "isdir": True} if exists else {}
    return {"stat": {"exists": exists, **kinds, **extra}}


def _ready(
    rc: int = 0, helm: dict[str, Any] | None = None, dirs: list[dict[str, Any]] | None = None
) -> bool:
    task = _named("Work out whether deploy_k3s.yml")
    variables = {
        "deploy_observability_k3s_ready": {"rc": rc},
        "deploy_observability_helm": helm or _stat(),
        "deploy_observability_dirs": {"results": dirs if dirs is not None else [_stat(), _stat()]},
    }
    (value,) = task["ansible.builtin.set_fact"].values()
    return render_string(value, **variables).strip() == "True"


def test_deploy_observability_precondition_checks_manifests_and_charts_directories() -> None:
    assert _ready() is True
    assert _ready(rc=1) is False  # k3s did not start (or is not installed at all)
    assert _ready(helm=_stat(exists=False)) is False  # helm has not been copied yet
    assert _ready(helm=_stat(isreg=False)) is False
    assert _ready(dirs=[_stat(exists=False), _stat()]) is False  # manifests was not created
    assert _ready(dirs=[_stat(), _stat(exists=False)]) is False  # charts was not created
    assert _ready(dirs=[_stat(), _stat(isdir=False)]) is False  # it is a file, not a directory


@pytest.mark.parametrize("ready", [True, False])
def test_deploy_observability_stops_for_real_runs_and_only_warns_in_check_mode(ready: bool) -> None:
    stop = _named("Stop when deploy_k3s.yml")
    warn = _named("Warn that deploy_k3s.yml")
    assert module_of(stop) == "ansible.builtin.assert"
    assert module_of(warn) == "ansible.builtin.debug"
    env = jinja_env()
    # Real run: the assert executes, and its condition is exactly ready
    assert when_holds(stop, ansible_check_mode=False)
    holds = all(
        env.compile_expression(expr)(deploy_observability_ready=ready)
        for expr in stop["ansible.builtin.assert"]["that"]
    )
    assert holds is ready
    # --check: the assert does not execute; it becomes a warning when not ready, and says nothing
    # when ready
    assert not when_holds(stop, ansible_check_mode=True)
    assert when_holds(warn, ansible_check_mode=True, deploy_observability_ready=False)
    assert not when_holds(warn, ansible_check_mode=True, deploy_observability_ready=True)
    assert not when_holds(warn, ansible_check_mode=False, deploy_observability_ready=False)


def test_deploy_observability_tells_the_admin_to_run_deploy_k3s_first() -> None:
    stop = _named("Stop when deploy_k3s.yml")
    assert "deploy_k3s.yml" in stop["ansible.builtin.assert"]["fail_msg"]
    warn = _named("Warn that deploy_k3s.yml")
    assert "deploy_k3s.yml" in warn["ansible.builtin.debug"]["msg"]


def test_deploy_observability_prechecks_come_before_any_role() -> None:
    play = _play()
    roles = [include_role_args(t)["name"] for t in play["tasks"]]
    assert roles == ["airgap_images", "observability_fs"]
    names = [t["name"] for t in _pre()]
    # Read first, then decide, finally stop or warn
    reads = ("Check that k3s", "Look at the helm", "Look at the directories")
    read = max(names.index(_named(p)["name"]) for p in reads)
    decide = names.index(_named("Work out whether deploy_k3s.yml")["name"])
    stop = names.index(_named("Stop when deploy_k3s.yml")["name"])
    warn = names.index(_named("Warn that deploy_k3s.yml")["name"])
    assert read < decide < min(stop, warn)


def _roles() -> list[Task]:
    return [t for t in _play()["tasks"] if include_role_args(t)]


def test_the_observability_stack_installs_unconditionally() -> None:
    tasks = _roles()
    (lgtm,) = [t for t in tasks if include_role_args(t)["name"] == "observability_fs"]
    # No condition at all: whether to install does not depend on who owns it, and every run
    # converges to the version pinned in group_vars
    assert "when" not in lgtm
    assert include_role_args(lgtm) == {"name": "observability_fs"}
    # This playbook has no claim or state decision
    text = DEPLOY_OBSERVABILITY.read_text(encoding="utf-8")
    assert "shared_state" not in text


def test_deploy_observability_imports_the_lgtm_images_right_before_installing_them() -> None:
    tasks = _roles()
    names = [include_role_args(t)["name"] for t in tasks]
    index = names.index("observability_fs")
    airgap = tasks[index - 1]
    assert include_role_args(airgap)["name"] == "airgap_images"
    # Import only its own list; the chart's SHA256SUMS verification (chart.yml of observability_fs)
    # uses the airgap_images_sums read in by this import, so it must be the one right before
    assert airgap["vars"] == {"airgap_images_list": "{{ lgtm_images }}"}
    assert "when" not in airgap
