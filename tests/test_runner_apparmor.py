"""The runner Pod AppArmor profile on the host
(docs/prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md).

Static checks only: the profile file, the detection expressions of apparmor_check.yml, the install
and load tasks of apparmor_apply.yml, the order in present.yml, and the removal in absent.yml.
Whether the host's apparmor_parser accepts the profile is only verifiable on the host.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from helpers import ROLES, ROOT, jinja_env, module_of, render_string, tasks_in, when_holds

ROLE = ROLES / "github_runner"
TASKS = ROLE / "tasks"
PRESENT = TASKS / "present.yml"
ABSENT = TASKS / "absent.yml"
CHECK = TASKS / "apparmor_check.yml"
APPLY = TASKS / "apparmor_apply.yml"
PROFILE_FILE = ROLE / "files" / "gh-self-runner-runner.apparmor"
CONFIG_GO = ROOT / "ci-scheduler" / "internal" / "config" / "config.go"
NAME = "gh-self-runner-runner"
Task = dict[str, Any]


def _named(path: Path, name: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"] == name]
    assert len(matches) == 1, f"{path.name}: {name!r} matched {len(matches)} times"
    return matches[0]


def _names(path: Path = PRESENT) -> list[str]:
    return [t["name"] for t in tasks_in(path)]


def _include_name(path: Path, target: str) -> str:
    (found,) = [t for t in tasks_in(path) if t.get("ansible.builtin.include_tasks") == target]
    return str(found["name"])


# ---------------------------------------------------------------------------
# A: the profile file
# ---------------------------------------------------------------------------

DENY_RULES = [
    "deny @{PROC}/* w,",
    "deny @{PROC}/{[^1-9/],[^1-9/][^0-9/],[^1-9s/][^0-9y/][^0-9s/],"
    "[^1-9/][^0-9/][^0-9/][^0-9/]*}/** w,",
    "deny @{PROC}/sys/[^k]** w,",
    "deny @{PROC}/sys/kernel/{?,??,[^s][^h][^m]**} w,",
    "deny @{PROC}/sysrq-trigger rwklx,",
    "deny @{PROC}/kcore rwklx,",
    "deny mount,",
    "deny /sys/[^f]*/** wklx,",
    "deny /sys/f[^s]*/** wklx,",
    "deny /sys/fs/[^c]*/** wklx,",
    "deny /sys/fs/c[^g]*/** wklx,",
    "deny /sys/fs/cg[^r]*/** wklx,",
    "deny /sys/firmware/** rwklx,",
    "deny /sys/devices/virtual/powercap/** rwklx,",
    "deny /sys/kernel/security/** rwklx,",
]


def _profile_lines() -> list[str]:
    return [line.strip() for line in PROFILE_FILE.read_text(encoding="utf-8").splitlines()]


def test_the_profile_file_is_containerds_default_with_the_signal_change() -> None:
    lines = _profile_lines()
    assert "abi <abi/3.0>," in lines
    code = [x for x in lines if x and not x.startswith("# ")]
    assert code[0] == "abi <abi/3.0>,", "the abi line comes first"
    assert code[1] == "#include <tunables/global>"
    assert "#include <abstractions/base>" in lines
    assert f"profile {NAME} flags=(attach_disconnected,mediate_deleted) {{" in lines
    assert "signal (send,receive)," in lines
    assert not [x for x in lines if x.startswith("signal") and "peer=" in x]
    assert f"ptrace (trace,tracedby,read,readby) peer={NAME}," in lines
    assert "umount," in lines
    for rule in DENY_RULES:
        assert rule in lines, rule


def test_the_profile_file_has_no_trace_of_the_old_pool_profile() -> None:
    text = PROFILE_FILE.read_text(encoding="utf-8")
    assert "peer=ci-runner" not in text
    assert "profile ci-runner " not in text
    assert text.lstrip().startswith("#"), "a header comment explains the one change"
    assert "docs/operations/runner-pool.md" in text
    assert "containerd v2.3.7 contrib/apparmor/template.go" in text


def test_the_profile_name_in_the_file_is_the_go_constant() -> None:
    go = re.search(r'RunnerAppArmorProfile\s*=\s*"([^"]+)"', CONFIG_GO.read_text("utf-8"))
    assert go
    assert go.group(1) == NAME
    match = re.search(r"^profile (\S+) ", PROFILE_FILE.read_text("utf-8"), re.MULTILINE)
    assert match
    assert match.group(1) == go.group(1)


# ---------------------------------------------------------------------------
# B: detection
# ---------------------------------------------------------------------------


def _profile_fact(lsm_stdout: str, rc: int = 0, profiles_exist: bool = True) -> str:
    task = _named(CHECK, "Decide whether the runner Pods get an AppArmor profile")
    expression = task["ansible.builtin.set_fact"]["github_runner_apparmor_profile"]
    return render_string(
        expression,
        github_runner_lsm_read={"rc": rc, "stdout": lsm_stdout},
        github_runner_apparmor_interface={"stat": {"exists": profiles_exist}},
    ).strip()


@pytest.mark.parametrize(
    ("lsm", "rc", "profiles", "expected"),
    [
        ("lockdown,capability,landlock,yama,apparmor,bpf\n", 0, True, NAME),
        ("apparmor", 0, True, NAME),
        ("capability,landlock,yama,bpf\n", 0, True, ""),
        ("capability,apparmor\n", 0, False, ""),
        ("capability,apparmor\n", 1, True, ""),
        ("", 0, True, ""),
        ("capability,notapparmor\n", 0, True, ""),
        ("capability,apparmor2\n", 0, True, ""),
    ],
)
def test_the_profile_fact_is_the_name_or_empty(
    lsm: str, rc: int, profiles: bool, expected: str
) -> None:
    assert _profile_fact(lsm, rc, profiles) == expected


# ---------------------------------------------------------------------------
# C: the missing parser stops the run before any host change
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("check_mode", [False, True])
@pytest.mark.parametrize(
    ("profile", "parser_rc", "passes"),
    [(NAME, 0, True), (NAME, 2, False), (NAME, 127, False), ("", 2, True), ("", 0, True)],
)
def test_a_missing_apparmor_parser_stops_before_anything_changes(
    profile: str, parser_rc: int, passes: bool, check_mode: bool
) -> None:
    task = _named(CHECK, "Stop when AppArmor is on but apparmor_parser is missing")
    env = jinja_env()
    variables = {
        "github_runner_apparmor_profile": profile,
        "github_runner_apparmor_parser": {"rc": parser_rc},
        "ansible_check_mode": check_mode,
    }
    held = all(
        bool(env.compile_expression(e)(**variables)) for e in task["ansible.builtin.assert"]["that"]
    )
    assert held is passes
    message = task["ansible.builtin.assert"]["fail_msg"]
    assert "apparmor" in message and "package" in message
    assert "nothing was changed" in message.lower()


def test_the_parser_probe_is_skipped_without_apparmor_and_never_fails_the_task() -> None:
    probe = _named(CHECK, "Look for apparmor_parser")
    assert probe["ansible.builtin.command"]["argv"] == ["apparmor_parser", "--version"]
    assert probe["failed_when"] is False
    assert probe["changed_when"] is False
    assert probe["check_mode"] is False
    assert when_holds(probe, github_runner_apparmor_profile=NAME) is True
    assert when_holds(probe, github_runner_apparmor_profile="") is False


# ---------------------------------------------------------------------------
# D: read-only
# ---------------------------------------------------------------------------

CHECK_MODULES = {
    "ansible.builtin.stat",
    "ansible.builtin.set_fact",
    "ansible.builtin.assert",
    "ansible.builtin.command",
}
ALLOWED_ARGV = [
    ["cat", "/sys/kernel/security/lsm"],
    ["cat", "/sys/kernel/security/apparmor/profiles"],
    ["apparmor_parser", "--version"],
]


def test_apparmor_check_only_reads() -> None:
    tasks = tasks_in(CHECK)
    assert tasks
    for task in tasks:
        assert module_of(task) in CHECK_MODULES, task["name"]
        if module_of(task) == "ansible.builtin.command":
            assert task["ansible.builtin.command"]["argv"] in ALLOWED_ARGV, task["name"]
            assert task["changed_when"] is False, task["name"]
            assert task["check_mode"] is False, task["name"]
            assert "failed_when" in task, task["name"]


def test_the_check_runs_after_the_repo_list_and_before_the_github_lookup() -> None:
    names = _names()
    include = _include_name(PRESENT, "apparmor_check.yml")
    assert (
        names.index("Check the repo list")
        < names.index(include)
        < names.index("Look up each repo on the GitHub API without credentials")
    )


# ---------------------------------------------------------------------------
# E: loaded detection and the load task
# ---------------------------------------------------------------------------


def _loaded_fact(stdout: str) -> bool:
    task = _named(CHECK, "Find out whether the runner profile is loaded")
    expression = task["ansible.builtin.set_fact"]["github_runner_apparmor_loaded"]
    out = render_string(expression, github_runner_apparmor_profiles_read={"stdout": stdout})
    return out.strip() == "True"


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (f"{NAME} (enforce)\n", True),
        (f"docker-default (enforce)\n{NAME} (enforce)\n", True),
        (f"x{NAME} (enforce)\n", False),
        (f"{NAME}-old (enforce)\n", False),
        (f"{NAME}//null-1 (enforce)\n", False),
        ("", False),
    ],
)
def test_loaded_detection_matches_only_the_exact_profile_line(stdout: str, expected: bool) -> None:
    assert _loaded_fact(stdout) is expected


def test_loaded_detection_survives_a_skipped_read() -> None:
    task = _named(CHECK, "Find out whether the runner profile is loaded")
    expression = task["ansible.builtin.set_fact"]["github_runner_apparmor_loaded"]
    out = render_string(expression, github_runner_apparmor_profiles_read={"skipped": True})
    assert out.strip() == "False"


@pytest.mark.parametrize(
    ("changed", "loaded", "runs"),
    [(True, True, True), (True, False, True), (False, False, True), (False, True, False)],
)
def test_the_profile_is_loaded_when_changed_or_not_loaded(
    changed: bool, loaded: bool, runs: bool
) -> None:
    load = _named(APPLY, "Load the runner AppArmor profile into the kernel")
    assert (
        when_holds(
            load,
            github_runner_apparmor_installed={"changed": changed},
            github_runner_apparmor_loaded=loaded,
        )
        is runs
    )


def test_the_load_command_is_exact_and_has_no_error_suppression() -> None:
    load = _named(APPLY, "Load the runner AppArmor profile into the kernel")
    argv = [
        render_string(str(a), github_runner_apparmor_profile=NAME)
        for a in load["ansible.builtin.command"]["argv"]
    ]
    assert argv == [
        "apparmor_parser",
        "--replace",
        "--write-cache",
        f"/etc/apparmor.d/{NAME}",
    ]
    assert "failed_when" not in load
    assert "ignore_errors" not in load


# ---------------------------------------------------------------------------
# F: install
# ---------------------------------------------------------------------------


def test_the_profile_is_installed_validated_before_it_lands() -> None:
    copy = _named(APPLY, "Install the runner AppArmor profile")
    rendered = {
        key: render_string(str(value), github_runner_apparmor_profile=NAME)
        for key, value in copy["ansible.builtin.copy"].items()
    }
    assert rendered == {
        "src": f"{NAME}.apparmor",
        "dest": f"/etc/apparmor.d/{NAME}",
        "owner": "root",
        "group": "root",
        "mode": "0644",
        "validate": "apparmor_parser --skip-kernel-load %s",
    }
    assert "failed_when" not in copy and "ignore_errors" not in copy
    names = _names(APPLY)
    assert names.index(copy["name"]) < names.index(
        "Load the runner AppArmor profile into the kernel"
    )


# ---------------------------------------------------------------------------
# G: order in present.yml
# ---------------------------------------------------------------------------


def test_the_apply_include_sits_between_the_network_policies_and_admission() -> None:
    names = _names()
    include = _include_name(PRESENT, "apparmor_apply.yml")
    assert (
        names.index("Apply the listener and reconcile network policies")
        < names.index(include)
        < names.index("Render the runner Pod admission policy")
    )
    task = _named(PRESENT, include)
    assert when_holds(task, github_runner_apparmor_profile=NAME) is True
    assert when_holds(task, github_runner_apparmor_profile="") is False
    assert "github_runner_apparmor_profile" in str(task["when"])
    assert len(re.findall(r"github_runner_\w+", str(task["when"]))) == 1


# ---------------------------------------------------------------------------
# H: single source of truth
# ---------------------------------------------------------------------------


def test_the_profile_name_is_written_only_in_the_check_the_removal_and_the_file() -> None:
    allowed = {"apparmor_check.yml", "absent.yml", PROFILE_FILE.name}
    found = set()
    for path in ROLE.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(rf"{NAME}(?!:)", text):
            found.add(path.name)
    assert found <= allowed, found - allowed
    assert {"apparmor_check.yml", PROFILE_FILE.name} <= found


def test_the_apply_task_names_the_profile_only_through_the_files_it_ships() -> None:
    """The listener and admission templates read the fact, never the literal name."""
    for template in ("ci-listener.yaml.j2", "ci-runner-admission.yaml.j2"):
        text = (ROLE / "templates" / template).read_text(encoding="utf-8")
        assert "github_runner_apparmor_profile" in text
        assert not re.search(rf"{NAME}(?!:)", text), template


# ---------------------------------------------------------------------------
# I: removal
# ---------------------------------------------------------------------------

PROFILES = ["ci-runner", NAME]


def test_absent_loops_over_the_old_and_the_new_profile() -> None:
    for step in (
        "Look for the AppArmor profile files of the pool",
        "Unload the AppArmor profiles of the pool from the kernel",
        "Delete the AppArmor profile files of the pool",
    ):
        task = _named(ABSENT, step)
        assert task["loop"], step


def test_absent_unloads_before_it_deletes() -> None:
    names = _names(ABSENT)
    order = [
        "Look for the AppArmor profile files of the pool",
        "Look for the AppArmor interface of the kernel",
        "List the AppArmor profiles loaded in the kernel",
        "Unload the AppArmor profiles of the pool from the kernel",
        "Delete the AppArmor profile files of the pool",
    ]
    positions = [names.index(n) for n in order]
    assert positions == sorted(positions)


def _unload_item(name: str, exists: bool) -> dict[str, Any]:
    return {"item": name, "stat": {"exists": exists}}


@pytest.mark.parametrize("name", PROFILES)
@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize("kernel", [True, False])
@pytest.mark.parametrize("loaded", [True, False])
def test_absent_unloads_only_a_present_and_loaded_profile(
    name: str, exists: bool, kernel: bool, loaded: bool
) -> None:
    unload = _named(ABSENT, "Unload the AppArmor profiles of the pool from the kernel")
    stdout = (
        f"other (enforce)\n{name} (enforce)\n"
        if loaded
        else f"other (enforce)\n{name}-x (enforce)\n"
    )
    state = {
        "item": _unload_item(name, exists),
        "github_runner_apparmor_kernel": {"stat": {"exists": kernel}},
        "github_runner_apparmor_listing": {"stdout": stdout if kernel else ""},
    }
    assert when_holds(unload, **state) is (exists and kernel and loaded)
    argv = [render_string(str(a), **state) for a in unload["ansible.builtin.command"]["argv"]]
    assert argv == ["apparmor_parser", "--remove", f"/etc/apparmor.d/{name}"]


def test_absent_deletes_both_files() -> None:
    delete = _named(ABSENT, "Delete the AppArmor profile files of the pool")
    assert delete["ansible.builtin.file"]["state"] == "absent"
    assert delete["loop"] == PROFILES
    for name in PROFILES:
        path = render_string(delete["ansible.builtin.file"]["path"], item=name)
        assert path == f"/etc/apparmor.d/{name}"
    assert _named(ABSENT, "Look for the AppArmor profile files of the pool")["loop"] == PROFILES


def test_absent_lists_loaded_profiles_only_with_the_interface_and_a_file() -> None:
    read = _named(ABSENT, "List the AppArmor profiles loaded in the kernel")
    assert read["ansible.builtin.command"]["argv"] == [
        "cat",
        "/sys/kernel/security/apparmor/profiles",
    ]
    state = {
        "github_runner_apparmor_kernel": {"stat": {"exists": True}},
        "github_runner_apparmor_files": {"results": [_unload_item("ci-runner", True)]},
    }
    assert when_holds(read, **state) is True
    assert (
        when_holds(
            read,
            **{
                **state,
                "github_runner_apparmor_files": {"results": [_unload_item("ci-runner", False)]},
            },
        )
        is False
    )
    assert (
        when_holds(read, **{**state, "github_runner_apparmor_kernel": {"stat": {"exists": False}}})
        is False
    )


# ---------------------------------------------------------------------------
# J: the new profile ships only through apparmor_apply.yml
# ---------------------------------------------------------------------------


def test_the_old_profile_file_is_gone_and_the_new_one_is_applied_only_by_apparmor_apply() -> None:
    assert not (ROLE / "files" / "ci-runner.apparmor").exists()
    assert PROFILE_FILE.is_file()
    assert "/etc/apparmor.d" not in PRESENT.read_text(encoding="utf-8")
    assert "apparmor_parser" not in str(tasks_in(PRESENT))
    copies = [
        (p.name, t["name"])
        for p in sorted(TASKS.glob("*.yml"))
        for t in tasks_in(p)
        if "ansible.builtin.copy" in t and "apparmor" in str(t["ansible.builtin.copy"])
    ]
    assert copies == [("apparmor_apply.yml", "Install the runner AppArmor profile")]


def test_no_regex_in_the_role_relies_on_a_backslash() -> None:
    """A backslash in a Jinja regex is not reliable across ansible-core's templating.

    With ansible-core 2.22, `is search('^gh-self-runner-runner \\(')` in a set_fact
    template reached `re` as `^gh-self-runner-runner (` and failed every deploy
    (measured on 2026-12-22, before anything changed). Use a character class such
    as `[(]` instead of an escape.
    """
    tasks = TASKS.glob("*.yml")
    offenders = [
        f"{path.name}:{number}"
        for path in tasks
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if re.search(r"\b(search|match|regex_search|regex_replace|regex_findall)\(", line)
        and "\\" in line
    ]
    assert offenders == []
