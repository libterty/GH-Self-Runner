"""k3s role: version check and downgrade, where files go, config backup and diff, Memory QoS.

The templates and conditions use only simple Jinja, so they are evaluated directly with jinja2 here,
without running Ansible.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    load_yaml,
    module_of,
    playbook_tasks,
    render_string,
    tasks_in,
    when_holds,
)

K3S = ROLES / "k3s"
MAIN = K3S / "tasks" / "main.yml"
CHECK_VERSION = K3S / "tasks" / "check_version.yml"
DEPLOY_K3S = ROOT / "deploy_k3s.yml"
Task = dict[str, Any]


def named(tasks: list[Task], prefix: str) -> Task:
    matches = [t for t in tasks if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} matched {len(matches)} times"
    return matches[0]


def names(tasks: list[Task]) -> list[str]:
    return [t["name"] for t in tasks]


# ---------------------------------------------------------------------------
# Version check: upgrade only, never downgrade
# ---------------------------------------------------------------------------


def _assert_task() -> Task:
    return named(tasks_in(CHECK_VERSION), "Stop when the installed k3s is newer")


def _version_ok(installed: str, target: str) -> bool:
    that = _assert_task()["ansible.builtin.assert"]["that"]
    env = jinja_env()
    return all(
        env.compile_expression(expr)(k3s_installed_version=installed, k3s_target_version=target)
        for expr in that
    )


def test_k3s_refuses_to_downgrade() -> None:
    """Evaluate the assert's condition with jinja: it fails when the installed version is newer than
    the target, and holds when nothing is installed."""
    cases = [
        ("1.36.9", "1.37.3", True),  # upgrade
        ("1.37.3", "1.37.3", True),  # same version
        ("", "1.37.3", True),  # not installed
        ("1.38.0", "1.37.3", False),  # downgrade: minor
        ("1.37.4", "1.37.3", False),  # downgrade: patch
        ("2.0.0", "1.37.3", False),  # downgrade: major
    ]
    for installed, target, expected in cases:
        assert _version_ok(installed, target) is expected, (installed, target)
    assert len(cases) == 6


def test_the_downgrade_message_names_both_versions() -> None:
    message = _assert_task()["ansible.builtin.assert"]["fail_msg"]
    rendered = render_string(message, k3s_installed_version="1.38.0", k3s_target_version="1.37.3")
    assert "1.38.0" in rendered
    assert "1.37.3" in rendered
    assert "will not downgrade" in rendered


def test_the_target_and_installed_versions_are_plain_numbers() -> None:
    record = named(tasks_in(CHECK_VERSION), "Record the installed and the target")[
        "ansible.builtin.set_fact"
    ]
    out = "k3s version v1.37.3+k3s1 (a1b2c3d4)\ngo version go1.25.1\n"
    installed = render_string(
        record["k3s_installed_version"],
        k3s_binary={"stat": {"exists": True}},
        k3s_version_out={"stdout": out},
    ).strip()
    target = render_string(record["k3s_target_version"], k3s_version="v1.37.3+k3s1").strip()
    assert (installed, target) == ("1.37.3", "1.37.3")
    absent = render_string(
        record["k3s_installed_version"],
        k3s_binary={"stat": {"exists": False}},
        k3s_version_out={"skipped": True},
    ).strip()
    assert absent == ""


def test_an_installed_k3s_whose_version_cannot_be_read_stops_the_run() -> None:
    """A version that cannot be read must not be treated as not installed: otherwise the downgrade
    check would quietly let it through."""
    stop = named(tasks_in(CHECK_VERSION), "Stop when the installed k3s version cannot be read")
    assert module_of(stop) == "ansible.builtin.assert"
    that = stop["ansible.builtin.assert"]["that"]
    env = jinja_env()

    def holds(exists: bool, installed: str) -> bool:
        return all(
            env.compile_expression(expr)(
                k3s_binary={"stat": {"exists": exists}}, k3s_installed_version=installed
            )
            for expr in that
        )

    assert holds(True, "1.37.3")
    assert holds(False, "")
    assert not holds(True, "")


def test_k3s_version_check_runs_before_install_sh_and_in_check_mode() -> None:
    main = tasks_in(MAIN)
    include = named(main, "Check the installed k3s version")
    assert "check_version.yml" in dump(include)
    # The first task: before even the binary is copied, otherwise what is read would be the new
    # version just copied in
    assert main[0] is include
    assert "when" not in include
    install = named(main, "Install k3s as a systemd service")
    assert names(main).index(include["name"]) < names(main).index(install["name"])

    sub = tasks_in(CHECK_VERSION)
    reading = {"ansible.builtin.stat", "ansible.builtin.command"}
    commands = [t for t in sub if module_of(t) in reading]
    assert len(commands) == 2
    for task in commands:
        # It must really read even under --check: a dry run must not let through a deploy that would
        # downgrade
        assert task["check_mode"] is False, task["name"]
        assert task["changed_when"] is False, task["name"]
    # The command that reads the version runs only when the binary exists
    read = named(sub, "Read the installed k3s version")
    assert when_holds(read, k3s_binary={"stat": {"exists": True}})
    assert not when_holds(read, k3s_binary={"stat": {"exists": False}})


def test_k3s_is_unconditional_in_deploy_k3s() -> None:
    uses = [
        t
        for t in playbook_tasks(DEPLOY_K3S)
        if t.get("ansible.builtin.include_role", {}).get("name") == "k3s"
    ]
    assert len(uses) == 1
    assert "when" not in uses[0]
    assert "tasks_from" not in uses[0]["ansible.builtin.include_role"]


# ---------------------------------------------------------------------------
# Files go in infra_deploy_dir
# ---------------------------------------------------------------------------


def test_k3s_files_live_under_infra_deploy_dir() -> None:
    main = tasks_in(MAIN)
    script = named(main, "Copy the k3s install script")["ansible.builtin.copy"]
    assert script["dest"] == "{{ infra_deploy_dir }}/k3s-install.sh"
    install = named(main, "Install k3s as a systemd service")["ansible.builtin.command"]
    assert install["argv"] == ["{{ infra_deploy_dir }}/k3s-install.sh"]

    backup = tasks_in(K3S / "tasks" / "backup_config.yml")
    rendered = named(backup, "Render the new content aside")["ansible.builtin.template"]
    assert rendered["dest"].startswith("{{ infra_deploy_dir }}/manifests/")
    diff = named(backup, "Diff the current file against the new one")
    assert "{{ infra_deploy_dir }}/manifests/" in argv_text(diff)


def test_the_scratch_copy_for_the_diff_never_counts_as_a_change() -> None:
    """On a fresh host the first run skips the scratch copy (no current file), so writing it on the
    second run must not report changed, or a second deploy is never changed=0
    (compatibility.yml)."""
    backup = tasks_in(K3S / "tasks" / "backup_config.yml")
    assert named(backup, "Render the new content aside")["changed_when"] is False


# ---------------------------------------------------------------------------
# Config: backup and diff
# ---------------------------------------------------------------------------


def test_k3s_files_are_backed_up_and_diffed_before_being_overwritten() -> None:
    tasks = tasks_in(MAIN)
    includes = [t for t in tasks if "backup_config.yml" in dump(t) and "memory-qos" not in dump(t)]
    assert len(includes) == 1
    write = named(tasks, "Write the k3s config")
    assert names(tasks).index(includes[0]["name"]) < names(tasks).index(write["name"])
    loop = json.dumps(includes[0]["loop"])
    assert "/etc/rancher/k3s/config.yaml" in loop
    assert "traefik-config.yaml" in loop
    assert "not ansible_check_mode" in str(includes[0]["when"])

    sub = tasks_in(K3S / "tasks" / "backup_config.yml")
    texts = [dump(t) for t in sub]
    diff_at = next(i for i, _ in enumerate(texts) if "diff" in argv_text(sub[i]))
    backup_at = next(i for i, t in enumerate(texts) if ".bak-" in t)
    assert diff_at < backup_at
    backup = sub[backup_at]["ansible.builtin.copy"]
    assert backup["remote_src"] is True
    assert backup["dest"].endswith(".bak-{{ ansible_date_time.iso8601_basic_short }}")
    assert backup["mode"] == "0600"
    # Back up only when the content really differs (diff exit code 1)
    assert when_holds(sub[backup_at], k3s_config_diff={"rc": 1})
    assert not when_holds(sub[backup_at], k3s_config_diff={"rc": 0})


def test_the_diff_shown_to_the_operator_hides_secret_values() -> None:
    show = next(
        t
        for t in tasks_in(K3S / "tasks" / "backup_config.yml")
        if module_of(t) == "ansible.builtin.debug"
    )
    lines = [
        "--- old",
        "+++ new",
        "-token: abc123",
        "+token: def456",
        "-agent-token: zzz",
        '+cluster-secret = "s3cr3t"',
        "-cluster-cidr: 10.0.0.0/16",
        "+cluster-cidr: 10.42.0.0/16",
    ]
    msg = render_string(
        show["ansible.builtin.debug"]["msg"],
        k3s_config_diff={"stdout_lines": lines},
        k3s_config_file={"dest": "/etc/rancher/k3s/config.yaml"},
        ansible_date_time={"iso8601_basic_short": "20261205T100000"},
    )
    for secret in ("abc123", "def456", "zzz", "s3cr3t"):
        assert secret not in msg
    assert "cluster-cidr: 10.42.0.0/16" in msg  # the other lines are shown as usual


CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


@pytest.fixture(scope="module")
def uvx() -> str:
    found = shutil.which("uvx")
    if found is None:
        if os.environ.get("CI"):
            pytest.fail(
                "uvx is not available on CI, so the ansible run cannot pass.", pytrace=False
            )
        pytest.skip("uvx is not available, skipping the test that really runs ansible.")
    assert CORE_VERSION, "ANSIBLE_CORE_VERSION not found in the Makefile"
    return found


def _render_with_ansible(uvx: str, tmp_path: Path, source: str, **variables: Any) -> str:
    """Render a string the way ansible-core does on a host (plain jinja treats backslashes in
    string literals differently, #90): write it to a file with copy on localhost, offline."""
    out = tmp_path / "rendered.txt"
    task = {"ansible.builtin.copy": {"content": source, "dest": str(out), "mode": "0600"}}
    play = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": variables,
            "tasks": [task],
        }
    ]
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump(play), encoding="utf-8")
    version = CORE_VERSION.group(1) if CORE_VERSION else ""
    env = {
        **os.environ,
        "ANSIBLE_CONFIG": str(tmp_path / "none.cfg"),
        "ANSIBLE_LOCALHOST_WARNING": "False",
        "ANSIBLE_NOCOLOR": "1",
    }
    result = subprocess.run(
        [
            uvx,
            "--from",
            f"ansible-core=={version}",
            "ansible-playbook",
            "-i",
            "localhost,",
            str(playbook),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
        env=env,
        cwd=tmp_path,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-4000:]
    return out.read_text(encoding="utf-8")


def test_ansible_shows_the_key_name_and_masks_every_secret_value(uvx: str, tmp_path: Path) -> None:
    show = next(
        t
        for t in tasks_in(K3S / "tasks" / "backup_config.yml")
        if module_of(t) == "ansible.builtin.debug"
    )
    lines = [
        "--- old",
        "+++ new",
        "-token: abc123",
        "+token: def456",
        "-agent-token: zzz",
        '+cluster-secret = "s3cr3t"',
        # The secret word sits after the first separator: everything after that separator is masked
        '+node-label: "key=v4lue"',
        "+kubelet-arg: --psk:pskvalue",
        "-cluster-cidr: 10.0.0.0/16",
        "+cluster-cidr: 10.42.0.0/16",
    ]
    msg = _render_with_ansible(
        uvx,
        tmp_path,
        show["ansible.builtin.debug"]["msg"],
        k3s_config_diff={"stdout_lines": lines},
        k3s_config_file={"dest": "/etc/rancher/k3s/config.yaml"},
        ansible_date_time={"iso8601_basic_short": "20261205T100000"},
    )
    print(repr(msg))
    assert "\\" not in msg
    for secret in ("abc123", "def456", "zzz", "s3cr3t", "v4lue", "pskvalue"):
        assert secret not in msg
    shown = msg.splitlines()
    assert shown[0].startswith("/etc/rancher/k3s/config.yaml will be rewritten;")
    assert shown[1:] == [
        "--- old",
        "+++ new",
        "-token: <masked>",
        "+token: <masked>",
        "-agent-token: <masked>",
        "+cluster-secret = <masked>",
        "+node-label: <masked>",
        "+kubelet-arg: <masked>",
        "-cluster-cidr: 10.0.0.0/16",
        "+cluster-cidr: 10.42.0.0/16",
    ]


# ---------------------------------------------------------------------------
# Versions and variables
# ---------------------------------------------------------------------------


def test_versions_are_exact() -> None:
    import re

    versions = group_vars("versions.yml")
    for key in ("k3s_version", "helm_version"):
        assert re.fullmatch(r"v\d+\.\d+\.\d+(\+k3s\d+)?", versions[key]), key


def test_the_k3s_templates_only_use_variables_that_group_vars_define() -> None:
    """Every variable the templates use must be found in group_vars: if one is missing, the deploy
    fails on the host."""
    variables: dict[str, Any] = {}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        variables.update(group_vars(path.name))
    for template in sorted((K3S / "templates").iterdir()):
        rendered = render_string(template.read_text(encoding="utf-8"), **variables)
        assert rendered.strip(), template.name


@pytest.mark.parametrize("handler", ["Restart k3s"])
def test_the_restart_handler_exists(handler: str) -> None:
    assert names(tasks_in(K3S / "handlers" / "main.yml")) == [handler]


# ---------------------------------------------------------------------------
# --check on a clean host: k3s.service does not exist yet, so it must not be restarted or started
# ---------------------------------------------------------------------------


def test_the_service_unit_is_looked_at_before_install_and_in_check_mode() -> None:
    main = tasks_in(MAIN)
    look = named(main, "Look at the k3s service unit")
    assert module_of(look) == "ansible.builtin.stat"
    assert look["ansible.builtin.stat"]["path"] == "/etc/systemd/system/k3s.service"
    assert look["register"] == "k3s_service_unit"
    # It must be read before install.sh: reading after the install cannot tell "was already there"
    # from "installed this time"
    assert look["check_mode"] is False
    install = named(main, "Install k3s as a systemd service")
    assert names(main).index(look["name"]) < names(main).index(install["name"])


@pytest.mark.parametrize(
    ("check_mode", "unit_exists", "runs"),
    [
        (
            False,
            False,
            True,
        ),  # real deploy: install.sh just installed the service, so it must be started
        (False, True, True),
        (True, True, True),  # --check and the service is already there: reported as usual
        (True, False, False),  # --check on a clean host: the service does not exist at all
    ],
)
def test_restart_and_start_skip_a_missing_service_only_in_check_mode(
    check_mode: bool, unit_exists: bool, runs: bool
) -> None:
    facts = {
        "ansible_check_mode": check_mode,
        "k3s_service_unit": {"stat": {"exists": unit_exists}},
    }
    handler = tasks_in(K3S / "handlers" / "main.yml")[0]
    start = named(tasks_in(MAIN), "Start k3s and enable it at boot")
    for task in (handler, start):
        assert when_holds(task, **facts) is runs, (task["name"], facts)


def test_check_mode_on_a_fresh_host_says_the_cluster_steps_are_not_verified() -> None:
    warn = named(tasks_in(MAIN), "Warn that k3s is not installed yet")
    assert module_of(warn) == "ansible.builtin.debug"
    assert "[WARNING]" in warn["ansible.builtin.debug"]["msg"]

    def shown(check_mode: bool, unit_exists: bool) -> bool:
        unit = {"stat": {"exists": unit_exists}}
        return when_holds(warn, ansible_check_mode=check_mode, k3s_service_unit=unit)

    assert shown(True, False)
    assert not shown(True, True)
    assert not shown(False, False)


# ---------------------------------------------------------------------------
# Memory QoS: the kubelet drop-in config file (k3s's config-dir)
# ---------------------------------------------------------------------------

QOS_DIR = "/var/lib/rancher/k3s/agent/etc/kubelet.conf.d"
QOS_FILE = f"{QOS_DIR}/20-memory-qos.conf"


def _qos_vars(**override: Any) -> dict[str, Any]:
    variables: dict[str, Any] = {}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        variables.update(group_vars(path.name))
    variables.update(override)
    return variables


def _qos_doc(**override: Any) -> dict[str, Any]:
    import yaml

    text = render_string(
        (K3S / "templates" / "kubelet-memory-qos.conf.j2").read_text(encoding="utf-8"),
        **_qos_vars(**override),
    )
    doc = yaml.safe_load(text)
    assert isinstance(doc, dict)
    return doc


def test_memory_qos_variables_default_to_throttling_without_reservation() -> None:
    variables = _qos_vars()
    assert variables["k3s_memory_qos_enabled"] is True
    assert variables["k3s_memory_throttling_factor"] == 0.9
    # 1.37 has only None and TieredReservation; None does not lock memory (no memory.min /
    # memory.low is written)
    assert variables["k3s_memory_reservation_policy"] == "None"


def test_the_kubelet_drop_in_has_the_right_fields_and_types() -> None:
    doc = _qos_doc()
    assert doc["apiVersion"] == "kubelet.config.k8s.io/v1beta1"
    assert doc["kind"] == "KubeletConfiguration"
    factor = doc["memoryThrottlingFactor"]
    assert isinstance(factor, float)  # *float64, must not be a string
    assert factor == 0.9
    policy = doc["memoryReservationPolicy"]
    assert policy == "None"
    assert isinstance(policy, str)  # YAML's None is not null: it must be the string "None"
    assert set(doc) == {"apiVersion", "kind", "memoryThrottlingFactor", "memoryReservationPolicy"}


def test_the_kubelet_drop_in_follows_the_variables() -> None:
    doc = _qos_doc(
        k3s_memory_throttling_factor=0.8, k3s_memory_reservation_policy="TieredReservation"
    )
    assert doc["memoryThrottlingFactor"] == 0.8
    assert doc["memoryReservationPolicy"] == "TieredReservation"


def _qos_tasks() -> tuple[Task, Task, Task]:
    main = tasks_in(MAIN)
    return (
        named(main, "Write the kubelet Memory QoS drop-in"),
        named(main, "Back up the kubelet Memory QoS drop-in before removing it"),
        named(main, "Remove the kubelet Memory QoS drop-in"),
    )


def test_the_drop_in_is_written_only_when_memory_qos_is_enabled() -> None:
    write, _, remove = _qos_tasks()
    assert module_of(write) == "ansible.builtin.template"
    args = write["ansible.builtin.template"]
    assert args["src"] == "kubelet-memory-qos.conf.j2"
    assert args["dest"] == QOS_FILE
    assert args["mode"] == "0600"
    assert when_holds(write, k3s_memory_qos_enabled=True)
    assert not when_holds(write, k3s_memory_qos_enabled=False)
    assert remove["ansible.builtin.file"]["path"] == QOS_FILE
    assert remove["ansible.builtin.file"]["state"] == "absent"
    assert when_holds(remove, k3s_memory_qos_enabled=False)
    assert not when_holds(remove, k3s_memory_qos_enabled=True)


def test_writing_and_removing_the_drop_in_restart_k3s() -> None:
    write, _, remove = _qos_tasks()
    for task in (write, remove):
        assert task["notify"] == "Restart k3s" or "Restart k3s" in task["notify"], task["name"]


def test_the_drop_in_is_backed_up_and_diffed_before_it_is_overwritten() -> None:
    main = tasks_in(MAIN)
    write, backup, remove = _qos_tasks()
    includes = [t for t in main if "backup_config.yml" in dump(t) and QOS_FILE in dump(t)]
    assert len(includes) == 1
    include = includes[0]
    assert "kubelet-memory-qos.conf.j2" in dump(include)
    assert "not ansible_check_mode" in str(include["when"])
    assert when_holds(include, k3s_memory_qos_enabled=True, ansible_check_mode=False)
    assert not when_holds(include, k3s_memory_qos_enabled=False, ansible_check_mode=False)
    order = names(main)
    assert order.index(include["name"]) < order.index(write["name"])
    # When turned off: before deleting, back up to .bak-<time>; the backup's extension is not .conf,
    # so the kubelet does not read it
    assert module_of(backup) == "ansible.builtin.copy"
    copy = backup["ansible.builtin.copy"]
    assert copy["src"] == QOS_FILE
    assert copy["dest"] == f"{QOS_FILE}.bak-{{{{ ansible_date_time.iso8601_basic_short }}}}"
    assert copy["remote_src"] is True
    assert order.index(backup["name"]) < order.index(remove["name"])


def test_the_drop_in_directory_exists_before_the_drop_in_is_written() -> None:
    main = tasks_in(MAIN)
    directories = named(main, "Create the k3s directories on the host")
    assert QOS_DIR in directories["loop"]


def test_the_kubelet_is_not_pointed_at_the_drop_in_through_kubelet_arg() -> None:
    """k3s reads kubelet.conf.d itself through config-dir; config.yaml needs no extra
    kubelet-arg."""
    config = render_string(
        (K3S / "templates" / "config.yaml.j2").read_text(encoding="utf-8"), **_qos_vars()
    )
    assert "kubelet-arg" not in config


@pytest.mark.parametrize(
    ("factor", "policy", "allowed"),
    [
        (0.9, "None", True),
        (0.5, "TieredReservation", True),
        (0, "None", False),
        (1, "None", False),
        (1.5, "None", False),
        (0.9, "Soft", False),
    ],
)
def test_bad_memory_qos_settings_stop_before_the_drop_in_is_written(
    factor: float, policy: str, allowed: bool
) -> None:
    """A wrong factor or policy keeps the kubelet from starting and takes down the whole k3s, so it
    is rejected before the drop-in is written."""
    tasks = tasks_in(MAIN)
    check = named(tasks, "Check the Memory QoS settings before writing them")
    assert names(tasks).index(check["name"]) < names(tasks).index(
        "Write the kubelet Memory QoS drop-in"
    )
    env = jinja_env()
    variables = {
        "k3s_memory_throttling_factor": factor,
        "k3s_memory_reservation_policy": policy,
    }
    held = all(
        bool(env.compile_expression(c)(**variables))
        for c in check["ansible.builtin.assert"]["that"]
    )
    assert held is allowed


def test_waiting_for_the_node_retries_until_it_registers() -> None:
    """On a fresh install the node is not registered yet, and kubectl wait fails at once (no
    matching resources found), so it must retry."""
    wait = next(
        t
        for t in tasks_in(ROLES / "k3s" / "tasks" / "main.yml")
        if t.get("name") == "Wait until the node is Ready"
    )
    assert wait["until"] == "k3s_node_ready.rc == 0"
    assert wait["register"] == "k3s_node_ready"
    assert int(wait["retries"]) * int(wait["delay"]) >= 300


# ---------------------------------------------------------------------------
# When the node never becomes Ready: show why k3s failed, then fail
# ---------------------------------------------------------------------------


def _ready_block() -> Task:
    """The block around the wait, read without flattening so its rescue is visible."""
    blocks = [
        t
        for t in load_yaml(MAIN)
        if any(s.get("name") == "Wait until the node is Ready" for s in t.get("block", []))
    ]
    assert len(blocks) == 1, "the wait must sit in exactly one block"
    return blocks[0]


def _rescue(prefix: str) -> Task:
    return named(_ready_block()["rescue"], prefix)


def test_the_wait_is_skipped_in_check_mode_so_the_rescue_never_runs_there() -> None:
    wait = named(_ready_block()["block"], "Wait until the node is Ready")
    assert not when_holds(wait, ansible_check_mode=True)
    assert when_holds(wait, ansible_check_mode=False)


def test_a_node_that_never_becomes_ready_collects_the_k3s_state_and_errors() -> None:
    rescue = _ready_block()["rescue"]
    state = _rescue("Read the k3s service state")
    journal = _rescue("Read the last k3s log lines")
    assert argv_text(state).startswith("systemctl show k3s")
    for prop in ("ActiveState", "SubState", "NRestarts"):
        assert prop in argv_text(state)
    journal_argv = journal["ansible.builtin.command"]["argv"]
    assert journal_argv[:3] == ["journalctl", "--unit=k3s", "--lines=200"]
    assert "--no-pager" in journal_argv
    # Diagnostics only read, never fail (so they cannot hide the original failure), never count
    # as a change, and also run under --check
    for task in (state, journal):
        assert task["changed_when"] is False, task["name"]
        assert task["failed_when"] is False, task["name"]
        assert task["check_mode"] is False, task["name"]
    # The raw journal stays out of the log; only the filtered and masked lines are shown
    assert journal["no_log"] is True
    # The run still fails at the end, after the diagnostics were shown, and names the original error
    assert module_of(rescue[-1]) == "ansible.builtin.fail"
    assert names(rescue).index(_rescue("Show why")["name"]) < len(rescue) - 1
    assert "ansible_failed_result" in str(rescue[-1]["ansible.builtin.fail"]["msg"])


def _shown(journal: list[str], stderr: str = "error: no matching resources found") -> str:
    show = _rescue("Show why")
    expression = show["vars"]["k3s_journal_errors"].strip().removeprefix("{{").removesuffix("}}")
    errors = jinja_env().compile_expression(expression)(k3s_journal={"stdout_lines": journal})
    assert isinstance(errors, list)
    return render_string(
        json.dumps(show["ansible.builtin.debug"]["msg"]),
        k3s_journal_errors=errors,
        k3s_wait_message=render_string(
            show["vars"]["k3s_wait_message"], ansible_failed_result={"stderr": stderr}
        ),
        k3s_service_state={
            "stdout_lines": ["ActiveState=activating", "SubState=auto-restart", "NRestarts=8"]
        },
    )


def test_the_diagnostics_show_the_error_lines_and_the_restart_count() -> None:
    journal = [
        'Dec 22 10:00:00 h k3s[1]: time="x" level=info msg="Starting k3s"',
        'Dec 22 10:00:01 h k3s[1]: time="x" level=error msg="first error"',
        'Dec 22 10:00:02 h k3s[1]: I1222 10:00:02.000001 1 server.go:1] "kubelet info"',
        'Dec 22 10:00:03 h k3s[1]: E1222 10:00:03.000001 1 kubelet.go:1] "Failed to start'
        ' ContainerManager"',
        'Dec 22 10:00:04 h k3s[1]: time="x" level=fatal msg="kubelet exited"',
        'Dec 22 10:00:05 h k3s[1]: time="x" level=warning msg="Error in a warning"',
    ]
    msg = _shown(journal)
    for kept in ("first error", "Failed to start ContainerManager", "kubelet exited"):
        assert kept in msg
    for dropped in ("Starting k3s", "kubelet info", "Error in a warning"):
        assert dropped not in msg
    assert "NRestarts=8" in msg
    assert "no matching resources found" in msg


def test_the_diagnostics_keep_only_the_last_20_error_lines() -> None:
    journal = [f'h k3s[1]: time="x" level=error msg="error number {i:03d}"' for i in range(50)]
    msg = _shown(journal)
    assert "error number 049" in msg
    assert "error number 030" in msg
    assert "error number 029" not in msg


def test_the_diagnostics_mask_secret_values_in_log_lines() -> None:
    journal = [
        'h k3s[1]: time="x" level=error msg="bad join" token=K10abc::server:s3cr3t',
        'h k3s[1]: time="x" level=error msg="bad login" password: hunter2',
        'h k3s[1]: time="x" level=error msg="bad psk" --vpn-psk="two words"',
        'h k3s[1]: time="x" level=error msg="cannot read key file /etc/k3s/server.key"',
    ]
    msg = _shown(journal)
    for secret in ("s3cr3t", "hunter2", "two words"):
        assert secret not in msg
    assert "bad join" in msg
    # A line that only mentions a key, with no value after it, is shown as it is
    assert "cannot read key file /etc/k3s/server.key" in msg


def test_the_diagnostics_filter_uses_no_backslash() -> None:
    """Ansible passes a backslash in a Jinja string literal through as it is, while the plain
    Jinja these tests use unescapes it, so a pattern with a backslash could pass here and match
    differently on the host."""
    assert "\\" not in _rescue("Show why")["vars"]["k3s_journal_errors"]


def test_the_diagnostics_say_so_when_no_error_line_was_found() -> None:
    msg = _shown(['h k3s[1]: time="x" level=info msg="all quiet"'], stderr="timed out")
    assert "no level=fatal, level=error or klog E lines" in msg
    assert "timed out" in msg
