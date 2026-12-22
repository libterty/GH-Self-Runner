"""Wiring the shared pool into the deploy: the order in present.yml, the listener's PAT and
config, and absent.

The spec is docs/spec/ci-runner.md#deployment-and-registration,
docs/spec/ci-runner.md#removing-the-pool, and docs/spec/ci-runner.md#cluster-objects.
Static checks only. Deliberately not tested, only visible after deploying: that the listener can
read the ConfigMap and reach GitHub,
and whether the PAT's permissions are sufficient.
"""

from __future__ import annotations

import hashlib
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
    pool_vars,
    render_docs,
    render_string,
    tasks_in,
)

ROLE = ROLES / "github_runner"
TASKS = ROLE / "tasks"
PRESENT = TASKS / "present.yml"
Task = dict[str, Any]
Doc = dict[str, Any]
RUNNER_IMAGE = "gh-self-runner-runner:2.338.2-0123456789ab"
TOOLS_IMAGE = "gh-self-runner-tools:0123456789ab"
NODE_IP = "192.0.2.10"
PAT_SHA256 = "0" * 64

# The JSON fields of Config in ci-scheduler/internal/config/config.go. It loads with
# DisallowUnknownFields,
# so one extra key in the ConfigMap keeps the listener from starting
LISTENER_CONFIG_KEYS = {
    "repos",
    "scaleSetPrefix",
    "hardMax",
    "perRepoMax",
    "repoMax",
    "capacityMin",
    "memAvailableMinPercent",
    "cpuMaxPercent",
    "capacityStep",
    "demandInterval",
    "usageInterval",
    "maxWait",
    "runnerImage",
    "namespace",
    "tokenFile",
    "kubeletUrl",
    "githubUrl",
    "githubApiUrl",
    "appArmorProfile",
}


def _vars(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "github_runner_image": RUNNER_IMAGE,
        "github_runner_tools_image": TOOLS_IMAGE,
        "github_runner_node_ip": NODE_IP,
        "github_runner_listener_pat_sha256": PAT_SHA256,
    }
    values.update(overrides)
    return values


def _named(path: Any, name: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"] == name]
    assert len(matches) == 1, f"{path.name}: {name!r} matched {len(matches)} times"
    return matches[0]


def _names(path: Any = PRESENT) -> list[str]:
    return [t["name"] for t in tasks_in(path)]


def _holds(expressions: list[str], **variables: Any) -> bool:
    env = jinja_env()
    return all(bool(env.compile_expression(e)(**variables)) for e in expressions)


def _listener_docs(**overrides: Any) -> list[Doc]:
    return render_docs("github_runner", "ci-listener.yaml.j2", **_vars(**overrides))


def _config(**overrides: Any) -> dict[str, Any]:
    (cm,) = [d for d in _listener_docs(**overrides) if d["kind"] == "ConfigMap"]
    return json.loads(cm["data"]["config.json"])


# ---------------------------------------------------------------------------
# The old objects no longer exist
# ---------------------------------------------------------------------------


def test_the_statefulset_template_is_gone() -> None:
    assert not (ROLE / "templates" / "ci-runner-statefulset.yaml.j2").exists()
    assert not any("statefulset" in p.name for p in (ROLE / "templates").iterdir())


def test_only_the_tasks_of_the_pool_are_left() -> None:
    assert sorted(p.name for p in TASKS.glob("*.yml")) == [
        "absent.yml",
        "apparmor_apply.yml",
        "apparmor_check.yml",
        "grafana_apply.yml",
        "grafana_check.yml",
        "grafana_remove.yml",
        "main.yml",
        "present.yml",
        "reconcile.yml",
        "remove_probe.yml",
        "validate.yml",
    ]


def test_nothing_in_the_role_still_registers_runners_with_a_token() -> None:
    for path in ROLE.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            for word in ("github_runner_tokens", "github_runner_plan", "GITHUB_RUNNER_TOKEN"):
                assert word not in text, (path.name, word)
    assert "GITHUB_RUNNER_TOKEN" not in (ROOT / "deploy_runner.yml").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The order in present.yml
# ---------------------------------------------------------------------------


def test_present_applies_in_the_spec_order() -> None:
    names = _names()
    order = [
        "Apply the namespace on its own first",
        "Apply the namespace, quota, service account and network policy",
        "Remove the old probe objects",
        "Apply the listener and reconcile network policies",
        "Apply the runner Pod admission policy",
        "Apply the listener PAT Secret",
        "Apply the listener config and Deployment",
        "Deploy the reconcile CronJob",
    ]
    positions = [names.index(name) for name in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))


def test_the_tools_image_is_imported_once_in_present_and_not_in_reconcile() -> None:
    for name in (
        "Read the tools image that bundle.yml built",
        "Check the tools image name",
        "Import the tools image from the bundle",
    ):
        _named(PRESENT, name)
        assert name not in _names(TASKS / "reconcile.yml")
    names = _names()
    assert names.index("Import the tools image from the bundle") < names.index(
        "Apply the listener config and Deployment"
    )
    task = _named(PRESENT, "Import the tools image from the bundle")
    assert task["vars"]["airgap_images_built_records"] == ["{{ github_runner_tools_image_record }}"]
    assert "when" not in task, (
        "the listener always needs the tool image and does not look at the reconcile job's PAT"
    )


def test_the_node_ip_comes_from_the_cluster() -> None:
    read = _named(PRESENT, "Read the node address of the API server")
    argv = read["ansible.builtin.command"]["argv"]
    assert argv[:4] == ["k3s", "kubectl", "get", "nodes"]
    assert read["changed_when"] is False
    collect = _named(PRESENT, "Keep the IPv4 address of the node")
    expression = collect["ansible.builtin.set_fact"]["github_runner_node_ip"]
    out = render_string(expression, github_runner_node_ip_read={"stdout": "fd00::1 192.0.2.10"})
    assert out.strip() == "192.0.2.10"
    check = _named(PRESENT, "Stop when the node has no IPv4 address")
    assert _holds(
        check["ansible.builtin.assert"]["that"], github_runner_node_ip="", ansible_check_mode=True
    )
    assert not _holds(
        check["ansible.builtin.assert"]["that"], github_runner_node_ip="", ansible_check_mode=False
    )
    names = _names()
    assert names.index(check["name"]) < names.index(
        "Apply the listener and reconcile network policies"
    )


def test_the_network_policies_and_admission_render_from_their_templates() -> None:
    netpol = _named(PRESENT, "Render the listener and reconcile network policies")
    assert "ci-runner-netpol.yaml.j2" in dump(netpol)
    admission = _named(PRESENT, "Render the runner Pod admission policy")
    assert "ci-runner-admission.yaml.j2" in dump(admission)
    listener = _named(PRESENT, "Render the listener config and Deployment")
    assert "ci-listener.yaml.j2" in dump(listener)
    for name, manifest in (
        ("Apply the listener and reconcile network policies", "github_runner_netpol_manifest"),
        ("Apply the runner Pod admission policy", "github_runner_admission_manifest"),
        ("Apply the listener config and Deployment", "github_runner_listener_manifest"),
    ):
        task = _named(PRESENT, name)
        assert task["vars"]["kube_manifest"] == "{{ " + manifest + " }}"
        assert task["ansible.builtin.include_role"]["tasks_from"] == "apply.yml"


# ---------------------------------------------------------------------------
# The listener's PAT: if it is missing, stop with nothing changed yet
# ---------------------------------------------------------------------------

READ_ONLY_MODULES = {
    # validate.yml; the check below confirms it contains only asserts
    "ansible.builtin.include_tasks",
    "ansible.builtin.uri",
    "ansible.builtin.assert",
    "ansible.builtin.pause",
    "ansible.builtin.set_fact",
    "ansible.builtin.debug",
}


def test_without_a_listener_pat_the_run_stops_before_anything_is_changed() -> None:
    names = _names()
    stop = names.index("Stop when there is no listener PAT")
    for task in tasks_in(PRESENT)[:stop]:
        assert module_of(task) in READ_ONLY_MODULES, task["name"]
    assert {module_of(t) for t in tasks_in(TASKS / "validate.yml")} == {"ansible.builtin.assert"}
    assert names.index("Ask for the listener PAT") < stop
    assert stop < names.index("Read the runner image that bundle.yml built")
    assert stop < names.index("Apply the namespace on its own first")


@pytest.mark.parametrize(
    ("pat", "check_mode", "stops"),
    [
        ("", False, True),
        ("github_pat_x", False, False),
        ("", True, False),
        ("github_pat_x", True, False),
    ],
)
def test_the_listener_pat_check(pat: str, check_mode: bool, stops: bool) -> None:
    task = _named(PRESENT, "Stop when there is no listener PAT")
    held = _holds(
        task["ansible.builtin.assert"]["that"],
        github_runner_listener_pat=pat,
        ansible_check_mode=check_mode,
    )
    assert held is not stops
    message = task["ansible.builtin.assert"]["fail_msg"]
    assert "CI_LISTENER_PAT" in message
    assert "listener" in message
    assert "No PAT" in message


def test_the_pat_is_asked_silently_outside_check_mode_and_only_when_missing() -> None:
    ask = _named(PRESENT, "Ask for the listener PAT")
    assert ask["ansible.builtin.pause"]["echo"] is False
    assert ask["no_log"] is True
    assert _holds([c for c in ask["when"]], github_runner_listener_pat="", ansible_check_mode=False)
    assert not _holds(
        [c for c in ask["when"]], github_runner_listener_pat="x", ansible_check_mode=False
    )
    assert not _holds(
        [c for c in ask["when"]], github_runner_listener_pat="", ansible_check_mode=True
    )
    keep = _named(PRESENT, "Keep the listener PAT that was typed in")
    assert keep["no_log"] is True


def _playbook_pat(variable: str, environ: dict[str, str], **variables: Any) -> str:
    """Actually evaluate the PAT variables of deploy_runner.yml; lookup('env') is replaced by fake
    environment variables."""
    (play,) = playbook_plays(ROOT / "deploy_runner.yml")
    return render_string(
        play["vars"][variable],
        lookup=lambda kind, name: environ.get(name, ""),
        **variables,
    ).strip()


@pytest.mark.parametrize(
    ("variable", "key", "env_name"),
    [
        ("github_runner_listener_pat", "listener", "CI_LISTENER_PAT"),
        ("github_runner_probe_pat", "probe", "CI_PROBE_PAT"),
    ],
)
def test_the_pat_comes_from_the_vault_file_then_the_environment(
    variable: str, key: str, env_name: str
) -> None:
    environ = {env_name: "  from-env\n"}
    # The encrypted file has this key: use it and ignore the environment variable
    vault = {"github_runner_ci_vault": {key: "from-vault "}}
    assert _playbook_pat(variable, environ, **vault) == "from-vault"
    # The encrypted file was not read (missing or --check), or lacks this key: fall back to the
    # environment variable
    assert _playbook_pat(variable, environ) == "from-env"
    assert _playbook_pat(variable, environ, github_runner_ci_vault={}) == "from-env"
    assert _playbook_pat(variable, environ, github_runner_ci_vault={key: ""}) == "from-env"
    # Neither: an empty string, left for the role to prompt for
    assert _playbook_pat(variable, {}) == ""


def test_the_pat_secret_is_applied_server_side_through_stdin_with_no_log() -> None:
    task = _named(PRESENT, "Apply the listener PAT Secret")
    argv = task["ansible.builtin.command"]["argv"]
    assert argv == ["k3s", "kubectl", "apply", "--server-side", "--filename", "-"]
    assert task["no_log"] is True
    assert task["changed_when"] is True
    assert not any("pat" in a.lower() for a in argv[3:])
    text = task["ansible.builtin.command"]["stdin"]
    assert "ci-listener-pat" in text and "'token': github_runner_listener_pat" in text
    assert "'gh-self-runner/managed-by': infra_managed_by" in text
    assert "not ansible_check_mode" in dump(task["when"])
    # Without a PAT it never gets here (the assert above already stopped), so no length check is
    # needed


def test_every_task_that_holds_the_listener_pat_value_is_no_log() -> None:
    holders = []
    pairs = [(p, t) for p in sorted(TASKS.glob("*.yml")) for t in tasks_in(p)]
    for path, task in pairs:
        text = dump(task).replace("github_runner_listener_pat | length", "")
        if re.search(r"github_runner_listener_pat|listener_pat_input|user_input", text):
            if "reconcile" in path.name:
                continue  # the reconcile job's own PAT is in test_ci_reconcile.py
            holders.append(task)
    names = sorted(t["name"] for t in holders)
    print(f"scanned {len(pairs)} tasks, {len(holders)} reference the listener PAT value: {names}")
    assert names == sorted(
        [
            "Ask for the listener PAT",
            "Keep the listener PAT that was typed in",
            "Apply the listener PAT Secret",
            "Hash the listener PAT",
        ]
    )
    assert [t["name"] for t in holders if t.get("no_log") is not True] == []


# Assembled at run time: the full literal would be blocked by hygiene-check's fine-grained PAT rule
FAKE_PAT = "github_pat_" + "11AAAAAAA0fakefakefakefake_notarealtoken"


def _pat_annotation(**overrides: Any) -> str:
    (deployment,) = [d for d in _listener_docs(**overrides) if d["kind"] == "Deployment"]
    return deployment["spec"]["template"]["metadata"]["annotations"]["gh-self-runner/pat-sha256"]


def test_the_pat_hash_is_computed_with_no_log_before_the_listener_is_rendered() -> None:
    task = _named(PRESENT, "Hash the listener PAT")
    assert task["no_log"] is True
    expression = task["ansible.builtin.set_fact"]["github_runner_listener_pat_sha256"]
    out = render_string(
        expression,
        github_runner_listener_pat=FAKE_PAT,
        github_runner_listener_running_pat_hash={"skipped": True},
    ).strip()
    assert out == hashlib.sha256(FAKE_PAT.encode()).hexdigest()
    assert FAKE_PAT not in out
    names = _names()
    assert names.index("Keep the listener PAT that was typed in") < names.index(task["name"])
    assert names.index(task["name"]) < names.index("Render the listener config and Deployment")


def test_check_without_a_pat_keeps_the_hash_the_listener_runs_with() -> None:
    """When --check is given no PAT, the annotation on the cluster is kept, so the diff does not
    claim every time that the listener must be rebuilt."""
    read = _named(PRESENT, "Read the PAT hash the running listener was deployed with")
    argv = read["ansible.builtin.command"]["argv"]
    assert argv[:5] == ["k3s", "kubectl", "get", "deployment", "ci-listener"]
    assert "--ignore-not-found" in argv
    # The key name has no dot, so no escaping is needed; kubectl's jsonpath treats "/" and "-" as
    # part of the key name
    assert argv[-1] == "jsonpath={.spec.template.metadata.annotations.gh-self-runner/pat-sha256}"
    assert read["changed_when"] is False and read["check_mode"] is False
    when = read["when"]
    assert _holds(
        when, ansible_check_mode=True, github_runner_listener_pat="", kube_cluster_reachable=True
    )
    for overrides in (
        {"ansible_check_mode": False},
        {"github_runner_listener_pat": FAKE_PAT},
        {"kube_cluster_reachable": False},
    ):
        values = {
            "ansible_check_mode": True,
            "github_runner_listener_pat": "",
            "kube_cluster_reachable": True,
            **overrides,
        }
        assert not _holds(when, **values), overrides
    names = _names()
    assert names.index(read["name"]) < names.index("Hash the listener PAT")
    task = _named(PRESENT, "Hash the listener PAT")
    expression = task["ansible.builtin.set_fact"]["github_runner_listener_pat_sha256"]
    running = {"stdout": "ab" * 32 + "\n"}
    assert (
        render_string(
            expression,
            github_runner_listener_pat="",
            github_runner_listener_running_pat_hash=running,
        ).strip()
        == "ab" * 32
    )
    skipped = {"skipped": True}
    assert (
        render_string(
            expression,
            github_runner_listener_pat=FAKE_PAT,
            github_runner_listener_running_pat_hash=skipped,
        ).strip()
        == hashlib.sha256(FAKE_PAT.encode()).hexdigest()
    )
    assert _pat_annotation(github_runner_listener_pat_sha256="") == ""


def test_a_rotated_pat_rolls_the_listener_and_the_pod_template_never_holds_the_pat() -> None:
    """When the PAT changes, the Pod template's annotation changes with it, so the Deployment
    recreates the Pod and rereads the Secret."""
    hash_task = _named(PRESENT, "Hash the listener PAT")
    expression = hash_task["ansible.builtin.set_fact"]["github_runner_listener_pat_sha256"]
    old, new = (
        render_string(
            expression,
            github_runner_listener_pat=pat,
            github_runner_listener_running_pat_hash={"skipped": True},
        ).strip()
        for pat in (FAKE_PAT, FAKE_PAT + "x")
    )
    assert _pat_annotation(github_runner_listener_pat_sha256=old) == old
    assert _pat_annotation(github_runner_listener_pat_sha256=new) == new
    assert old != new
    docs = _listener_docs(
        github_runner_listener_pat=FAKE_PAT, github_runner_listener_pat_sha256=old
    )
    assert FAKE_PAT not in json.dumps(docs)
    template = (ROLE / "templates" / "ci-listener.yaml.j2").read_text(encoding="utf-8")
    assert re.search(r"github_runner_listener_pat(?!_sha256)", template) is None


def test_the_pat_never_goes_onto_a_command_line() -> None:
    for _, task in [(p, t) for p in TASKS.glob("*.yml") for t in tasks_in(p)]:
        if module_of(task) == "ansible.builtin.command":
            assert "listener_pat" not in argv_text(task), task["name"]


# ---------------------------------------------------------------------------
# The listener's ConfigMap: the format matches ci-scheduler's Config
# ---------------------------------------------------------------------------


def test_the_config_map_is_named_labelled_and_before_the_deployment() -> None:
    docs = _listener_docs()
    kinds = [d["kind"] for d in docs]
    assert kinds.index("ConfigMap") < kinds.index("Deployment")
    cm = docs[kinds.index("ConfigMap")]
    assert cm["metadata"]["name"] == "ci-listener-config"
    assert cm["metadata"]["namespace"] == "ci-runners"
    assert cm["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    assert set(cm["data"]) == {"config.json"}


def test_the_known_keys_are_the_json_fields_of_config_go() -> None:
    """LISTENER_CONFIG_KEYS must match config.go exactly: if the listener renames a field, this
    fails with it."""
    text = (ROOT / "ci-scheduler" / "internal" / "config" / "config.go").read_text(encoding="utf-8")
    fields = set(re.findall(r'`json:"([A-Za-z]+)"`', text))
    print(f"config.go has {len(fields)} JSON fields")
    assert fields == LISTENER_CONFIG_KEYS


def test_the_config_only_uses_keys_the_listener_knows() -> None:
    config = _config()
    assert set(config) <= LISTENER_CONFIG_KEYS
    for required in ("repos", "runnerImage", "kubeletUrl"):
        assert config[required]


def test_the_config_values() -> None:
    config = _config()
    assert config["repos"] == ["example-org/example-repo"]
    assert all(re.fullmatch(r"[^/]+/[^/]+", r) for r in config["repos"])
    assert config["runnerImage"] == RUNNER_IMAGE
    assert config["kubeletUrl"] == f"https://{NODE_IP}:10250"
    assert config["hardMax"] == 20 == group_vars("github_runner.yml")["github_runner_max_runners"]
    assert config["perRepoMax"] == 3
    assert config["repoMax"] == {}
    assert set(config["repoMax"]) <= set(config["repos"])
    assert config["namespace"] == "ci-runners"
    # Provisional values (marked "provisional" in the PR description)
    assert config["capacityMin"] == 2
    assert config["memAvailableMinPercent"] == 15
    assert config["cpuMaxPercent"] == 80
    assert config["capacityStep"] == 1
    assert not [k for k in config if k.lower().startswith("psi")]
    for key in ("demandInterval", "usageInterval", "maxWait"):
        assert re.fullmatch(r"[0-9]+[smh]", config[key]), key
    assert config["maxWait"] == "15m"


def test_the_config_follows_the_variables() -> None:
    repos = [{"name": "x", "url": "https://github.com/Acme/x"}]
    config = _config(github_runner_repos=repos, github_runner_max_runners=3)
    assert config["repos"] == ["Acme/x"]
    assert config["hardMax"] == 3
    assert (
        _config(github_runner_node_ip="198.51.100.7")["kubeletUrl"] == "https://198.51.100.7:10250"
    )


def test_the_listener_profile_is_empty_by_default_and_follows_the_host_fact() -> None:
    assert _config()["appArmorProfile"] == ""
    assert _config(github_runner_apparmor_profile="gh-self-runner-runner")["appArmorProfile"] == (
        "gh-self-runner-runner"
    )


def test_the_inventory_cannot_override_the_listener_profile() -> None:
    config = _config(
        github_runner_apparmor_profile="gh-self-runner-runner",
        github_runner_listener_settings={
            **_vars()["github_runner_listener_settings"],
            "appArmorProfile": "evil",
        },
    )
    assert config["appArmorProfile"] == "gh-self-runner-runner"
    config = _config(
        github_runner_listener_settings={
            **_vars()["github_runner_listener_settings"],
            "appArmorProfile": "evil",
        },
    )
    assert config["appArmorProfile"] == ""


def test_the_config_holds_no_token() -> None:
    text = json.dumps(_config())
    assert not re.search(r"github_pat|ghp_|token", text, re.IGNORECASE)
    assert "tokenFile" not in _config(), "keep the listener's default /run/ci-listener-pat/token"


def test_the_deployment_mounts_the_config_and_points_the_listener_at_it() -> None:
    deployment = next(d for d in _listener_docs() if d["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {e["name"]: e["value"] for e in container["env"]}
    assert env == {"CI_LISTENER_CONFIG": "/etc/ci-listener/config.json"}
    volume = next(v for v in pod["volumes"] if "configMap" in v)
    assert volume["configMap"]["name"] == "ci-listener-config"
    mount = next(m for m in container["volumeMounts"] if m["name"] == volume["name"])
    assert mount["mountPath"] == "/etc/ci-listener" and mount["readOnly"] is True
    # The PAT is still just a file
    assert not any("PAT" in e["name"] for e in container["env"])


def test_a_changed_config_restarts_the_listener() -> None:
    def checksum(**overrides: Any) -> str:
        deployment = next(d for d in _listener_docs(**overrides) if d["kind"] == "Deployment")
        return deployment["spec"]["template"]["metadata"]["annotations"][
            "gh-self-runner/config-sha256"
        ]

    assert checksum() == checksum()
    assert checksum() != checksum(github_runner_max_runners=4)
    assert checksum() != checksum(github_runner_apparmor_profile="gh-self-runner-runner")


# ---------------------------------------------------------------------------
# admission and the runner Pod's ServiceAccount
# ---------------------------------------------------------------------------


def test_admission_allows_the_ci_runner_service_account_the_pod_template_uses() -> None:
    docs = render_docs("github_runner", "ci-runner-admission.yaml.j2", **_vars())
    policy = next(d for d in docs if d["kind"] == "ValidatingAdmissionPolicy")
    (rule,) = [
        v
        for v in policy["spec"]["validations"]
        if "ServiceAccount of Pods created by the listener must be" in v["message"]
    ]
    assert "'ci-runner'" in rule["expression"]
    assert "'default'" not in rule["expression"]
    namespace = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_vars())
    account = next(d for d in namespace if d["kind"] == "ServiceAccount")
    assert account["metadata"]["name"] == "ci-runner"
    assert account["automountServiceAccountToken"] is False


# ---------------------------------------------------------------------------
# absent.yml
# ---------------------------------------------------------------------------


def test_absent_deletes_the_namespace_the_cluster_scoped_objects_and_tells_what_is_left() -> None:
    names = _names(TASKS / "absent.yml")
    namespace = names.index("Delete the ci-runners namespace")
    assert namespace < names.index("Delete the runner PriorityClass")
    assert namespace < names.index("Delete the cluster-scoped objects of the pool")
    delete = _named(TASKS / "absent.yml", "Delete the cluster-scoped objects of the pool")
    argv = delete["ansible.builtin.command"]["argv"]
    assert argv[:3] == ["k3s", "kubectl", "delete"]
    assert "--ignore-not-found" in argv
    kinds = next(a for a in argv if "," in a).split(",")
    assert kinds == [
        "validatingadmissionpolicybinding",
        "validatingadmissionpolicy",
        "clusterrolebinding",
        "clusterrole",
    ]
    assert "ci-runner-pod-template" in argv and "ci-listener-node-stats" in argv
    assert "ci-listener-secrets" in argv
    hint = _named(TASKS / "absent.yml", "Say which scale sets must be deleted on GitHub by hand")
    message = hint["ansible.builtin.debug"]["msg"]
    assert "scale set" in message and "docs/operations/runner-pool.md#remove-everything" in message
    assert "-push" in message and "-pr" in message


def test_absent_does_not_ask_for_tokens_or_unregister() -> None:
    text = (TASKS / "absent.yml").read_text(encoding="utf-8")
    for word in ("token", "unregister", "plan.yml"):
        assert word not in text.replace("removal token", ""), word


@pytest.mark.parametrize("event", ["capacity_limit", "repo_slots", "slot_repo_capped"])
def test_the_listener_prints_the_contract_fields(event: str) -> None:
    """The listener event fields in tests/ci_events.py must match the c.log calls in controller.go
    exactly."""
    from ci_events import EVENT_FIELDS

    text = (ROOT / "ci-scheduler" / "internal" / "controller" / "controller.go").read_text(
        encoding="utf-8"
    )
    calls = re.findall(rf'c\.log\("{event}", (.*)\)$', text, re.MULTILINE)
    assert len(calls) == 1, calls
    keys = re.findall(r'"([a-z_]+)"', calls[0])
    # The arguments of c.log are key, value, key, value...: every quoted string is a key
    assert set(keys) == EVENT_FIELDS[event], keys
