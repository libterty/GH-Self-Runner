"""roles/kube/tasks/apply.yml: every caller uses the same variables and directory, and no manifest
content gets mixed together.

The caller first renders the template with set_fact, then passes it here with include_role; it is
written to infra_deploy_dir/manifests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from helpers import (
    ROLES,
    argv_text,
    group_vars,
    include_role_args,
    jinja_env,
    load_yaml,
    module_of,
    pool_vars,
    render_docs,
    render_template,
    tasks_in,
    when_holds,
)

APPLY = ROLES / "kube" / "tasks" / "apply.yml"
DEFAULTS = ROLES / "kube" / "defaults" / "main.yml"
# The three flags diff and apply must share (server-side apply, see docs/spec/k3s-host.md)
SSA_FLAGS = "--server-side --force-conflicts --field-manager={{ kube_field_manager }}"
# The API server rejects a single object above roughly this many bytes of JSON (etcd request
# limit is 1.5 MiB; server-side apply also stores managedFields), so stay well below it
MAX_OBJECT_BYTES = 200_000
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
        f"k3s kubectl apply {SSA_FLAGS} --filename "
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
    assert argv_text(diff) == f"k3s kubectl diff {SSA_FLAGS} --filename -"
    assert diff["ansible.builtin.command"]["stdin"] == "{{ kube_manifest }}"
    assert diff["check_mode"] is False
    assert diff["changed_when"] is False
    # kubectl diff: 0 means no difference, 1 means a difference, greater than 1 is an error
    failed = jinja_env().compile_expression(diff["failed_when"])
    outcomes = [
        failed(kube_diff={"rc": rc, "stderr": ""}, ansible_check_mode=False) for rc in (0, 1, 2)
    ]
    assert outcomes == [False, False, True]
    clean = {"stdout": ""}
    reachable = {"kube_cluster_reachable": True, "kube_client_side_state": clean}
    assert when_holds(apply_task, **reachable, kube_diff={"rc": 1})
    assert not when_holds(apply_task, **reachable, kube_diff={"rc": 0})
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
    state = {"skipped": True}
    reachable = False
    assert (
        when_holds(
            apply_task,
            kube_cluster_reachable=reachable,
            kube_diff=skipped,
            kube_client_side_state=state,
        )
        is False
    )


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


def test_diff_and_apply_share_one_field_manager_that_is_not_kubectl() -> None:
    """With the default manager `kubectl`, `diff --server-side` reports a difference forever on
    objects that still carry the client-side last-applied annotation (the API server keeps
    syncing it), so every run would apply and report changed. A dedicated manager does not."""
    manager = load_yaml(DEFAULTS)["kube_field_manager"]
    assert manager == "gh-self-runner"
    assert manager not in {"kubectl", "kubectl-client-side-apply"}
    for task in (_named("Compare with the cluster the manifest"), _named("Apply the manifest")):
        assert argv_text(task).count("--field-manager={{ kube_field_manager }}") == 1
        # Without --force-conflicts the diff fails on fields kubectl-client-side-apply still owns
        assert "--server-side" in argv_text(task) and "--force-conflicts" in argv_text(task)
    assert jinja_env().from_string("{{ kube_field_manager }}").render(kube_field_manager=manager)


LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


def test_migration_check_reads_the_live_objects_and_only_reads() -> None:
    """kubectl diff returns 0 for an object whose content did not change, even when the live object
    is still owned by kubectl-client-side-apply. The migration check reads the last-applied
    annotation instead (server-side apply removes it, so it is the marker of the old state)."""
    names = [t["name"] for t in _tasks()]
    diff = _named("Compare with the cluster the manifest")
    read = _named("Find out whether the live objects still carry client-side apply state")
    apply_task = _named("Apply the manifest")
    assert names.index(diff["name"]) < names.index(read["name"]) < names.index(apply_task["name"])
    jsonpath = (
        "{.items[*].metadata.annotations.kubectl\\.kubernetes\\.io/last-applied-configuration}"
        "{.metadata.annotations.kubectl\\.kubernetes\\.io/last-applied-configuration}"
    )
    # `get -f` on several documents returns a List and on one document the object itself, so the
    # path covers both shapes; this run's content goes through stdin like the diff
    assert argv_text(read) == (
        f"k3s kubectl get --filename - --ignore-not-found --output jsonpath={jsonpath}"
    )
    assert read["ansible.builtin.command"]["stdin"] == "{{ kube_manifest }}"
    assert read["check_mode"] is False and read["changed_when"] is False
    # Only when the diff found nothing: a difference applies anyway, and rc 2 (--check, namespace
    # or CRD not created yet) means the objects do not exist
    assert when_holds(read, kube_cluster_reachable=True, kube_diff={"rc": 0})
    assert not when_holds(read, kube_cluster_reachable=True, kube_diff={"rc": 1})
    assert not when_holds(read, kube_cluster_reachable=True, kube_diff={"rc": 2})
    assert not when_holds(read, kube_cluster_reachable=False, kube_diff={"skipped": True})


def _applies(diff_rc: int | None, annotation: str | None, reachable: bool = True) -> bool:
    """Whether the apply task runs, given the diff exit code and the migration read's stdout
    (None: the read did not run)."""
    apply_task = _named("Apply the manifest")
    diff: dict[str, Any] = {"skipped": True} if diff_rc is None else {"rc": diff_rc}
    read: dict[str, Any] = {"skipped": True} if annotation is None else {"stdout": annotation}
    return when_holds(
        apply_task, kube_cluster_reachable=reachable, kube_diff=diff, kube_client_side_state=read
    )


def test_apply_runs_when_the_diff_is_clean_but_an_object_still_has_client_side_state() -> None:
    assert _applies(0, '{"apiVersion":"v1"}') is True
    assert _applies(0, '{"a":1} {"b":2}') is True


def test_apply_does_not_run_when_the_diff_is_clean_and_no_annotation_is_left() -> None:
    """The second run after a migration: nothing to apply, so changed=0."""
    assert _applies(0, "") is False
    assert _applies(0, "\n") is False


def test_apply_still_runs_on_a_difference_without_reading_the_annotation() -> None:
    assert _applies(1, None) is True
    assert _applies(2, None) is False
    assert _applies(None, None, reachable=False) is False


def test_dry_run_reports_a_pending_migration_without_applying() -> None:
    """Under --check the apply is skipped by Ansible like any other; the migration is reported by a
    warning naming the manifest."""
    warn = _named("Warn that the manifest still has client-side apply state")
    assert module_of(warn) == "ansible.builtin.debug"
    msg = warn["ansible.builtin.debug"]["msg"]
    assert "[WARNING] --check" in msg and "{{ kube_manifest_name }}" in msg
    kwargs: dict[str, Any] = {"kube_cluster_reachable": True, "kube_diff": {"rc": 0}}
    pending = {"stdout": '{"a":1}'}
    clean = {"stdout": ""}
    skipped = {"skipped": True}
    run = {**kwargs, "ansible_check_mode": False}
    assert when_holds(warn, **run, kube_client_side_state=pending) is False
    check = {**kwargs, "ansible_check_mode": True}
    assert when_holds(warn, **check, kube_client_side_state=pending) is True
    assert when_holds(warn, **check, kube_client_side_state=clean) is False
    assert when_holds(warn, **check, kube_client_side_state=skipped) is False


def _manifest_vars() -> dict[str, Any]:
    return {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
        **pool_vars(),
        "github_runner_alert_uids": ["a"],
        "github_runner_tools_image": "gh-self-runner-tools:t",
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_node_ip": "192.0.2.10",
        "github_runner_listener_pat_sha256": "0" * 64,
        "role_path": str(ROLES / "github_runner"),
    }


def test_every_rendered_manifest_object_stays_below_the_size_limit() -> None:
    """Server-side apply stores managedFields next to the object, so a large ConfigMap (the
    dashboard) is the one that would hit the limit first. Complements MAX_DASHBOARD_BYTES."""
    variables = _manifest_vars()

    def lookup(kind: str, path: str) -> str:
        if kind == "ansible.builtin.template":
            return render_template("github_runner", path, **variables).rstrip("\n")
        return Path(path).read_text(encoding="utf-8").rstrip("\n")

    templates = [
        (role, template.name)
        for role in ("github_runner", "observability_fs")
        for template in sorted((ROLES / role / "templates").glob("*.yaml.j2"))
        # Helm values and Grafana provisioning (the alerts travel inside the ConfigMap), not
        # applied manifests
        if template.name
        not in {"alloy.yaml.j2", "grafana.yaml.j2", "loki.yaml.j2", "ci-runner-alerts.yaml.j2"}
    ]
    sizes: dict[str, int] = {}
    for role, name in templates:
        for doc in render_docs(role, name, **variables, lookup=lookup):
            key = f"{name}:{doc['kind']}/{doc['metadata']['name']}"
            sizes[key] = len(json.dumps(doc).encode("utf-8"))
    largest = max(sizes, key=lambda k: sizes[k])
    print(f"manifest objects checked: {len(sizes)}, largest: {largest} = {sizes[largest]} bytes")
    assert len(sizes) > 0
    assert any(k.startswith("ci-grafana.yaml.j2:ConfigMap") for k in sizes), "dashboard and alerts"
    assert any(k.startswith("ci-runner-admission") for k in sizes), "admission"
    too_big = {k: v for k, v in sizes.items() if v >= MAX_OBJECT_BYTES}
    assert too_big == {}
