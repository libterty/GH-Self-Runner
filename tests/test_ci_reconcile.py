"""The reconcile CronJob (ci-reconcile.yaml.j2), reconcile.yml that deploys it, and remove_probe.yml
that deletes the objects of the old probe.

Static checks only: parse after rendering, and evaluate when and expressions with jinja. Whether the
reconcile Pod can really reach GitHub,
whether the PAT's permissions are sufficient, and whether ci-reconcile-egress really blocks, are
only
visible after deploying with real requests
(CLAUDE.md#verification-confidence-levels).
"""

from __future__ import annotations

import json
import re
from typing import Any

from helpers import (
    ROLES,
    ROOT,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    module_of,
    playbook_plays,
    pool_vars,
    render_docs,
    tasks_in,
    when_holds,
)

TASKS = ROLES / "github_runner" / "tasks"
RECONCILE_TASKS = TASKS / "reconcile.yml"
REMOVE_PROBE_TASKS = TASKS / "remove_probe.yml"
TEMPLATES = ROLES / "github_runner" / "templates"
Doc = dict[str, Any]
TOOLS_IMAGE = "gh-self-runner-tools:0123456789ab"
# The budget left for the reconcile Pod after the quota minus 5 runners and the listener
BUDGET_CPU_MILLICORES = 300
BUDGET_MEMORY_MIB = 256


def _vars(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "github_runner_tools_image": TOOLS_IMAGE,
    }
    values.update(overrides)
    return values


def _docs(**overrides: Any) -> dict[str, Doc]:
    docs = render_docs("github_runner", "ci-reconcile.yaml.j2", **_vars(**overrides))
    kinds = [d["kind"] for d in docs]
    assert kinds == ["ServiceAccount", "CronJob"], kinds
    return {d["kind"]: d for d in docs}


def _cronjob(**overrides: Any) -> Doc:
    return _docs(**overrides)["CronJob"]


def _pod(**overrides: Any) -> Doc:
    return _cronjob(**overrides)["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def _container(**overrides: Any) -> Doc:
    (container,) = _pod(**overrides)["containers"]
    return container


def _env(container: Doc) -> dict[str, str]:
    return {e["name"]: e["value"] for e in container.get("env", [])}


# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------


def test_the_reconcile_variables_are_locked() -> None:
    values = group_vars("github_runner.yml")
    assert values["github_runner_reconcile_resources"] == {
        "requests": {"cpu_millicores": 50, "memory_mib": 64, "ephemeral_storage_mib": 16},
        "limits": {"cpu_millicores": 300, "memory_mib": 256, "ephemeral_storage_mib": 64},
    }


def test_the_reconcile_limits_stay_inside_the_budget_left_by_the_quota() -> None:
    limits = group_vars("github_runner.yml")["github_runner_reconcile_resources"]["limits"]
    assert limits["cpu_millicores"] <= BUDGET_CPU_MILLICORES
    assert limits["memory_mib"] <= BUDGET_MEMORY_MIB


def test_the_reconcile_requests_never_exceed_its_limits() -> None:
    resources = group_vars("github_runner.yml")["github_runner_reconcile_resources"]
    for key, value in resources["requests"].items():
        assert value <= resources["limits"][key], key


# ---------------------------------------------------------------------------
# ServiceAccount
# ---------------------------------------------------------------------------


def test_the_service_account_mounts_no_token_and_is_labelled() -> None:
    sa = _docs()["ServiceAccount"]
    assert sa["metadata"]["name"] == "ci-reconcile"
    assert sa["metadata"]["namespace"] == "ci-runners"
    assert sa["automountServiceAccountToken"] is False
    assert sa["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    assert sa["metadata"]["labels"]["app.kubernetes.io/component"] == "reconcile"


# ---------------------------------------------------------------------------
# CronJob
# ---------------------------------------------------------------------------


def test_the_cronjob_runs_every_five_minutes_and_never_overlaps() -> None:
    cron = _cronjob()
    assert cron["metadata"]["name"] == "ci-reconcile"
    assert cron["metadata"]["namespace"] == "ci-runners"
    assert cron["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    spec = cron["spec"]
    assert spec["schedule"] == "*/5 * * * *"
    assert spec["concurrencyPolicy"] == "Forbid"
    assert 1 <= spec["successfulJobsHistoryLimit"] <= 3
    assert 1 <= spec["failedJobsHistoryLimit"] <= 3


def test_a_failed_round_is_not_retried_and_the_deadline_is_fixed() -> None:
    job = _cronjob()["spec"]["jobTemplate"]["spec"]
    assert job["backoffLimit"] == 0
    assert job["activeDeadlineSeconds"] == 240
    # It does not depend on the number of repos any more: nothing waits for a dispatched run
    three = [{"name": n, "url": f"https://github.com/example-org/{n}"} for n in ("a", "b", "c")]
    longer = _cronjob(github_runner_repos=three)["spec"]["jobTemplate"]["spec"]
    assert longer["activeDeadlineSeconds"] == 240
    assert _pod()["restartPolicy"] == "Never"


def test_the_pod_is_labelled_for_reconcile_and_not_selected_by_the_runner_policy() -> None:
    labels = _cronjob()["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "ci-runner"
    assert labels["app.kubernetes.io/component"] == "reconcile"
    assert labels["gh-self-runner/managed-by"] == "gh-self-runner"


def test_the_pod_is_non_root_with_no_token_and_the_low_priority_class() -> None:
    pod = _pod()
    assert pod["serviceAccountName"] == "ci-reconcile"
    assert pod["automountServiceAccountToken"] is False
    assert pod["priorityClassName"] == "ci-runner-low"
    assert pod["enableServiceLinks"] is False
    security = pod["securityContext"]
    assert security["runAsNonRoot"] is True
    assert security["runAsUser"] == security["runAsGroup"] == security["fsGroup"] == 65532
    assert security["seccompProfile"] == {"type": "RuntimeDefault"}
    for forbidden in ("hostNetwork", "hostPID", "hostIPC", "hostPath"):
        assert forbidden not in dump(pod)


def test_the_pod_resolves_dns_only_through_the_public_nameservers() -> None:
    pod = _pod()
    assert pod["dnsPolicy"] == "None"
    assert pod["dnsConfig"]["nameservers"] == ["1.1.1.1", "8.8.8.8"]


def test_the_container_is_hardened() -> None:
    container = _container()
    assert container["name"] == "reconcile"
    assert container["image"] == TOOLS_IMAGE
    assert container["imagePullPolicy"] == "Never"
    assert container["command"] == ["/reconcile"]
    security = container["securityContext"]
    assert security["runAsNonRoot"] is True
    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert security["capabilities"] == {"drop": ["ALL"]}
    assert security["seccompProfile"] == {"type": "RuntimeDefault"}
    assert security.get("privileged") is not True


def test_the_container_resources_are_set_and_inside_the_budget() -> None:
    resources = _container()["resources"]
    limits, requests = resources["limits"], resources["requests"]
    assert limits["cpu"] == "300m"
    assert limits["memory"] == "256Mi"
    assert int(limits["cpu"].removesuffix("m")) <= BUDGET_CPU_MILLICORES
    assert int(limits["memory"].removesuffix("Mi")) <= BUDGET_MEMORY_MIB
    assert limits["ephemeral-storage"] and requests["ephemeral-storage"]
    assert set(requests) == set(limits) == {"cpu", "memory", "ephemeral-storage"}


def test_the_only_secret_is_the_reconcile_pat_as_a_read_only_file() -> None:
    pod = _pod()
    container = _container()
    (secret_volume,) = [v for v in pod["volumes"] if "secret" in v]
    assert secret_volume["secret"]["secretName"] == "ci-reconcile-pat"
    assert secret_volume["secret"]["defaultMode"] == 0o440
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == secret_volume["name"]]
    assert mount["readOnly"] is True
    assert mount["mountPath"] == "/run/ci-reconcile-pat"
    assert _env(container)["GITHUB_TOKEN_FILE"] == "/run/ci-reconcile-pat/token"
    assert "envFrom" not in container
    assert not [e for e in container["env"] if "valueFrom" in e]
    assert "secretKeyRef" not in dump(pod)
    for other in ("ci-listener-pat", "ci-probe-pat"):
        assert other not in dump(pod)


def test_the_writable_path_is_a_small_emptydir() -> None:
    pod = _pod()
    (tmp,) = [v for v in pod["volumes"] if "emptyDir" in v]
    assert tmp["emptyDir"]["sizeLimit"]
    assert {"name": tmp["name"], "mountPath": "/tmp"} in _container()["volumeMounts"]


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


def test_the_period_and_lookback_are_set_explicitly() -> None:
    env = _env(_container())
    assert env["RECONCILE_PERIOD"] == "5m"
    assert env["RECONCILE_LOOKBACK"] == "6h"


def test_there_is_no_probe_environment_left() -> None:
    env = _env(_container())
    assert sorted(env) == [
        "GITHUB_TOKEN_FILE",
        "RECONCILE_LOOKBACK",
        "RECONCILE_PERIOD",
        "RECONCILE_REPOS",
        "RECONCILE_SCALE_SET_PREFIX",
    ]
    assert "PROBE_" not in dump(_pod())


def test_the_scale_set_prefix_has_the_same_value_as_the_listeners() -> None:
    assert _env(_container())["RECONCILE_SCALE_SET_PREFIX"] == ""
    listener = group_vars("github_runner.yml")["github_runner_listener_settings"]
    with_prefix = {**listener, "scaleSetPrefix": "ex-"}
    prefixed = _env(_container(github_runner_listener_settings=with_prefix))
    assert prefixed["RECONCILE_SCALE_SET_PREFIX"] == "ex-"


def test_reconcile_repos_lists_every_repo_as_plain_owner_name() -> None:
    assert _env(_container())["RECONCILE_REPOS"].split(",") == ["example-org/example-repo"]
    repos = [
        {"name": n, "url": f"https://github.com/example-org/{n}"} for n in ("app", "web", "infra")
    ]
    value = _env(_container(github_runner_repos=repos))["RECONCILE_REPOS"]
    assert value.split(",") == ["example-org/app", "example-org/web", "example-org/infra"]
    assert "@" not in value
    assert re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(,[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)*", value
    )


# ---------------------------------------------------------------------------
# reconcile.yml
# ---------------------------------------------------------------------------


def _task(name: str) -> dict[str, Any]:
    (task,) = [t for t in tasks_in(RECONCILE_TASKS) if t["name"] == name]
    return task


def test_it_is_skipped_with_one_line_when_no_pat_is_given() -> None:
    tasks = tasks_in(RECONCILE_TASKS)
    say = _task("Say that reconcile is skipped without a PAT")
    assert module_of(say) == "ansible.builtin.debug"
    assert "[SKIPPED]" in say["ansible.builtin.debug"]["msg"]
    assert when_holds(say, github_runner_probe_pat="")
    assert not when_holds(say, github_runner_probe_pat="github_pat_x")
    guarded = [
        t for t in tasks if t["name"] != say["name"] and not t["name"].startswith(("Ask", "Keep"))
    ]
    assert len(guarded) >= 3
    for task in guarded:
        assert not when_holds(task, github_runner_probe_pat="", ansible_check_mode=False), task[
            "name"
        ]


def test_the_secret_is_not_applied_in_check_mode() -> None:
    secret = _task("Apply the reconcile PAT Secret")
    assert when_holds(secret, github_runner_probe_pat="x", ansible_check_mode=False)
    assert not when_holds(secret, github_runner_probe_pat="x", ansible_check_mode=True)


def test_the_pat_goes_only_through_stdin_and_never_onto_a_command_line() -> None:
    apply = _task("Apply the reconcile PAT Secret")
    command = apply["ansible.builtin.command"]
    assert "github_runner_probe_pat" in command["stdin"]
    assert "github_runner_probe_pat" not in argv_text(apply)
    assert command["argv"][:3] == ["k3s", "kubectl", "apply"]
    assert "--server-side" in command["argv"]


def test_the_secret_manifest_is_named_labelled_and_keyed_as_the_contract_says() -> None:
    stdin = _task("Apply the reconcile PAT Secret")["ansible.builtin.command"]["stdin"]
    rendered = (
        jinja_env()
        .from_string(stdin)
        .render(
            github_runner_probe_pat="github_pat_SECRET",
            github_runner_namespace="ci-runners",
            infra_managed_by="gh-self-runner",
        )
    )
    manifest = json.loads(rendered)
    assert manifest["kind"] == "Secret"
    assert manifest["metadata"]["name"] == "ci-reconcile-pat"
    assert manifest["metadata"]["namespace"] == "ci-runners"
    assert manifest["metadata"]["labels"] == {"gh-self-runner/managed-by": "gh-self-runner"}
    assert manifest["stringData"] == {"token": "github_pat_SECRET"}


def test_every_task_that_touches_the_pat_is_no_log() -> None:
    tasks = tasks_in(RECONCILE_TASKS)
    holders = [
        t
        for t in tasks
        if re.search(
            r"github_runner_probe_pat(?!\w)|probe_pat_input",
            dump({k: v for k, v in t.items() if k != "when"}),
        )
    ]
    names = [t["name"] for t in holders]
    print(f"scanned {len(tasks)} tasks, {len(holders)} touch the PAT: {names}")
    assert names == [
        "Ask for the reconcile PAT",
        "Keep the reconcile PAT that was typed in",
        "Apply the reconcile PAT Secret",
    ]
    assert [t["name"] for t in holders if t.get("no_log") is not True] == []


def test_the_pat_comes_from_the_environment_or_a_silent_prompt() -> None:
    (play,) = playbook_plays(ROOT / "deploy_runner.yml")
    assert "CI_PROBE_PAT" in play["vars"]["github_runner_probe_pat"]
    ask = _task("Ask for the reconcile PAT")
    assert ask["ansible.builtin.pause"]["echo"] is False
    assert ask["no_log"] is True
    assert when_holds(ask, github_runner_probe_pat="", ansible_check_mode=False)
    assert not when_holds(ask, github_runner_probe_pat="x", ansible_check_mode=False)
    assert not when_holds(ask, github_runner_probe_pat="", ansible_check_mode=True)


def test_the_secret_exists_before_the_cronjob() -> None:
    names = [t["name"] for t in tasks_in(RECONCILE_TASKS)]
    assert names.index("Apply the reconcile PAT Secret") < names.index(
        "Apply the reconcile service account and cronjob"
    )


def test_the_cronjob_manifest_is_rendered_to_a_variable_then_applied_by_kube() -> None:
    render = _task("Render the reconcile service account and cronjob")
    assert "ci-reconcile.yaml.j2" in dump(render)
    apply = _task("Apply the reconcile service account and cronjob")
    include = apply["ansible.builtin.include_role"]
    assert (include["name"], include["tasks_from"]) == ("kube", "apply.yml")
    assert "lookup" not in str(apply["vars"]["kube_manifest"])


def test_the_tools_image_record_is_checked_before_use() -> None:
    (check,) = [
        t for t in tasks_in(TASKS / "present.yml") if t["name"] == "Check the tools image name"
    ]
    that = " ".join(check["ansible.builtin.assert"]["that"])
    expression = jinja_env().compile_expression(that)
    base = {"github_runner_tools_image_name": "gh-self-runner-tools"}
    assert expression(**base, github_runner_tools_image="gh-self-runner-tools:0123456789ab")
    assert not expression(**base, github_runner_tools_image="gh-self-runner-tools:latest")
    assert not expression(**base, github_runner_tools_image="other:0123456789ab")


def test_reconcile_yml_is_included_by_present_after_the_listener() -> None:
    present = tasks_in(TASKS / "present.yml")
    names = [t["name"] for t in present]
    include = names.index("Deploy the reconcile CronJob")
    assert names.index("Apply the listener config and Deployment") < include
    assert present[include]["ansible.builtin.include_tasks"] == "reconcile.yml"


def test_the_template_has_no_literal_token_value() -> None:
    text = (TEMPLATES / "ci-reconcile.yaml.j2").read_text(encoding="utf-8")
    assert not re.search(r"github_pat_|ghp_", text)


# ---------------------------------------------------------------------------
# remove_probe.yml
# ---------------------------------------------------------------------------

OLD_OBJECTS = [
    "cronjob/ci-probe",
    "secret/ci-probe-pat",
    "serviceaccount/ci-probe",
    "networkpolicy/ci-probe-egress",
]


def _delete() -> dict[str, Any]:
    deletes = [t for t in tasks_in(REMOVE_PROBE_TASKS) if "delete" in argv_text(t).split()]
    assert len(deletes) == 1
    return deletes[0]


def test_remove_probe_deletes_exactly_the_four_old_objects() -> None:
    argv = _delete()["ansible.builtin.command"]["argv"]
    assert argv[:3] == ["k3s", "kubectl", "delete"]
    assert [a for a in argv if "/" in a] == OLD_OBJECTS
    assert argv[argv.index("--namespace") + 1] == "{{ github_runner_namespace }}"
    assert group_vars("github_runner.yml")["github_runner_namespace"] == "ci-runners"
    assert "--ignore-not-found" in argv
    assert "--cascade=foreground" in argv
    assert "--wait" in argv
    assert "--timeout=120s" in argv


def test_remove_probe_failure_stops_the_deploy_and_reports_changes() -> None:
    task = _delete()
    assert "failed_when" not in task
    assert "ignore_errors" not in task
    assert "stdout" in str(task["changed_when"])
    assert "length" in str(task["changed_when"])


def test_remove_probe_is_skipped_in_check_mode_and_without_a_cluster() -> None:
    task = _delete()
    assert when_holds(task, ansible_check_mode=False, kube_cluster_reachable=True)
    assert not when_holds(task, ansible_check_mode=True, kube_cluster_reachable=True)
    assert not when_holds(task, ansible_check_mode=False, kube_cluster_reachable=False)


def test_remove_probe_runs_before_the_netpol_apply_and_does_not_depend_on_the_pat() -> None:
    present = tasks_in(TASKS / "present.yml")
    names = [t["name"] for t in present]
    include = present[names.index("Remove the old probe objects")]
    assert include["ansible.builtin.include_tasks"] == "remove_probe.yml"
    assert "when" not in include
    assert names.index("Apply the namespace, quota, service account and network policy") < (
        names.index(include["name"])
    )
    assert names.index(include["name"]) < names.index(
        "Apply the listener and reconcile network policies"
    )


# ---------------------------------------------------------------------------
# Removed variables and the binaries
# ---------------------------------------------------------------------------

REMOVED = [
    "github_runner_probe_timeout_minutes",
    "github_runner_probe_skip_window_minutes",
    "github_runner_probe_refs",
    "github_runner_probe_default_ref",
    "github_runner_probe_resources",
    "PROBE_REPOS",
    "PROBE_TIMEOUT",
    "PROBE_SKIP_WINDOW",
    "PROBE_SCALE_SET_PREFIX",
    "PROBE_DEFAULT_REF",
]


def test_the_removed_variables_are_gone_from_group_vars_templates_tasks_and_playbooks() -> None:
    files = [
        *(ROLES / "github_runner").rglob("*.j2"),
        *(ROLES / "github_runner" / "tasks").glob("*.yml"),
        *(ROOT / "group_vars").rglob("*.yml"),
        *(ROOT / "inventories").rglob("*.yml"),
        *ROOT.glob("*.yml"),
    ]
    assert len(files) > 20
    found = [
        (f.name, word) for f in files for word in REMOVED if word in f.read_text(encoding="utf-8")
    ]
    assert found == []


def test_every_command_in_the_templates_is_built_into_the_tools_image_and_back() -> None:
    commands = {
        m
        for f in TEMPLATES.glob("*.j2")
        for m in re.findall(r"command: \[/(\w+)\]", f.read_text(encoding="utf-8"))
    }
    dockerfile = (ROOT / "images" / "ci-tools" / "Dockerfile").read_text(encoding="utf-8")
    built = set(re.findall(r"test -x /out/(\w+)", dockerfile))
    assert commands == {"listener", "reconcile"}
    assert built == commands
