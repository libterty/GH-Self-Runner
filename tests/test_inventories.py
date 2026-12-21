"""Example inventories, .gitignore rules, and the split of duties between group_vars and the
inventory.

The real hosts.yml and host_vars are not version-controlled (they hold host addresses and user
names); only examples are committed.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import INVENTORIES, ROOT, environments, git, group_vars, load_yaml

# Ansible automatically loads host_vars/<host> plus these extensions (or a directory with that name)
HOST_VARS_SUFFIXES = ("", ".yml", ".yaml", ".json")
EXPECTED_ENVIRONMENTS = {"ci", "local", "server"}
ENVIRONMENT_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
# Reserved addresses for documentation (RFC 5737): if an example writes an IP, it may only use this
# range
DOCUMENTATION_NETWORK = ipaddress.ip_network("192.0.2.0/24")


def example_hosts(env: str) -> list[str]:
    """Hosts in an example inventory: always under all.children.<env>.hosts."""
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    return sorted(inventory["all"]["children"][env]["hosts"])


def host_vars_example(env: str, host: str) -> Path:
    return INVENTORIES / env / "host_vars" / f"{host}.example.yml"


def test_the_tracked_environments_are_valid_environments():
    """There is no list of allowed environments (roles/preflight/tasks/environment.yml): every
    tracked environment must pass the same rules a deploy checks."""
    assert set(environments()) == EXPECTED_ENVIRONMENTS
    for env in environments():
        assert ENVIRONMENT_NAME.match(env), env
        assert (INVENTORIES / env / "group_vars" / f"{env}.yml").is_file(), env
    assert "github_runner_environments" not in group_vars("github_runner.yml")


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_every_environment_has_example_inventory_and_host_vars_per_host(env):
    assert (INVENTORIES / env / "hosts.example.yml").is_file()
    hosts = example_hosts(env)
    assert hosts, f"{env}'s hosts.example.yml has no hosts"
    for host in hosts:
        assert host_vars_example(env, host).is_file(), (
            f"{env}: missing host_vars/{host}.example.yml"
        )


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_example_addresses_are_not_real(env):
    hosts_text = (INVENTORIES / env / "hosts.example.yml").read_text(encoding="utf-8")
    addresses = re.findall(r"ansible_host:\s*(\S+)", hosts_text)
    assert addresses, f"{env}'s example has no ansible_host"
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue  # a host name (for example OrbStack's orb) is not an address
        assert ip in DOCUMENTATION_NETWORK, f"{address} is not a reserved documentation address"


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_example_filenames_are_not_loaded_as_real_host_vars(env):
    for host in example_hosts(env):
        example = host_vars_example(env, host)
        loaded_names = {f"{host}{suffix}" for suffix in HOST_VARS_SUFFIXES}
        assert example.name.endswith(".example.yml")
        assert example.name not in loaded_names, (
            f"{example.name} would be treated by Ansible as a real host_vars"
        )


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_inventory_all_vars_do_not_shadow_group_vars(env):
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    inventory_vars = set(inventory["all"].get("vars") or {})
    defaults = set()
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults |= set(load_yaml(path))
    assert defaults, "group_vars/all has no variables"
    # group_vars/all has higher precedence than the inventory's all.vars, so a value written in
    # all.vars is overridden by the defaults
    assert not inventory_vars & defaults


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_every_host_is_in_the_group_named_after_its_environment(env):
    """group_vars/<env>.yml applies only to this group.

    The example's host is not in the group, and neither is one in a copied hosts.yml.
    """
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    assert set(inventory["all"]) <= {"children"}, (
        "do not put hosts directly in all.hosts, and do not use all.vars"
    )
    assert set(inventory["all"]["children"]) == {env}
    assert example_hosts(env)


def test_inventory_group_vars_are_one_file_per_environment_named_after_it():
    """The inventory's group_vars may only be group_vars/<env>.yml.

    group_vars/all.yml has lower precedence than group_vars/all/ next to the playbook, so values
    written there are overridden by the defaults.
    """
    found = sorted(
        str(p.relative_to(INVENTORIES))
        for env in environments()
        for p in (INVENTORIES / env).glob("group_vars/*")
    )
    expected = sorted(f"{env}/group_vars/{env}.yml" for env in environments())
    print(f"{len(found)} inventory group_vars: {found}")
    assert found == expected


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_environment_group_vars_only_override_known_defaults(env):
    """Every overridden key must be a variable that already exists in group_vars/all/: a misspelled
    key overrides nothing and reports no error."""
    overrides = load_yaml(INVENTORIES / env / "group_vars" / f"{env}.yml") or {}
    defaults = set()
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults |= set(load_yaml(path))
    print(f"{env} overrides {len(overrides)} values")
    assert overrides
    assert set(overrides) <= defaults, set(overrides) - defaults
    text = (INVENTORIES / env / "group_vars" / f"{env}.yml").read_text(encoding="utf-8")
    assert "ansible_host" not in text and "ansible_user" not in text


# ---------------------------------------------------------------------------
# Real ansible-core: the inventory's group_vars/<env>.yml overrides group_vars/all/ next to the
# playbook
# ---------------------------------------------------------------------------

CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


def isolated_inventory(env: str, tmp_path: Path) -> Path:
    """Copy the example inventory and the environment's group_vars into tmp_path/inventory and
    return the copied hosts.example.yml.

    Ansible loads host_vars/<host> from the directory of the inventory file, and the example uses
    the same host name as the real inventory. Running the example in place would also load the
    administrator's untracked host_vars, which may override the values under test, so host_vars is
    left out of the copy.
    """
    source = INVENTORIES / env
    dest = tmp_path / "inventory"
    dest.mkdir()
    shutil.copytree(source / "group_vars", dest / "group_vars")
    return Path(shutil.copy2(source / "hosts.example.yml", dest / "hosts.example.yml"))


def resolved_vars(env: str, names: list[str], tmp_path: Path) -> dict[str, Any]:
    """Run ansible-playbook once with a copy of the example inventory (see isolated_inventory) and
    return the values the host ends up with.

    The playbook sits in a temp directory, with a group_vars next to it linked to the repo's
    group_vars, equivalent to site.yml's location.
    Only debug runs (no connection to a host, no facts gathering).
    """
    uvx = shutil.which("uvx")
    if uvx is None:
        if os.environ.get("CI"):
            pytest.fail(
                "uvx is not available on CI, "
                "so the test that really runs ansible cannot count as passed.",
                pytrace=False,
            )
        pytest.skip("uvx is not available, skipping the test that really runs ansible.")
    assert CORE_VERSION, "ANSIBLE_CORE_VERSION not found in the Makefile"
    (tmp_path / "group_vars").symlink_to(ROOT / "group_vars")
    marker = "RESOLVED_VARS="
    play = [
        {
            "hosts": "all",
            "gather_facts": False,
            "tasks": [
                {
                    "ansible.builtin.debug": {
                        "msg": marker
                        + "{{ {"
                        + ", ".join(f"'{n}': {n}" for n in names)
                        + "} | to_json }}"
                    }
                }
            ],
        }
    ]
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump(play), encoding="utf-8")
    env_vars = {
        **os.environ,
        "ANSIBLE_CONFIG": str(tmp_path / "none.cfg"),
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_STDOUT_CALLBACK": "default",
    }
    result = subprocess.run(
        [
            uvx,
            "--from",
            f"ansible-core=={CORE_VERSION.group(1)}",
            "ansible-playbook",
            "--inventory",
            str(isolated_inventory(env, tmp_path)),
            str(playbook),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
        env=env_vars,
        cwd=tmp_path,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    lines = [line for line in output.splitlines() if marker in line]
    assert len(lines) == 1, output[-4000:]
    payload = lines[0].split(marker, 1)[1].rstrip('"').replace('\\"', '"')
    values = json.loads(payload)
    assert isinstance(values, dict)
    return values


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_inventory_copy_leaves_out_the_untracked_host_vars(env, tmp_path: Path):
    copy = isolated_inventory(env, tmp_path)
    assert copy.parent == tmp_path / "inventory"
    assert copy.read_bytes() == (INVENTORIES / env / "hosts.example.yml").read_bytes()
    assert not (copy.parent / "host_vars").exists()
    source = sorted(p.name for p in (INVENTORIES / env / "group_vars").iterdir())
    copied = sorted(p.name for p in (copy.parent / "group_vars").iterdir())
    print(f"{env}: copied {len(copied)} of {len(source)} group_vars files")
    assert source and copied == source


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_environment_group_vars_win_over_the_playbook_defaults(env, tmp_path: Path):
    overrides = load_yaml(INVENTORIES / env / "group_vars" / f"{env}.yml")
    names = sorted(overrides)
    defaults: dict[str, Any] = {}
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults.update(load_yaml(path))
    changed = [n for n in names if defaults[n] != overrides[n]]
    print(f"{env} overrides {len(names)} values, of which {len(changed)} differ from the defaults")
    assert changed, "no override differs from the defaults, so this test cannot tell which one wins"
    resolved = resolved_vars(env, names, tmp_path)
    assert resolved == {n: overrides[n] for n in names}


def test_group_vars_main_has_the_planned_paths_and_owner():
    main = group_vars("main.yml")
    assert main["infra_deploy_dir"] == "/var/lib/gh-self-runner"
    assert main["infra_helm_path"] == "{{ infra_deploy_dir }}/bin/helm"
    assert main["infra_managed_by"] == "gh-self-runner"


def test_real_inventory_is_ignored_and_examples_are_tracked():
    checked = 0
    for env in environments():
        paths = [f"inventories/{env}/hosts.yml", f"inventories/{env}/ci-runner.vault"]
        paths += [f"inventories/{env}/host_vars/{h}.yml" for h in example_hosts(env)]
        for path in paths:
            assert git("check-ignore", "-q", path).returncode == 0, (
                f"{path} is not blocked by .gitignore"
            )
            checked += 1
        examples = [f"inventories/{env}/hosts.example.yml"]
        examples += [f"inventories/{env}/host_vars/{h}.example.yml" for h in example_hosts(env)]
        for path in examples:
            assert git("check-ignore", "-q", path).returncode == 1, (
                f"{path} is blocked by .gitignore"
            )
            checked += 1
    tracked = git(
        "ls-files", "--cached", "--others", "--exclude-standard", "inventories"
    ).stdout.split()
    print(f"checked {checked} paths, git tracks {len(tracked)} inventory files")
    assert checked >= 5
    assert tracked, "git tracks no example inventory, and the check would turn into an empty set"
    # Encrypted files are not version-controlled either (the repo is public): only examples and the
    # environment-wide group_vars/<env>.yml may be tracked
    # An administrator's own untracked inventories/<env>/group_vars/<env>.yml is allowed too
    shared = {
        f"inventories/{d.name}/group_vars/{d.name}.yml" for d in INVENTORIES.iterdir() if d.is_dir()
    }
    assert all(t.endswith(".example.yml") or t in shared for t in tracked), tracked


# ---------------------------------------------------------------------------
# Resources of every tracked environment, against the machine its group_vars/<env>.yml is sized for
# ---------------------------------------------------------------------------

# memory_mib: the machine's memory; reserve_mib: system and k3s; disk_free_gb: free disk for the
# observability PVCs. The same numbers are in the comments of each group_vars/<env>.yml
MACHINES = {
    # An OrbStack machine with 8 cores, about 8 GiB of memory and about 17 GiB of free disk
    "local": {"memory_mib": 8 * 1024, "reserve_mib": 1536, "disk_free_gb": 17},
    # A native amd64 host with 8 vCPU, 16 GiB of memory and 100 GB of disk
    "server": {"memory_mib": 16 * 1024, "reserve_mib": 1536, "disk_free_gb": 100},
    # A GitHub-hosted ubuntu-24.04 runner of a public repository: 4 vCPU, 16 GiB; GitHub lists 14 GB
    # of SSD, and the workflow frees more by removing preinstalled toolsets
    "ci": {"memory_mib": 16 * 1024, "reserve_mib": 1536, "disk_free_gb": 14},
}


def test_every_tracked_environment_has_a_machine_size():
    assert set(MACHINES) == set(environments())


def _values(env: str) -> dict[str, Any]:
    """The defaults in group_vars/all/ plus the environment's overrides (like Ansible, a whole value
    is replaced, dicts are not merged)."""
    values: dict[str, Any] = {}
    for path in sorted((ROOT / "group_vars" / "all").glob("*.yml")):
        values.update(load_yaml(path))
    values.update(load_yaml(INVENTORIES / env / "group_vars" / f"{env}.yml"))
    # The served repo list is only in host_vars (not version-controlled); this uses the example
    # file, equal to what an operator ends up with after filling in the example
    for host in example_hosts(env):
        values.update(load_yaml(host_vars_example(env, host)))
    return values


def _local_values() -> dict[str, Any]:
    return _values("local")


def _mib(quantity: str) -> int:
    assert quantity.endswith("Mi"), quantity
    return int(quantity.removesuffix("Mi"))


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_pool_passes_the_quota_checks_of_validate_yml(env):
    """Evaluate every assert in validate.yml for real with the environment's values (repos, each
    repo's cap, quota)."""
    from helpers import jinja_env, tasks_in

    values = _values(env)
    jinja = jinja_env()
    checks = 0
    for task in tasks_in(ROOT / "roles" / "github_runner" / "tasks" / "validate.yml"):
        # Only the per-repo one has a loop, and it loops over github_runner_repos
        repos = values["github_runner_repos"] if "loop" in task else [None]
        contexts = [{**values, "item": repo} for repo in repos]
        for context in contexts:
            for expression in task["ansible.builtin.assert"]["that"]:
                assert jinja.compile_expression(expression)(**context), (
                    f"{env}: {task['name']}: {expression}"
                )
                checks += 1
    print(f"validate.yml evaluated {checks} checks for {env}")
    assert checks >= 10
    assert values["github_runner_max_runners"] + 2 <= values["github_runner_quota_pods"], env
    assert (
        values["github_runner_listener_settings"]["perRepoMax"]
        <= values["github_runner_max_runners"]
    ), f"{env}: perRepoMax is above github_runner_max_runners"


def test_the_runner_counts_of_the_tracked_environments():
    assert _values("local")["github_runner_max_runners"] == 2
    assert _values("local")["github_runner_listener_settings"]["perRepoMax"] == 2
    assert _values("server")["github_runner_max_runners"] == 4


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_quota_is_exactly_the_runners_plus_listener_and_reconcile(env):
    values = _values(env)
    runner = values["github_runner_pod_resources"]
    others = [
        values["github_runner_listener_resources"],
        values["github_runner_reconcile_resources"],
    ]
    n = values["github_runner_max_runners"]

    def total(kind: str, key: str) -> int:
        return n * runner[kind][key] + sum(o[kind][key] for o in others)

    assert values["github_runner_quota_cpu_millicores"] == total("limits", "cpu_millicores"), env
    assert values["github_runner_quota_memory_mib"] == total("limits", "memory_mib"), env
    assert values["github_runner_quota_ephemeral_storage_requests_mib"] == total(
        "requests", "ephemeral_storage_mib"
    ), env
    assert values["github_runner_quota_ephemeral_storage_limits_mib"] == total(
        "limits", "ephemeral_storage_mib"
    ), env
    assert values["github_runner_quota_pods"] == n + 2, env


def test_the_local_listener_settings_only_change_the_capacity_minimum_and_the_repo_cap():
    """Ansible does not merge dicts: local copies the whole thing and changes only capacityMin and
    perRepoMax; the other keys are the same as the defaults."""
    default = group_vars("github_runner.yml")["github_runner_listener_settings"]
    local = load_yaml(INVENTORIES / "local" / "group_vars" / "local.yml")[
        "github_runner_listener_settings"
    ]
    assert set(local) == set(default)
    changed = {k for k in default if local[k] != default[k]}
    assert changed == {"capacityMin", "perRepoMax"}
    # The minimum is below the hard cap, so locally you can see slots grow with node usage
    assert local["capacityMin"] < _local_values()["github_runner_max_runners"]


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_memory_requests_fit_and_limits_overcommit_little(env):
    """Scheduling looks at requests: the requests of the observability components, runners, listener
    and reconcile plus the system reservation must fit.
    limits may be slightly overcommitted (runners normally do not use their limits), but not beyond
    1 GiB."""
    values = _values(env)
    machine = MACHINES[env]
    runners = values["github_runner_max_runners"]
    pod = values["github_runner_pod_resources"]
    listener = values["github_runner_listener_resources"]
    reconcile = values["github_runner_reconcile_resources"]
    lgtm = 0
    for name, resources in values["lgtm_resources"].items():
        assert resources["requests"] == resources["limits"], (
            "observability components must be Guaranteed"
        )
        # grafana_sidecar is the value for each sidecar container, and Grafana has two: dashboard
        # and alert
        copies = 2 if name == "grafana_sidecar" else 1
        lgtm += copies * _mib(resources["limits"]["memory"])
    requests = (
        lgtm
        + runners * pod["requests"]["memory_mib"]
        + listener["requests"]["memory_mib"]
        + reconcile["requests"]["memory_mib"]
        + machine["reserve_mib"]
    )
    limits = lgtm + values["github_runner_quota_memory_mib"] + machine["reserve_mib"]
    print(
        f"{env} memory: requests plus reservation {requests}Mi, limits plus reservation {limits}Mi"
    )
    assert requests <= machine["memory_mib"], env
    assert limits <= machine["memory_mib"] + 1024, env


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_the_disk_minimum_covers_the_pvcs_and_fits_the_machine(env):
    values = _values(env)
    pvc_gb = sum(int(v.removesuffix("Gi")) for v in values["lgtm_disk"].values())
    assert values["lgtm_min_free_gb"] >= pvc_gb * 1.75, env  # same calculation as the defaults
    assert values["lgtm_min_free_gb"] < MACHINES[env]["disk_free_gb"], env


def test_the_local_lgtm_resources_have_every_key_of_the_defaults():
    """Ansible does not merge dicts: local copies the whole thing, and with one key missing (for
    example grafana_sidecar) the template cannot find a value."""
    default = group_vars("lgtm.yml")["lgtm_resources"]
    assert set(_local_values()["lgtm_resources"]) == set(default)
