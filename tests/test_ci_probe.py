"""探測 CronJob（ci-probe.yaml.j2）與部署它的 probe.yml。

只做靜態檢查：render 後解析、jinja 求值 when 與運算式。探測 Pod 能不能真的連上 GitHub、
PAT 的權限夠不夠、ci-probe-egress 擋不擋得住，只有部署後打真實請求才看得到
（CLAUDE.md〈驗證信心的層級〉）。
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from helpers import (
    ROLES,
    ROOT,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    module_of,
    playbook_plays,
    render_docs,
    tasks_in,
    when_holds,
)

TASKS = ROLES / "github_runner" / "tasks"
PROBE_TASKS = TASKS / "probe.yml"
Doc = dict[str, Any]
TOOLS_IMAGE = "gh-self-runner-tools:0123456789ab"
# quota 扣掉 5 個 runner 與 listener 之後留給探測 Pod 的預算
BUDGET_CPU_MILLICORES = 300
BUDGET_MEMORY_MIB = 256


def _vars(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("github_runner.yml"),
        "github_runner_tools_image": TOOLS_IMAGE,
    }
    values.update(overrides)
    return values


def _docs(**overrides: Any) -> dict[str, Doc]:
    docs = render_docs("github_runner", "ci-probe.yaml.j2", **_vars(**overrides))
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
# 變數
# ---------------------------------------------------------------------------


def test_the_probe_variables_are_locked() -> None:
    values = group_vars("github_runner.yml")
    assert values["github_runner_probe_resources"] == {
        "requests": {"cpu_millicores": 50, "memory_mib": 64, "ephemeral_storage_mib": 16},
        "limits": {"cpu_millicores": 300, "memory_mib": 256, "ephemeral_storage_mib": 64},
    }
    assert values["github_runner_probe_timeout_minutes"] == 15
    assert values["github_runner_probe_refs"] == {}
    assert values["github_runner_probe_default_ref"] == "main"


def test_the_probe_limits_stay_inside_the_budget_left_by_the_quota() -> None:
    limits = group_vars("github_runner.yml")["github_runner_probe_resources"]["limits"]
    assert limits["cpu_millicores"] <= BUDGET_CPU_MILLICORES
    assert limits["memory_mib"] <= BUDGET_MEMORY_MIB


def test_the_probe_requests_never_exceed_its_limits() -> None:
    resources = group_vars("github_runner.yml")["github_runner_probe_resources"]
    for key, value in resources["requests"].items():
        assert value <= resources["limits"][key], key


# ---------------------------------------------------------------------------
# ServiceAccount
# ---------------------------------------------------------------------------


def test_the_service_account_mounts_no_token_and_is_labelled() -> None:
    sa = _docs()["ServiceAccount"]
    assert sa["metadata"]["name"] == "ci-probe"
    assert sa["metadata"]["namespace"] == "ci-runners"
    assert sa["automountServiceAccountToken"] is False
    assert sa["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    assert sa["metadata"]["labels"]["app.kubernetes.io/component"] == "probe"


# ---------------------------------------------------------------------------
# CronJob
# ---------------------------------------------------------------------------


def test_the_cronjob_runs_every_five_minutes_and_never_overlaps() -> None:
    cron = _cronjob()
    assert cron["metadata"]["name"] == "ci-probe"
    assert cron["metadata"]["namespace"] == "ci-runners"
    assert cron["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    spec = cron["spec"]
    assert spec["schedule"] == "*/5 * * * *"
    assert spec["concurrencyPolicy"] == "Forbid"
    assert 1 <= spec["successfulJobsHistoryLimit"] <= 3
    assert 1 <= spec["failedJobsHistoryLimit"] <= 3


def test_a_failed_round_is_not_retried_and_cannot_run_longer_than_the_worst_case() -> None:
    job = _cronjob()["spec"]["jobTemplate"]["spec"]
    assert job["backoffLimit"] == 0
    # 每個 repo 最壞 15 分鐘逾時加 1 分鐘等刪除；要放得下，再留幾分鐘收尾
    repos = len(group_vars("github_runner.yml")["github_runner_repos"])
    assert job["activeDeadlineSeconds"] >= repos * 16 * 60
    assert job["activeDeadlineSeconds"] <= (repos * 16 + 10) * 60
    # 三個 repo 時同樣放得下（加 repo 不用改這裡）
    three = [{"name": n, "url": f"https://github.com/example-org/{n}"} for n in ("a", "b", "c")]
    longer = _cronjob(github_runner_repos=three)["spec"]["jobTemplate"]["spec"]
    assert longer["activeDeadlineSeconds"] >= 3 * 16 * 60
    assert _pod()["restartPolicy"] == "Never"


def test_the_deadline_follows_the_number_of_repos_and_the_timeout() -> None:
    repos = [
        {"name": f"r{i}", "url": f"https://github.com/o/r{i}", "replicas": 1} for i in range(5)
    ]
    job = _cronjob(github_runner_repos=repos)["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] >= 5 * 16 * 60


def test_the_pod_is_labelled_for_the_probe_and_not_selected_by_the_runner_policy() -> None:
    labels = _cronjob()["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "ci-runner"
    assert labels["app.kubernetes.io/component"] == "probe"
    assert labels["gh-self-runner/managed-by"] == "gh-self-runner"


def test_the_pod_is_non_root_with_no_token_and_the_low_priority_class() -> None:
    pod = _pod()
    assert pod["serviceAccountName"] == "ci-probe"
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
    assert container["name"] == "probe"
    assert container["image"] == TOOLS_IMAGE
    assert container["imagePullPolicy"] == "Never"
    assert container["command"] == ["/probe"]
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


def test_the_pat_is_only_a_read_only_file_mount_never_an_environment_value() -> None:
    pod = _pod()
    container = _container()
    (secret_volume,) = [v for v in pod["volumes"] if "secret" in v]
    assert secret_volume["secret"]["secretName"] == "ci-probe-pat"
    assert secret_volume["secret"]["defaultMode"] == 0o440
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == secret_volume["name"]]
    assert mount["readOnly"] is True
    assert _env(container)["GITHUB_TOKEN_FILE"] == f"{mount['mountPath']}/token"
    assert "envFrom" not in container
    assert not [e for e in container["env"] if "valueFrom" in e]
    assert "secretKeyRef" not in dump(pod)
    assert "ci-listener-pat" not in dump(pod)


def test_the_writable_path_is_a_small_emptydir() -> None:
    pod = _pod()
    (tmp,) = [v for v in pod["volumes"] if "emptyDir" in v]
    assert tmp["emptyDir"]["sizeLimit"]
    assert {"name": tmp["name"], "mountPath": "/tmp"} in _container()["volumeMounts"]


def test_the_skip_window_and_scale_set_prefix_follow_the_variables() -> None:
    """略過窗口預設 10 分鐘；scale set 前綴跟 listener 同一個值，labels 才對得上。"""
    env = _env(_container())
    assert env["PROBE_SKIP_WINDOW"] == "10m"
    assert env["PROBE_SCALE_SET_PREFIX"] == ""
    off = _env(_container(github_runner_probe_skip_window_minutes=0))
    assert off["PROBE_SKIP_WINDOW"] == "0m"
    listener = group_vars("github_runner.yml")["github_runner_listener_settings"]
    with_prefix = {**listener, "scaleSetPrefix": "gc-"}
    prefixed = _env(_container(github_runner_listener_settings=with_prefix))
    assert prefixed["PROBE_SCALE_SET_PREFIX"] == "gc-"


def test_the_timeout_env_matches_the_variable() -> None:
    assert _env(_container())["PROBE_TIMEOUT"] == "15m"
    assert _env(_container(github_runner_probe_timeout_minutes=10))["PROBE_TIMEOUT"] == "10m"


# ---------------------------------------------------------------------------
# PROBE_REPOS
# ---------------------------------------------------------------------------


def test_probe_repos_lists_every_repo_with_its_default_branch() -> None:
    repos = _env(_container())["PROBE_REPOS"].split(",")
    assert repos == ["libterty/floci-bedrock-cli-demo-ci@main"]


def test_probe_repos_uses_the_ref_variable_and_falls_back_to_the_default() -> None:
    repos = [
        {"name": n, "url": f"https://github.com/example-org/{n}"} for n in ("app", "web", "infra")
    ]
    refs = {"app": "dev", "web": "develop"}
    value = _env(
        _container(
            github_runner_repos=repos,
            github_runner_probe_refs=refs,
            github_runner_probe_default_ref="trunk",
        )
    )
    assert value["PROBE_REPOS"].split(",") == [
        "example-org/app@dev",
        "example-org/web@develop",
        "example-org/infra@trunk",
    ]


def test_probe_repos_has_one_entry_per_runner_repo_and_no_stray_characters() -> None:
    value = _env(_container())["PROBE_REPOS"]
    repos = group_vars("github_runner.yml")["github_runner_repos"]
    assert len(value.split(",")) == len(repos)
    assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[A-Za-z0-9_./-]+(,\S+)*", value)
    assert not re.search(r"\s", value)


# ---------------------------------------------------------------------------
# probe.yml
# ---------------------------------------------------------------------------


def _task(name: str) -> dict[str, Any]:
    (task,) = [t for t in tasks_in(PROBE_TASKS) if t["name"] == name]
    return task


def test_the_probe_is_skipped_with_one_line_when_no_pat_is_given() -> None:
    tasks = tasks_in(PROBE_TASKS)
    say = _task("Say that the probe is skipped without a PAT")
    assert module_of(say) == "ansible.builtin.debug"
    assert when_holds(say, github_runner_probe_pat="")
    assert not when_holds(say, github_runner_probe_pat="github_pat_x")
    # 其他 task 都在「有 PAT」的條件下才跑（用 block 或各自的 when）
    guarded = [
        t for t in tasks if t["name"] != say["name"] and not t["name"].startswith(("Ask", "Keep"))
    ]
    assert len(guarded) >= 3
    for task in guarded:
        assert not when_holds(task, github_runner_probe_pat="", ansible_check_mode=False), task[
            "name"
        ]


def test_the_secret_is_not_applied_in_check_mode() -> None:
    secret = _task("Apply the probe PAT Secret")
    assert when_holds(secret, github_runner_probe_pat="x", ansible_check_mode=False)
    assert not when_holds(secret, github_runner_probe_pat="x", ansible_check_mode=True)


def test_the_pat_goes_only_through_stdin_and_never_onto_a_command_line() -> None:
    apply = _task("Apply the probe PAT Secret")
    command = apply["ansible.builtin.command"]
    assert "github_runner_probe_pat" in command["stdin"]
    assert "github_runner_probe_pat" not in argv_text(apply)
    assert command["argv"][:3] == ["k3s", "kubectl", "apply"]
    # server-side：client-side apply 會把整份 Secret 留在 last-applied annotation
    assert "--server-side" in command["argv"]


def test_the_secret_manifest_is_named_labelled_and_keyed_as_the_contract_says() -> None:
    stdin = _task("Apply the probe PAT Secret")["ansible.builtin.command"]["stdin"]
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
    assert manifest["metadata"]["name"] == "ci-probe-pat"
    assert manifest["metadata"]["namespace"] == "ci-runners"
    assert manifest["metadata"]["labels"] == {"gh-self-runner/managed-by": "gh-self-runner"}
    assert manifest["stringData"] == {"token": "github_pat_SECRET"}


def test_every_task_that_touches_the_pat_is_no_log() -> None:
    tasks = tasks_in(PROBE_TASKS)
    # when 只看有沒有、是不是空的，不算引用值
    holders = [
        t
        for t in tasks
        if re.search(
            r"github_runner_probe_pat(?!\w)|probe_pat_input",
            dump({k: v for k, v in t.items() if k != "when"}),
        )
    ]
    names = [t["name"] for t in holders]
    print(f"掃了 {len(tasks)} 個 task，碰到 PAT 的 {len(holders)} 個：{names}")
    assert names == [
        "Ask for the probe PAT",
        "Keep the probe PAT that was typed in",
        "Apply the probe PAT Secret",
    ]
    assert [t["name"] for t in holders if t.get("no_log") is not True] == []


def test_the_pat_comes_from_the_environment_or_a_silent_prompt() -> None:
    (play,) = playbook_plays(ROOT / "deploy_runner.yml")
    assert "CI_PROBE_PAT" in play["vars"]["github_runner_probe_pat"]
    ask = _task("Ask for the probe PAT")
    assert ask["ansible.builtin.pause"]["echo"] is False
    assert ask["no_log"] is True
    assert when_holds(ask, github_runner_probe_pat="", ansible_check_mode=False)
    assert not when_holds(ask, github_runner_probe_pat="x", ansible_check_mode=False)
    assert not when_holds(ask, github_runner_probe_pat="", ansible_check_mode=True)


def test_the_secret_exists_before_the_cronjob() -> None:
    names = [t["name"] for t in tasks_in(PROBE_TASKS)]
    assert names.index("Apply the probe PAT Secret") < names.index(
        "Apply the probe service account and cronjob"
    )


def test_the_cronjob_manifest_is_rendered_to_a_variable_then_applied_by_kube() -> None:
    render = _task("Render the probe service account and cronjob")
    assert "ci-probe.yaml.j2" in dump(render)
    apply = _task("Apply the probe service account and cronjob")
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


def test_probe_yml_is_included_by_present_after_the_namespace() -> None:
    names = [t["name"] for t in tasks_in(TASKS / "present.yml")]
    include = names.index("Deploy the probe")
    assert names.index("Apply the namespace, quota, service account and network policy") < include
    present = next(t for t in tasks_in(TASKS / "present.yml") if t["name"] == "Deploy the probe")
    assert present["ansible.builtin.include_tasks"] == "probe.yml"


def test_roles_directory_has_the_template() -> None:
    assert (ROLES / "github_runner" / "templates" / "ci-probe.yaml.j2").is_file()


@pytest.mark.parametrize("name", ["ci-probe.yaml.j2"])
def test_the_template_has_no_literal_token_value(name: str) -> None:
    text = (ROLES / "github_runner" / "templates" / name).read_text(encoding="utf-8")
    assert not re.search(r"github_pat_|ghp_", text)
