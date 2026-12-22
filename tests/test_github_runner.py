"""roles/github_runner and deploy_runner.yml: the shared pool in ci-runners inside k3s (listener and
runner Pods).

The spec is docs/spec/ci-runner.md. Only static checks here: render every manifest and parse it,
parse the task YAML, and evaluate when and assert with jinja. The listener wiring (order, PAT,
ConfigMap) is in
test_ci_pool_wiring.py.
Deliberately not tested, only verifiable on the host (docs/spec/ci-runner.md#verification-status):
whether kube-router really blocks private ranges and the host IP, the pause hint, and GitHub API
responses.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    ROLES,
    ROOT,
    group_vars,
    include_role_args,
    jinja_env,
    module_of,
    playbook_plays,
    pool_vars,
    render_docs,
    render_string,
    tasks_in,
    when_holds,
)

ROLE = ROLES / "github_runner"
TASKS = ROLE / "tasks"
DEPLOY_RUNNER = ROOT / "deploy_runner.yml"
Task = dict[str, Any]

SPEC_DENIED = [
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "127.0.0.0/8",
    "100.64.0.0/10",
]
IMAGE = "gh-self-runner-runner:2.338.2-0123456789ab"


def _vars(**overrides: Any) -> dict[str, Any]:
    """Variables for rendering templates: the runner settings, versions and shared values from
    group_vars."""
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "playbook_dir": "/repo",
        "github_runner_image": IMAGE,
    }
    values.update(overrides)
    return values


def _named(path: Path, name: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"] == name]
    assert len(matches) == 1, f"{path.name}: {name!r} matched {len(matches)} times"
    return matches[0]


def _all_role_tasks() -> list[tuple[Path, Task]]:
    return [(p, t) for p in sorted(TASKS.glob("*.yml")) for t in tasks_in(p)]


def _holds(expressions: list[str], **variables: Any) -> bool:
    env = jinja_env()
    return all(bool(env.compile_expression(e)(**variables)) for e in expressions)


def _docs(template: str, **overrides: Any) -> dict[str, dict[str, Any]]:
    """Render a template and return kind -> object (for when a kind occurs only once)."""
    docs = render_docs("github_runner", template, **_vars(**overrides))
    kinds = [d["kind"] for d in docs]
    assert len(kinds) == len(set(kinds)), kinds
    return {d["kind"]: d for d in docs}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_the_repos_share_one_pool_and_have_no_replica_count() -> None:
    values = group_vars("github_runner.yml")
    # Served repos are not version-controlled: the list is in host_vars, and the default here is
    # empty
    assert values["github_runner_repos"] == []
    assert values["github_runner_max_runners"] == 20
    assert values["github_runner_namespace"] == "ci-runners"
    assert values["github_runner_state"] == "present"
    assert "github_runner_environments" not in values


def test_the_starting_resources_and_quota_match_the_spec() -> None:
    values = group_vars("github_runner.yml")
    assert values["github_runner_quota_cpu_millicores"] == 40500
    assert values["github_runner_quota_memory_mib"] == 41472
    assert values["github_runner_quota_pods"] == 22
    # Matches the provisional values in ci-scheduler/internal/kube/pod.go (2Gi and 25Gi)
    assert values["github_runner_pod_resources"] == {
        "requests": {"cpu_millicores": 500, "memory_mib": 1024, "ephemeral_storage_mib": 2048},
        "limits": {"cpu_millicores": 2000, "memory_mib": 2048, "ephemeral_storage_mib": 25600},
    }
    assert values["github_runner_priority_class"] == "ci-runner-low"
    assert values["github_runner_priority_value"] == -100


def test_the_ephemeral_storage_quota_is_exactly_the_sum_of_every_pod() -> None:
    """The ephemeral-storage of 20 runners, the listener and the reconcile job adds up to exactly
    the quota."""
    values = group_vars("github_runner.yml")
    runners = values["github_runner_max_runners"]
    for side, key in (("requests", "requests"), ("limits", "limits")):
        total = (
            runners * values["github_runner_pod_resources"][side]["ephemeral_storage_mib"]
            + values["github_runner_listener_resources"][side]["ephemeral_storage_mib"]
            + values["github_runner_reconcile_resources"][side]["ephemeral_storage_mib"]
        )
        assert total == values[f"github_runner_quota_ephemeral_storage_{key}_mib"], side
    assert values["github_runner_quota_ephemeral_storage_requests_mib"] == 41040
    assert values["github_runner_quota_ephemeral_storage_limits_mib"] == 512192


def test_the_pool_fits_in_the_quota() -> None:
    """20 runners, the listener and the reconcile job fit in the quota: cpu, memory, Pod count."""
    values = group_vars("github_runner.yml")
    runners = values["github_runner_max_runners"]
    for key, quota in (("cpu_millicores", "cpu_millicores"), ("memory_mib", "memory_mib")):
        total = (
            runners * values["github_runner_pod_resources"]["limits"][key]
            + values["github_runner_listener_resources"]["limits"][key]
            + values["github_runner_reconcile_resources"]["limits"][key]
        )
        assert total <= values[f"github_runner_quota_{quota}"], key
    assert runners + 2 <= values["github_runner_quota_pods"]


def _public_only_violations(addresses: list[str]) -> list[str]:
    """A nameserver that is not a public address: private, local, link-local and CGNAT all count, or
    not an address at all."""
    bad = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(str(address))
        except ValueError:
            bad.append(f"{address}: not an IP address")
            continue
        denied = any(ip in ipaddress.ip_network(net) for net in SPEC_DENIED)
        if denied or not ip.is_global:
            bad.append(f"{address}: not a public address")
    return bad


def test_the_runner_nameservers_are_public_addresses() -> None:
    nameservers = group_vars("github_runner.yml")["github_runner_nameservers"]
    print(f"runner nameservers: {nameservers}")
    assert nameservers == ["1.1.1.1", "8.8.8.8"]
    assert _public_only_violations(nameservers) == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.53",
        "172.16.0.53",
        "192.0.2.53",
        "10.43.0.10",
        "192.168.1.1",
        "169.254.1.1",
        "100.64.0.1",
        "x",
    ],
)
def test_the_nameserver_check_rejects_private_and_local_addresses(address: str) -> None:
    """Counterexamples: the host stub, LAN DNS, documentation example addresses, cluster DNS,
    link-local and CGNAT are all rejected."""
    assert _public_only_violations(["1.1.1.1", address])


def test_the_denied_networks_are_the_spec_list_and_cover_the_cluster() -> None:
    denied = group_vars("github_runner.yml")["github_runner_denied_networks"]
    assert denied == SPEC_DENIED
    main = group_vars("main.yml")
    for cidr in (main["k3s_cluster_cidr"], main["k3s_service_cidr"]):
        net = ipaddress.ip_network(cidr)
        assert any(net.subnet_of(ipaddress.ip_network(d)) for d in denied), cidr
    # The cluster is IPv4 only, so IPv6 is not listed
    assert all(ipaddress.ip_network(d).version == 4 for d in denied)


# ---------------------------------------------------------------------------
# namespace, ResourceQuota, ServiceAccount, NetworkPolicy
# ---------------------------------------------------------------------------


def test_the_namespace_enforces_pod_security_restricted() -> None:
    namespace = _docs("ci-runner-namespace.yaml.j2")["Namespace"]
    assert namespace["metadata"]["name"] == "ci-runners"
    labels = namespace["metadata"]["labels"]
    for mode in ("enforce", "warn", "audit"):
        assert labels[f"pod-security.kubernetes.io/{mode}"] == "restricted"
    assert labels["gh-self-runner/managed-by"] == "gh-self-runner"


def test_the_quota_caps_the_limits_of_every_pod_in_the_namespace() -> None:
    quota = _docs("ci-runner-namespace.yaml.j2")["ResourceQuota"]
    assert quota["spec"]["hard"] == {
        "limits.cpu": "40500m",
        "limits.memory": "41472Mi",
        "requests.ephemeral-storage": "41040Mi",
        "limits.ephemeral-storage": "512192Mi",
        "pods": "22",
    }


def test_the_priority_class_is_low_and_never_preempts() -> None:
    priority = _docs("ci-runner-namespace.yaml.j2")["PriorityClass"]
    assert priority["metadata"]["name"] == "ci-runner-low"
    assert "namespace" not in priority["metadata"]
    assert priority["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
    assert priority["value"] == -100
    assert priority["value"] < 0  # lower than a Pod with no PriorityClass (0)
    assert priority["preemptionPolicy"] == "Never"
    assert priority["globalDefault"] is False


def test_the_namespace_stays_the_first_document() -> None:
    """present.yml first applies the first document alone to create the namespace, so the first one
    must be a Namespace."""
    docs = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_vars())
    assert docs[0]["kind"] == "Namespace"


def test_the_runner_service_account_mounts_no_token() -> None:
    account = _docs("ci-runner-namespace.yaml.j2")["ServiceAccount"]
    assert account["metadata"]["name"] == "ci-runner"
    assert account["automountServiceAccountToken"] is False


def test_the_network_policy_allows_only_public_egress_for_runner_pods() -> None:
    policy = _docs("ci-runner-namespace.yaml.j2")["NetworkPolicy"]
    spec = policy["spec"]
    # Select only runner Pods: a Pod added to this namespace later that needs the k3s API must not
    # be selected
    assert spec["podSelector"] == {
        "matchLabels": {
            "app.kubernetes.io/name": "ci-runner",
            "app.kubernetes.io/component": "runner",
        }
    }
    assert spec["policyTypes"] == ["Ingress", "Egress"]
    assert "ingress" not in spec, (
        "no ingress rule means block everything; "
        "writing an empty list would make every rerun show a diff"
    )
    (rule,) = spec["egress"]
    assert set(rule) == {"to"}, "no port restriction, only an address restriction"
    (peer,) = rule["to"]
    assert peer == {"ipBlock": {"cidr": "0.0.0.0/0", "except": SPEC_DENIED}}


# ---------------------------------------------------------------------------
# Config checks: repo list, private, resource totals
# ---------------------------------------------------------------------------


def _validate(name: str) -> Task:
    return _named(TASKS / "validate.yml", name)


def _quota_checks() -> list[str]:
    return [
        expression
        for task in tasks_in(TASKS / "validate.yml")
        if task["name"].startswith("Stop when the pool")
        for expression in task["ansible.builtin.assert"]["that"]
    ]


def _fits(**overrides: Any) -> bool:
    env = jinja_env()
    values = _vars(**overrides)
    return all(env.compile_expression(expr)(**values) for expr in _quota_checks())


def _resources(cpu: int, memory: int, requests_storage: int, limits_storage: int) -> dict[str, Any]:
    return {
        "requests": {
            "cpu_millicores": 1,
            "memory_mib": 1,
            "ephemeral_storage_mib": requests_storage,
        },
        "limits": {
            "cpu_millicores": cpu,
            "memory_mib": memory,
            "ephemeral_storage_mib": limits_storage,
        },
    }


def test_the_quota_check_passes_for_the_default_pool() -> None:
    assert _fits()


@pytest.mark.parametrize(("runners", "fits"), [(1, True), (20, True), (21, False)])
def test_the_quota_check_counts_the_max_runners(runners: int, fits: bool) -> None:
    assert _fits(github_runner_max_runners=runners) is fits


def test_the_quota_check_counts_the_listener_and_the_reconcile_job() -> None:
    """Counting only runners is not enough: when the listener's or the reconcile job's limits
    exceed the remaining budget, they must not fit."""
    assert not _fits(github_runner_listener_resources=_resources(600, 256, 64, 128))
    assert not _fits(github_runner_listener_resources=_resources(200, 700, 64, 128))
    assert not _fits(github_runner_reconcile_resources=_resources(600, 256, 16, 64))
    assert not _fits(github_runner_reconcile_resources=_resources(300, 600, 16, 64))


def test_the_quota_check_counts_ephemeral_storage_of_the_listener_and_the_reconcile_job() -> None:
    assert not _fits(github_runner_listener_resources=_resources(200, 256, 64, 4096))
    assert not _fits(github_runner_reconcile_resources=_resources(300, 256, 16, 4096))
    assert not _fits(github_runner_listener_resources=_resources(200, 256, 4096, 128))
    assert not _fits(github_runner_reconcile_resources=_resources(300, 256, 4096, 64))


def test_the_pod_count_check_counts_the_listener_and_the_reconcile_job() -> None:
    assert _fits(github_runner_quota_pods=22)
    assert not _fits(github_runner_quota_pods=21)


@pytest.mark.parametrize(
    ("repo", "valid"),
    [
        ({"name": "demo-ci", "url": "https://github.com/example-org/demo-ci"}, True),
        ({"name": "Demo", "url": "https://github.com/example-org/Demo"}, False),
        ({"name": "x", "url": "http://github.com/example-org/x"}, False),
        ({"name": "x", "url": "https://github.com/example-org/x/y"}, False),
    ],
)
def test_the_repo_list_check(repo: dict[str, Any], valid: bool) -> None:
    check = _validate("Check each repo in the list")
    env = jinja_env()
    held = all(
        bool(env.compile_expression(e)(github_runner_repos=[repo]))
        for e in check["ansible.builtin.assert"]["that"]
    )
    assert held is valid


def test_an_empty_repo_list_stops_the_deployment() -> None:
    """The list in group_vars is empty (repos only in host_vars): when it is unset, stop here with a
    message pointing to host_vars."""
    check = _validate("Check each repo in the list")
    env = jinja_env()
    assert not all(
        bool(env.compile_expression(e)(github_runner_repos=[]))
        for e in check["ansible.builtin.assert"]["that"]
    )
    assert "host_vars" in check["ansible.builtin.assert"]["fail_msg"]
    assert group_vars("github_runner.yml")["github_runner_repos"] == []


def test_two_repos_with_the_same_name_are_refused() -> None:
    check = _validate("Check each repo in the list")
    repo = {"name": "x", "url": "https://github.com/example-org/x"}
    env = jinja_env()
    assert not all(
        bool(env.compile_expression(e)(github_runner_repos=[repo, repo]))
        for e in check["ansible.builtin.assert"]["that"]
    )


def test_the_runner_name_must_be_the_repo_name() -> None:
    check = _validate("Check that each runner name matches its repo")
    (that,) = check["ansible.builtin.assert"]["that"]
    good = {"name": "demo-ci", "url": "https://github.com/example-org/demo-ci"}
    bad = {"name": "demo", "url": "https://github.com/example-org/demo-ci"}
    assert _holds([that], item=good)
    assert not _holds([that], item=bad)


def test_the_private_check_asks_the_api_without_credentials_before_anything_changes() -> None:
    present = TASKS / "present.yml"
    lookup = _named(present, "Look up each repo on the GitHub API without credentials")
    uri = lookup["ansible.builtin.uri"]
    assert set(uri["headers"]) == {"Accept"}, "no credentials at all"
    assert "url_username" not in uri and "force_basic_auth" not in uri
    assert lookup["check_mode"] is False
    url = render_string(uri["url"], item={"url": "https://github.com/example-org/demo-ci"})
    assert url == "https://api.github.com/repos/example-org/demo-ci"
    names = [t["name"] for t in tasks_in(present)]
    stop = names.index("Stop when a repo is public or its visibility is unknown")
    assert (
        names.index(lookup["name"])
        < stop
        < names.index("Read the runner image that bundle.yml built")
    )


@pytest.mark.parametrize(
    ("results", "passes"),
    [
        ([{"status": 404}], True),
        ([{"status": 200}], False),  # public
        ([{"status": 403}], False),  # rate limit
        ([{"status": -1}], False),  # unreachable
        ([{"msg": "timeout"}], False),
        ([{"status": 404}, {"status": 200}], False),
    ],
)
def test_only_a_404_counts_as_private(results: list[dict[str, Any]], passes: bool) -> None:
    stop = _named(TASKS / "present.yml", "Stop when a repo is public or its visibility is unknown")
    variables = {"github_runner_visibility": {"results": results}}
    assert _holds(stop["ansible.builtin.assert"]["that"], **variables) is passes


# ---------------------------------------------------------------------------
# absent, main
# ---------------------------------------------------------------------------


def test_absent_also_deletes_the_cluster_scoped_priority_class() -> None:
    """The PriorityClass is not inside the namespace, so deleting the namespace does not take it
    away."""
    names = [t["name"] for t in tasks_in(TASKS / "absent.yml")]
    assert names.index("Delete the ci-runners namespace") < names.index(
        "Delete the runner PriorityClass"
    )
    delete = _named(TASKS / "absent.yml", "Delete the runner PriorityClass")
    argv = delete["ansible.builtin.command"]["argv"]
    assert argv[:4] == ["k3s", "kubectl", "delete", "priorityclass"]
    assert "--ignore-not-found" in argv
    assert argv[-1] == "{{ github_runner_priority_class }}"


@pytest.mark.parametrize("state", ["present", "absent"])
def test_main_dispatches_on_the_state(state: str) -> None:
    tasks = tasks_in(TASKS / "main.yml")
    includes = {
        t["ansible.builtin.include_tasks"]: t for t in tasks if "ansible.builtin.include_tasks" in t
    }
    assert set(includes) == {"present.yml", "absent.yml"}
    for name, task in includes.items():
        assert when_holds(task, github_runner_state=state) is (name == f"{state}.yml")


# ---------------------------------------------------------------------------
# Images and playbook
# ---------------------------------------------------------------------------


def test_the_images_come_only_from_the_bundle() -> None:
    task = _named(TASKS / "present.yml", "Import the runner image from the bundle")
    assert include_role_args(task) == {"name": "airgap_images"}
    assert task["vars"] == {
        "airgap_images_list": [],
        "airgap_images_built_records": ["{{ github_runner_image_record }}"],
    }
    read = _named(TASKS / "present.yml", "Read the runner image that bundle.yml built")
    expression = read["ansible.builtin.set_fact"]["github_runner_image"]
    assert "bundle_dir" in expression and "github_runner_image_record" in expression


@pytest.mark.parametrize(
    ("image", "valid"),
    [
        (IMAGE, True),
        ("gh-self-runner-runner:latest", False),
        ("other:2.338.2-0123456789ab", False),
        ("gh-self-runner-runner:2.338.2-0123456789ab\nx", False),
    ],
)
def test_the_image_record_must_look_like_what_bundle_writes(image: str, valid: bool) -> None:
    check = _named(TASKS / "present.yml", "Check the runner image name")
    variables = {"github_runner_image": image, "github_runner_image_name": "gh-self-runner-runner"}
    assert _holds(check["ansible.builtin.assert"]["that"], **variables) is valid


def test_deploy_runner_is_a_single_play_that_only_includes_the_runner_role() -> None:
    (play,) = playbook_plays(DEPLOY_RUNNER)
    assert play["become"] is True
    roles = [a["name"] for t in play["tasks"] if (a := include_role_args(t)) is not None]
    assert roles == ["github_runner"]


def test_deploy_runner_runs_the_shared_environment_checks_before_anything_else() -> None:
    """The same task file as the preflight of site.yml, so deploy_runner.yml alone stops on the same
    rules (docs/spec/k3s-host.md, "What makes an environment valid")."""
    (play,) = playbook_plays(DEPLOY_RUNNER)
    first, *_ = play["pre_tasks"]
    assert include_role_args(first) == {"name": "preflight", "tasks_from": "environment.yml"}
    assert not [t for t in play["pre_tasks"] if module_of(t) == "ansible.builtin.assert"]


def test_nothing_of_the_systemd_runner_is_left() -> None:
    files = [p for p in ROLE.rglob("*") if p.is_file()]
    assert len(files) >= 10
    for path in files:
        text = path.read_text(encoding="utf-8")
        for word in ("systemd", "gh-runner", "/opt/actions-runner", "runuser", "apt"):
            assert not re.search(rf"\b{re.escape(word)}\b", text), (path.name, word)
    assert "github_runner_sha256" not in (ROOT / "group_vars/all/versions.yml").read_text(
        encoding="utf-8"
    )


def test_the_namespace_is_applied_on_its_own_before_the_namespaced_objects() -> None:
    """kubectl diff fails when the namespace does not exist, so the Namespace must be applied alone
    first."""
    tasks = yaml.safe_load((ROLE / "tasks" / "present.yml").read_text())
    names = [t.get("name", "") for t in tasks]
    first = names.index("Apply the namespace on its own first")
    rest = names.index("Apply the namespace, quota, service account and network policy")
    assert first < rest
    manifest = tasks[first]["vars"]["kube_manifest"]
    rendered = _docs("ci-runner-namespace.yaml.j2")
    assert "Namespace" in rendered
    assert "split('\n---\n'))[0]" in manifest  # the \n in YAML is a real newline


# ---------------------------------------------------------------------------
# AppArmor: runner Pods use only seccomp RuntimeDefault (locked by pod_test.go and admission),
# the deploy no longer touches AppArmor; removal cleans up the old profile files left on the host
# ---------------------------------------------------------------------------


def test_the_role_no_longer_ships_or_loads_an_apparmor_profile() -> None:
    assert not (ROLE / "files" / "ci-runner.apparmor").exists()
    text = (TASKS / "present.yml").read_text().lower()
    assert "apparmor" not in text


ABSENT_APPARMOR_STEPS = [
    "Look for the AppArmor profile an older version installed",
    "Look for the AppArmor interface of the kernel",
    "List the AppArmor profiles loaded in the kernel",
    "Unload the old AppArmor profile from the kernel",
    "Delete the old AppArmor profile",
]


def test_absent_unloads_the_old_profile_before_deleting_it() -> None:
    names = [t["name"] for t in tasks_in(TASKS / "absent.yml")]
    indexes = [names.index(step) for step in ABSENT_APPARMOR_STEPS]
    assert indexes == sorted(indexes)
    unload = _named(TASKS / "absent.yml", "Unload the old AppArmor profile from the kernel")
    assert unload["ansible.builtin.command"]["argv"] == [
        "apparmor_parser",
        "--remove",
        "/etc/apparmor.d/ci-runner",
    ]
    delete = _named(TASKS / "absent.yml", "Delete the old AppArmor profile")
    assert delete["ansible.builtin.file"] == {
        "path": "/etc/apparmor.d/ci-runner",
        "state": "absent",
    }


def _apparmor_state(file: bool, kernel: bool, loaded: str = "") -> dict[str, Any]:
    return {
        "github_runner_old_apparmor_file": {"stat": {"exists": file}},
        "github_runner_apparmor_interface": {"stat": {"exists": kernel}},
        "github_runner_apparmor_loaded": {"stdout": loaded},
    }


@pytest.mark.parametrize(
    ("file", "kernel", "loaded", "reads", "unloads"),
    [
        (False, False, "", False, False),  # a clean OrbStack machine: no file and no AppArmor
        (
            True,
            False,
            "",
            False,
            False,
        ),  # an old file, no AppArmor in the kernel: only delete the file
        (False, True, "", False, False),  # AppArmor in the kernel, never installed
        (True, True, "other (enforce)\n", True, False),  # an old file but not loaded
        (True, True, "x (enforce)\nci-runner (enforce)\n", True, True),
    ],
)
def test_absent_only_touches_apparmor_when_the_old_profile_and_the_kernel_support_exist(
    file: bool, kernel: bool, loaded: str, reads: bool, unloads: bool
) -> None:
    state = _apparmor_state(file, kernel, loaded)
    read = _named(TASKS / "absent.yml", "List the AppArmor profiles loaded in the kernel")
    unload = _named(TASKS / "absent.yml", "Unload the old AppArmor profile from the kernel")
    assert when_holds(read, **state) is reads
    assert when_holds(unload, **state) is unloads


def test_deploy_runner_pipelines_modules_so_the_pat_never_lands_in_a_temp_file() -> None:
    """kubectl's stdin (the PAT) is a module argument: without pipelining it is written to
    ~/.ansible/tmp along with AnsiballZ."""
    (play,) = playbook_plays(DEPLOY_RUNNER)
    assert play["vars"]["ansible_pipelining"] is True


def _repo_caps_ok(**settings: Any) -> bool:
    check = _validate("Check the per-repo slot caps")
    env = jinja_env()
    values = _vars()
    current = values["github_runner_listener_settings"]
    values["github_runner_listener_settings"] = {**current, **settings}
    checks = check["ansible.builtin.assert"]["that"]
    return all(bool(env.compile_expression(e)(**values)) for e in checks)


def test_the_repo_cap_check_passes_for_the_defaults() -> None:
    assert _repo_caps_ok()
    # repoMax defaults to empty; a valid cap written for one repo must pass too (a negative case
    # cannot be tested with only the empty default)
    assert _repo_caps_ok(repoMax={"example-org/example-repo": 2})


@pytest.mark.parametrize(
    "settings",
    [
        {"perRepoMax": 0},
        {"perRepoMax": 21},
        {"repoMax": {"example-org/example-repo": 0}},
        {"repoMax": {"example-org/example-repo": 21}},
        {"repoMax": {"libterty/nope": 3}},
        {"repoMax": {"example-repo": 3}},
    ],
)
def test_the_repo_cap_check_rejects_bad_caps(settings: dict[str, Any]) -> None:
    """The listener also rejects it at startup (config.go), but stopping before the deploy avoids
    leaving a listener that cannot start."""
    assert not _repo_caps_ok(**settings)


def _demand_interval_ok(value: Any) -> bool:
    check = _validate("Check the queue read interval")
    env = jinja_env()
    values = _vars()
    settings = values["github_runner_listener_settings"]
    values["github_runner_listener_settings"] = {**settings, "demandInterval": value}
    checks = check["ansible.builtin.assert"]["that"]
    return all(bool(env.compile_expression(e)(**values)) for e in checks)


@pytest.mark.parametrize("value", ["15s", "30s", "1m", "5m", "300s"])
def test_queue_read_interval_accepts_whole_seconds_or_minutes_up_to_5m(value: str) -> None:
    assert _demand_interval_ok(value)


@pytest.mark.parametrize("value", ["0s", "500ms", "1m30s", "6m", "301s", "15", "1h", ""])
def test_queue_read_interval_rejects_what_the_alert_cannot_parse(value: str) -> None:
    """The "Listener cannot read the queue" threshold is derived from demandInterval in the alert
    template, which only understands <n>s or <n>m."""
    assert not _demand_interval_ok(value)


# ---------------------------------------------------------------------------
# The deploy directories (present.yml writes into them on a host where deploy_k3s.yml never ran)
# ---------------------------------------------------------------------------

DIRECTORIES_TASK = "Create the deploy directories the runner pool writes to"
DEPLOY_K3S = ROOT / "deploy_k3s.yml"


def _k3s_directories_task() -> Task:
    matches = [
        t
        for play in playbook_plays(DEPLOY_K3S)
        for t in play.get("pre_tasks", [])
        if module_of(t) == "ansible.builtin.file"
    ]
    assert len(matches) == 1
    return matches[0]


def _is_subsequence(part: list[str], whole: list[str]) -> bool:
    remaining = iter(whole)
    return all(entry in remaining for entry in part)


def test_present_creates_the_deploy_directories_it_writes_to() -> None:
    task = _named(TASKS / "present.yml", DIRECTORIES_TASK)
    reference = _k3s_directories_task()
    assert module_of(task) == "ansible.builtin.file"
    file_args = task["ansible.builtin.file"]
    reference_args = reference["ansible.builtin.file"]
    assert file_args["state"] == "directory"
    for key in ("owner", "group", "mode"):
        assert file_args[key] == reference_args[key], key
    assert file_args["path"] == "{{ item }}"
    assert _is_subsequence(task["loop"], reference["loop"])
    assert task["loop"] == [
        "{{ infra_deploy_dir }}",
        "{{ infra_deploy_dir }}/manifests",
        "{{ infra_deploy_dir }}/airgap",
        "{{ infra_deploy_dir }}/airgap/images",
    ]


def test_the_deploy_directories_come_after_every_stop_and_before_the_first_write() -> None:
    names = [t["name"] for t in tasks_in(TASKS / "present.yml")]
    position = names.index(DIRECTORIES_TASK)
    for before in (
        "Stop when there is no listener PAT",
        "Check that Grafana has the dashboard and alert sidecars",
    ):
        assert names.index(before) < position, before
    for after in (
        "Import the runner image from the bundle",
        "Apply the namespace on its own first",
    ):
        assert position < names.index(after), after


def _written_directories() -> set[str]:
    """Directories under infra_deploy_dir that the airgap_images and kube roles copy into."""
    prefix = "{{ infra_deploy_dir }}"
    dirs: set[str] = set()
    for path in (
        ROLES / "airgap_images" / "tasks" / "import.yml",
        ROLES / "kube" / "tasks" / "apply.yml",
    ):
        for task in tasks_in(path):
            args = task.get("ansible.builtin.copy") or task.get("ansible.builtin.template")
            if not args or not str(args.get("dest", "")).startswith(prefix):
                continue
            dest = str(args["dest"])
            dirs.add(dest.rsplit("/", 1)[0])
    return dirs


def test_every_directory_the_pool_writes_into_is_created() -> None:
    written = _written_directories()
    assert len(written) >= 2, written
    created = set(_named(TASKS / "present.yml", DIRECTORIES_TASK)["loop"])
    assert written <= created, written - created
