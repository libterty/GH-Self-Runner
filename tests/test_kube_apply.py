"""roles/kube/tasks/apply.yml: every caller uses the same variables and directory, and no manifest
content gets mixed together.

The caller first renders the template with set_fact, then passes it here with include_role; it is
written to infra_deploy_dir/manifests.
"""

from __future__ import annotations

from typing import Any

from helpers import (
    ROLES,
    argv_text,
    include_role_args,
    jinja_env,
    module_of,
    tasks_in,
    when_holds,
)

APPLY = ROLES / "kube" / "tasks" / "apply.yml"
Task = dict[str, Any]


def _tasks() -> list[Task]:
    return tasks_in(APPLY)


def _named(prefix: str) -> Task:
    matches = [t for t in _tasks() if t["name"].startswith(prefix)]
    assert len(matches) == 1, prefix
    return matches[0]


def test_apply_writes_the_manifest_under_infra_deploy_dir_then_applies_that_file() -> None:
    write = _named("Write the manifest file")
    apply_task = _named("Apply the manifest")
    assert module_of(write) == "ansible.builtin.copy"
    copy = write["ansible.builtin.copy"]
    assert copy["content"] == "{{ kube_manifest }}"
    assert copy["dest"] == "{{ infra_deploy_dir }}/manifests/{{ kube_manifest_name }}.yaml"
    # A manifest may carry configuration content, so only root can read it
    assert (copy["owner"], copy["group"], copy["mode"]) == ("root", "root", "0600")
    assert argv_text(apply_task) == (
        "k3s kubectl apply --filename "
        "{{ infra_deploy_dir }}/manifests/{{ kube_manifest_name }}.yaml"
    )


def test_apply_runs_and_reports_changed_only_when_kubectl_diff_finds_a_difference() -> None:
    """Idempotency is decided by kubectl diff, not by apply's output.

    For objects whose defaults the server fills in, such as a PV's claimRef and
    ValidatingAdmissionPolicy, client-side apply
    prints configured every time even though the result applied is exactly the same (seen in a
    second deploy).
    """
    names = [t["name"] for t in _tasks()]
    diff = _named("Compare with the cluster the manifest")
    apply_task = _named("Apply the manifest")
    assert names.index(diff["name"]) < names.index(apply_task["name"])
    # Compare this run's rendered content through stdin: under --check the file is not written, so
    # what is compared is never the old file
    assert argv_text(diff) == "k3s kubectl diff --filename -"
    assert diff["ansible.builtin.command"]["stdin"] == "{{ kube_manifest }}"
    assert diff["check_mode"] is False
    assert diff["changed_when"] is False
    # kubectl diff: 0 means no difference, 1 means a difference, greater than 1 is an error
    failed = jinja_env().compile_expression(diff["failed_when"])
    outcomes = [
        failed(kube_diff={"rc": rc, "stderr": ""}, ansible_check_mode=False) for rc in (0, 1, 2)
    ]
    assert outcomes == [False, False, True]
    assert when_holds(apply_task, kube_cluster_reachable=True, kube_diff={"rc": 1})
    assert not when_holds(apply_task, kube_cluster_reachable=True, kube_diff={"rc": 0})
    assert apply_task["changed_when"] is True


def test_every_caller_passes_both_variables_and_renders_before_including() -> None:
    callers = []
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        for task in tasks_in(path):
            args = include_role_args(task)
            # detect.yml takes no arguments and returns only kube_cluster_reachable
            if args and args["name"] == "kube" and args["tasks_from"] != "detect.yml":
                callers.append((path, task, args))
    print(f"tasks that call kube to apply a manifest: {len(callers)}")
    assert len(callers) >= 3, (
        "at least the observability namespace, NetworkPolicy and dashboard, three in all"
    )
    for path, task, args in callers:
        assert args["tasks_from"] == "apply.yml", path
        assert set(task["vars"]) == {"kube_manifest_name", "kube_manifest"}, path
        # The manifest is always a rendered variable, not a lookup (a lookup is evaluated lazily,
        # see test_include_role.py)
        assert task["vars"]["kube_manifest"].startswith("{{ ")
        assert "lookup(" not in task["vars"]["kube_manifest"], path


def test_apply_is_skipped_by_ansible_in_check_mode_not_by_us() -> None:
    """A command is skipped under --check by default: a dry run does not really change the cluster,
    so check_mode need not and must not be set here."""
    apply_task = _named("Apply the manifest")
    assert "check_mode" not in apply_task


def test_a_dry_run_without_a_cluster_skips_the_diff_and_says_which_manifest() -> None:
    """--check on a clean host: kubectl diff always fails, so skip and warn; apply's condition must
    not read the skipped result."""
    names = [t["name"] for t in _tasks()]
    detect = next(t for t in _tasks() if t.get("ansible.builtin.include_tasks") == "detect.yml")
    diff = _named("Compare with the cluster the manifest")
    warn = _named("Warn that the manifest was not compared")
    apply_task = _named("Apply the manifest")
    assert names.index(detect["name"]) < names.index(diff["name"])
    assert when_holds(diff, kube_cluster_reachable=True) is True
    assert when_holds(diff, kube_cluster_reachable=False) is False
    assert module_of(warn) == "ansible.builtin.debug"
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert "{{ kube_manifest_name }}" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False) is True
    assert when_holds(warn, kube_cluster_reachable=True) is False
    skipped = {"skipped": True}
    assert when_holds(apply_task, kube_cluster_reachable=False, kube_diff=skipped) is False


NS_MISSING = 'Error from server (NotFound): namespaces "monitoring" not found'
CRD_MISSING = (
    'error: resource mapping not found for name: "x" namespace: "monitoring" from "STDIN": '
    'no matches for kind "Widget" in version "example.com/v1"\n'
    "ensure CRDs are installed first"
)


def test_a_dry_run_tolerates_only_a_namespace_or_crd_this_run_would_create() -> None:
    """--check with a cluster: the manifest of a new namespace or new CRD cannot be compared,
    and only a real run creates it.

    kubectl diff returns rc 2 for a namespace that does not exist yet and a CRD that is not
    installed yet.
    Only these two kinds of --check errors are let through; a real run, or any other error, still
    fails.
    """
    diff = _named("Compare with the cluster the manifest")
    failed = jinja_env().compile_expression(diff["failed_when"])
    other = "error: error parsing STDIN: error converting YAML to JSON"
    for stderr in (NS_MISSING, CRD_MISSING):
        assert failed(kube_diff={"rc": 2, "stderr": stderr}, ansible_check_mode=True) is False
        assert failed(kube_diff={"rc": 2, "stderr": stderr}, ansible_check_mode=False) is True
    assert failed(kube_diff={"rc": 2, "stderr": other}, ansible_check_mode=True) is True


def test_a_dry_run_says_which_manifest_waits_for_its_namespace_or_crd() -> None:
    names = [t["name"] for t in _tasks()]
    diff = _named("Compare with the cluster the manifest")
    warn = _named("Warn that the manifest waits for")
    apply_task = _named("Apply the manifest")
    assert names.index(diff["name"]) < names.index(warn["name"]) < names.index(apply_task["name"])
    assert module_of(warn) == "ansible.builtin.debug"
    msg = warn["ansible.builtin.debug"]["msg"]
    assert "[WARNING] --check" in msg and "{{ kube_manifest_name }}" in msg
    reachable = {"kube_cluster_reachable": True}
    assert when_holds(warn, **reachable, kube_diff={"rc": 2, "stderr": NS_MISSING}) is True
    assert when_holds(warn, **reachable, kube_diff={"rc": 1, "stderr": ""}) is False
    assert when_holds(warn, kube_cluster_reachable=False, kube_diff={"skipped": True}) is False
