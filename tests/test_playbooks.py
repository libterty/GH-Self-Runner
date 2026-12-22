"""General static checks for playbooks and roles: structure, secrets, leftover claims, airgap,
ordering.

There is no claim or host lock: the install order is decided by site.yml.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    all_tasks,
    argv_text,
    dump,
    include_role_args,
    load_yaml,
    module_of,
    playbook_plays,
    playbook_tasks,
    rel,
)

SITE = ROOT / "site.yml"
DEPLOY_K3S = ROOT / "deploy_k3s.yml"
DEPLOY_OBSERVABILITY = ROOT / "deploy_observability.yml"
DEPLOY_RUNNER = ROOT / "deploy_runner.yml"
Task = dict[str, Any]

EXPECTED_ROLES = {
    "k3s",
    "helm",
    "kube",
    "airgap_images",
    "bundle",
    "observability_fs",
    "github_runner",
    "preflight",
}


def own_yaml_files() -> list[Path]:
    """The repo's own YAML: playbooks, group_vars, inventory, role tasks and so on."""
    files = [*ROOT.glob("*.yml"), *GROUP_VARS.glob("*.yml"), *(ROOT / "inventories").rglob("*.yml")]
    for kind in ("tasks", "handlers", "defaults", "vars"):
        files.extend(ROLES.glob(f"*/{kind}/*.yml"))
    return sorted(set(files))


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def test_every_yaml_file_parses() -> None:
    files = own_yaml_files()
    assert len(files) >= 25, f"found only {len(files)} YAML files, the path may be wrong"
    for path in files:
        load_yaml(path)


def test_every_task_has_a_name() -> None:
    pairs = all_tasks()
    assert len(pairs) >= 40, f"walked only {len(pairs)} tasks"
    unnamed = [f"{rel(p)}: {module_of(t)}" for p, t in pairs if not t.get("name")]
    assert unnamed == []


def _real_roles() -> set[str]:
    return {p.name for p in ROLES.iterdir() if p.is_dir() and (p / "tasks").is_dir()}


def test_the_expected_roles_exist_and_nothing_else() -> None:
    present = {p.name for p in ROLES.iterdir() if p.is_dir()}
    assert present >= EXPECTED_ROLES, EXPECTED_ROLES - present
    for name in EXPECTED_ROLES:
        assert any((ROLES / name).glob("tasks/*.yml")), name
    # No role other than EXPECTED_ROLES: if one is added, think about which deploy playbook it
    # belongs to
    assert _real_roles() == EXPECTED_ROLES


# ---------------------------------------------------------------------------
# Not one claim, host lock or install marker is left
# ---------------------------------------------------------------------------

REMOVED_WORDS = (
    "shared_state",
    "shared_claim",
    "shared_precheck",
    "shared-owner",
    "shared_adopt",
    "install-started",
    "shared_self",
    "shared_peer",
)


def _scanned_files() -> list[Path]:
    """Files under roles/, *.yml at the root, and group_vars/."""
    files = [*ROOT.glob("*.yml")]
    files += [p for p in GROUP_VARS.parent.rglob("*") if p.is_file()]
    files += [p for p in ROLES.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    return sorted(files)


def test_no_claim_or_lock_remains() -> None:
    files = _scanned_files()
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits.extend(f"{path.relative_to(ROOT)}: {word}" for word in REMOVED_WORDS if word in text)
    print(f"scanned {len(files)} files, {len(hits)} hits")
    # The scan scope must not be empty: 0 on both sides looks exactly like "all clean"
    assert len(files) >= 25
    assert hits == []


def test_the_scan_would_catch_a_claim_word(tmp_path: Path) -> None:
    """Negative control: the scanning pattern really catches."""
    sample = tmp_path / "x.yml"
    sample.write_text("when: shared_state.k3s == 'owned'\n", encoding="utf-8")
    text = sample.read_text(encoding="utf-8")
    assert [w for w in REMOVED_WORDS if w in text] == ["shared_state"]


# ---------------------------------------------------------------------------
# Secrets: every task that touches a token or kubeconfig content needs no_log
# ---------------------------------------------------------------------------

SENSITIVE = re.compile(r"token|kubeconfig|api[-_]key|\bsecret\b|ca\.crt|server-ca", re.IGNORECASE)
# Tasks that touch only names or public content and no secret content: state the reason, and do not
# loosen SENSITIVE just to pass the test
NO_LOG_EXEMPT = {
    # Only names the four old probe objects to delete (secret/ci-probe-pat is a name, not content);
    # the "deleted" lines it prints must stay visible so a leftover can be seen
    (
        "github_runner/tasks/remove_probe.yml",
        "Delete the old probe CronJob, PAT Secret, service account and network policy",
    ),
    # The diff shown to people: every line first goes through the masking regex (the values of
    # token, secret, password, key are replaced),
    # verified by test_k3s.py; no_log would hide the diff from people
    ("k3s/tasks/backup_config.yml", "Show what will change"),
    # The k3s error lines shown when the node never becomes Ready: the raw journal is read with
    # no_log, and every shown line first goes through the masking regex (verified by
    # test_k3s.py); no_log would hide the cause from people
    ("k3s/tasks/main.yml", "Show why the node did not become Ready"),
    # Only checks whether the Grafana admin Secret exists (--output name), without reading its
    # content
    ("observability_fs/tasks/grafana_secret.yml", "Look for the Grafana admin Secret"),
    # helm's --kubeconfig carries only a path and does not touch content; values go through stdin,
    # with no secrets
    # (Grafana's password is in the Secret, not in values, verified by test_lgtm_charts.py); helm's
    # error output must stay visible
    (
        "observability_fs/tasks/installed.yml",
        "List the installed release {{ observability_fs_release }}",
    ),
    (
        "observability_fs/tasks/release.yml",
        "Read the values of the installed release {{ observability_fs_release }}",
    ),
    ("observability_fs/tasks/release.yml", "Install or upgrade {{ observability_fs_release }}"),
}
# Tasks that really touch secret content: they must have no_log
MUST_HAVE_NO_LOG = {
    # stdin carries Grafana admin's random password
    (
        "observability_fs/tasks/grafana_secret.yml",
        "Create the Grafana admin Secret with a random password",
    ),
    # config.yaml may carry the cluster token, so the raw diff output must not enter the log (what
    # is shown to people is the masked version)
    ("k3s/tasks/backup_config.yml", "Diff the current file against the new one"),
    # The shared pool's two PATs: read in, hashed, and assembled into a Secret through stdin
    ("github_runner/tasks/present.yml", "Ask for the listener PAT"),
    ("github_runner/tasks/present.yml", "Keep the listener PAT that was typed in"),
    ("github_runner/tasks/present.yml", "Apply the listener PAT Secret"),
    ("github_runner/tasks/present.yml", "Hash the listener PAT"),
    ("github_runner/tasks/reconcile.yml", "Ask for the reconcile PAT"),
    ("github_runner/tasks/reconcile.yml", "Keep the reconcile PAT that was typed in"),
    ("github_runner/tasks/reconcile.yml", "Apply the reconcile PAT Secret"),
    # Decrypt the PAT's encrypted file on the Mac
    ("deploy_runner.yml", "Read the PATs from the encrypted file of this environment"),
}


def _tasks_missing_no_log(pairs: list[tuple[Path, Task]]) -> tuple[int, list[str]]:
    """Return (the number of tasks that touch secret words, the list of those without no_log)."""
    sensitive = 0
    missing: list[str] = []
    for path, task in pairs:
        key = (rel(path), task["name"])
        if not SENSITIVE.search(dump(task)) or key in NO_LOG_EXEMPT:
            continue
        sensitive += 1
        if task.get("no_log") is not True:
            missing.append(f"{key[0]}: {key[1]}")
    return sensitive, missing


def test_every_task_touching_secrets_has_no_log() -> None:
    pairs = all_tasks()
    sensitive, missing = _tasks_missing_no_log(pairs)
    # The tasks that hit are locked separately by the two lists NO_LOG_EXEMPT and MUST_HAVE_NO_LOG;
    # so the scan scope must be printed, and "0 hits" must not look like "covered"
    print(f"scanned {len(pairs)} tasks, {sensitive} touch secret words, {len(missing)} lack no_log")
    assert len(pairs) >= 40
    assert sensitive >= 3
    assert missing == []


def test_the_no_log_check_catches_a_task_that_touches_a_token(tmp_path: Path) -> None:
    """Negative control: a task that touches a token without no_log is caught, and one with no_log
    is not."""
    leaky: Task = {"name": "Read it", "ansible.builtin.command": {"argv": ["cat", "token"]}}
    quiet: Task = {**leaky, "name": "Read it quietly", "no_log": True}
    path = ROLES / "k3s" / "tasks" / "main.yml"
    assert _tasks_missing_no_log([(path, leaky), (path, quiet)]) == (
        2,
        ["k3s/tasks/main.yml: Read it"],
    )


def test_the_exemptions_and_the_no_log_tasks_still_match_a_real_task() -> None:
    found = {(rel(p), t["name"]): t for p, t in all_tasks()}
    assert set(found) >= NO_LOG_EXEMPT | MUST_HAVE_NO_LOG
    for key in MUST_HAVE_NO_LOG:
        assert found[key].get("no_log") is True, key
    for key in NO_LOG_EXEMPT:
        # An exempt task must not carry any content (from-literal, stringData, token values)
        assert not re.search(r"from-literal|from-file|stringData|b64decode", dump(found[key]))


# ---------------------------------------------------------------------------
# --check: read-only commands still run in a dry run, and only those that cannot run are skipped
# ---------------------------------------------------------------------------

COMMAND_MODULES = {"ansible.builtin.command", "ansible.builtin.shell", "ansible.builtin.script"}


def test_read_only_commands_run_in_check_mode_too() -> None:
    offenders = []
    checked = 0
    for path, task in all_tasks():
        if module_of(task) not in COMMAND_MODULES or task.get("changed_when") is not False:
            continue
        checked += 1
        skipped_on_purpose = "ansible_check_mode" in str(task.get("when", ""))
        if task.get("check_mode") is not False and not skipped_on_purpose:
            offenders.append(f"{rel(path)}: {task['name']}")
    print(f"checked {checked} read-only commands, {len(offenders)} violations")
    assert checked >= 8
    assert offenders == []


# ---------------------------------------------------------------------------
# helm lives only in this repo's own directory; the host does not go out to the internet
# ---------------------------------------------------------------------------


def test_nothing_uses_the_shared_helm_location() -> None:
    forbidden = "/usr/local/" + "bin/helm"
    files = _scanned_files()
    offenders = [
        str(p.relative_to(ROOT))
        for p in files
        if forbidden in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert len(files) >= 25
    assert offenders == []


PULL = re.compile(r"\b(docker|ctr|crictl|podman|nerdctl)\b.*\bpull\b")
# The host side (all playbooks and every role except bundle) must not go out to the internet:
# downloads happen only in bundle.yml
OUTBOUND_MODULES = {
    "ansible.builtin.get_url",
    "ansible.builtin.uri",
    "ansible.builtin.apt",
    "ansible.builtin.apt_key",
    "ansible.builtin.apt_repository",
    "ansible.builtin.pip",
    "ansible.builtin.yum",
    "ansible.builtin.dnf",
    "ansible.builtin.package",
    "ansible.builtin.git",
    "ansible.builtin.subversion",
}
OUTBOUND_COMMANDS = re.compile(r"\b(curl|wget|apt|apt-get|pip|pip3|npm|git\s+clone|helm\s+pull)\b")


def test_no_task_pulls_an_image_from_a_registry() -> None:
    for path, task in all_tasks():
        assert not PULL.search(argv_text(task)), f"{rel(path)}: {task['name']}"
        assert not PULL.search(dump(task)), f"{rel(path)}: {task['name']}"


# Exception: before the shared pool deploys, query the GitHub API without credentials to confirm the
# repo is private
# (docs/spec/ci-runner.md#deployment-and-registration). Read-only, downloads nothing;
# images are still imported only from bundle/. Only this role, not extended to any other
OUTBOUND_ROLES = {"bundle", "github_runner"}


def _reaches_the_internet(task: Task) -> bool:
    return module_of(task) in OUTBOUND_MODULES or bool(OUTBOUND_COMMANDS.search(argv_text(task)))


def test_host_side_tasks_never_reach_the_internet() -> None:
    host_side = [
        (p, t)
        for p, t in all_tasks()
        if p.name != "bundle.yml" and rel(p).split("/")[0] not in OUTBOUND_ROLES
    ]
    assert len(host_side) > 30
    for path, task in host_side:
        assert not _reaches_the_internet(task), f"{rel(path)}: {task['name']}"


def test_the_runner_is_the_only_host_side_exception_and_really_downloads() -> None:
    """The exception list is not stale: github_runner really has a task that goes out (checking
    whether the repo is private).

    And only deploy_runner.yml uses it.
    """
    runner = [(p, t) for p, t in all_tasks() if rel(p).split("/")[0] == "github_runner"]
    outbound = [t["name"] for _, t in runner if _reaches_the_internet(t)]
    print(f"github_runner has {len(runner)} tasks, {len(outbound)} go out: {outbound}")
    assert outbound, "github_runner has no task that goes out, so the exception can be removed"
    assert _users_by_role()["github_runner"] == ["deploy_runner.yml"]


# ---------------------------------------------------------------------------
# The order of deploy_k3s.yml and site.yml
# ---------------------------------------------------------------------------


def _role_names(path: Path) -> list[str]:
    return [
        args["name"] for t in playbook_tasks(path) if (args := include_role_args(t)) is not None
    ]


def test_deploy_k3s_order() -> None:
    play = playbook_plays(DEPLOY_K3S)
    assert len(play) == 1
    assert play[0].get("become") is True
    # Create the directories first (pre_tasks), then k3s and helm in order
    pre = [module_of(t) for t in play[0]["pre_tasks"]]
    assert pre == ["ansible.builtin.file"]
    assert _role_names(DEPLOY_K3S) == ["k3s", "helm"]


def test_deploy_k3s_creates_the_deploy_directories_for_root_only() -> None:
    (task,) = playbook_plays(DEPLOY_K3S)[0]["pre_tasks"]
    args = task["ansible.builtin.file"]
    assert args["owner"] == "root"
    assert args["state"] == "directory"
    paths = list(task["loop"])
    assert paths[0] == "{{ infra_deploy_dir }}"
    for sub in ("bin", "manifests", "airgap", "airgap/images", "charts"):
        assert f"{{{{ infra_deploy_dir }}}}/{sub}" in paths, sub
    assert args["mode"] == "0700"
    assert all(p.startswith("{{ infra_deploy_dir }}") for p in paths)


def test_site_runs_preflight_then_the_three_deploy_playbooks_in_order() -> None:
    plays = load_yaml(SITE)
    assert plays[0]["name"].startswith("Preflight")
    imports = [p["ansible.builtin.import_playbook"] for p in plays[1:]]
    # The order is the install order: k3s first, observability next (the shared pool's alerts and
    # dashboards go into Grafana), the shared pool last
    assert imports == ["deploy_k3s.yml", "deploy_observability.yml", "deploy_runner.yml"]
    assert len(plays) == 4
    # Every deploy_*.yml is imported by site.yml once: adding a playbook and forgetting to add it to
    # site turns red here
    deploy_files = sorted(p.name for p in ROOT.glob("deploy_*.yml"))
    print(f"deploy playbooks {len(deploy_files)}: {deploy_files}")
    assert sorted(imports) == deploy_files
    assert len(set(imports)) == len(imports)


def test_site_runs_preflight_before_first_import() -> None:
    plays = load_yaml(SITE)
    first_import = next(i for i, p in enumerate(plays) if "ansible.builtin.import_playbook" in p)
    assert first_import == 1
    assert plays[0]["hosts"] == "all"
    for path in (DEPLOY_K3S, DEPLOY_OBSERVABILITY, DEPLOY_RUNNER):
        assert path.is_file(), path.name
    # Every imported playbook exists, and its path is relative to the directory site.yml is in
    for play in plays[1:]:
        assert (ROOT / play["ansible.builtin.import_playbook"]).is_file()


def test_deploy_k3s_gathers_facts_because_the_k3s_backup_name_uses_them() -> None:
    (play,) = playbook_plays(DEPLOY_K3S)
    assert play.get("gather_facts", True) is not False
    backup = (ROLES / "k3s" / "tasks" / "backup_config.yml").read_text(encoding="utf-8")
    assert "ansible_date_time" in backup


# ---------------------------------------------------------------------------
# Each role is used by only one deploy playbook (bundle only in bundle.yml)
# ---------------------------------------------------------------------------

# Exception: tool roles, which belong to no single component and are used only by other roles
# (include_role to apply manifests),
# and playbooks do not reference them directly
TOOL_ROLES = {"kube"}
# Roles used only by site.yml. None today: preflight is also included by deploy_runner.yml (its
# environment checks, tasks_from environment.yml)
SITE_ONLY_ROLES: set[str] = set()


def _roles_of(path: Path) -> set[str]:
    """The roles a playbook uses directly: include_role, import_role and the play's roles list."""
    names = {a["name"] for t in playbook_tasks(path) if (a := include_role_args(t)) is not None}
    for play in playbook_plays(path):
        for entry in play.get("roles") or []:
            names.add(entry if isinstance(entry, str) else entry.get("role") or entry["name"])
    return names


def _users_by_role() -> dict[str, list[str]]:
    """role name -> the playbooks that use it directly (deploy_*.yml and bundle.yml; site.yml only
    orders, and does not count)."""
    playbooks = [*sorted(ROOT.glob("deploy_*.yml")), ROOT / "bundle.yml"]
    users: dict[str, list[str]] = {name: [] for name in _real_roles()}
    for path in playbooks:
        for name in _roles_of(path):
            users.setdefault(name, []).append(path.name)
    return users


def test_every_role_is_used_by_exactly_one_deploy_playbook() -> None:
    users = _users_by_role()
    print(f"{len(users)} roles: { {k: v for k, v in sorted(users.items())} }")
    assert len(users) >= 7
    exempt = TOOL_ROLES | SITE_ONLY_ROLES
    offenders = {name: v for name, v in users.items() if name not in exempt and len(v) != 1}
    assert offenders == {}
    # No playbook references a role that does not exist
    assert set(users) == _real_roles()


def test_bundle_is_used_only_by_bundle_yml() -> None:
    users = _users_by_role()
    assert users["bundle"] == ["bundle.yml"]
    assert users["observability_fs"] == ["deploy_observability.yml"]


def test_the_tool_and_site_only_exemptions_are_real_exemptions() -> None:
    users = _users_by_role()
    for name in TOOL_ROLES | SITE_ONLY_ROLES:
        assert users[name] == [], (
            f"{name} is used directly by a deploy playbook, so no exception is needed"
        )
    assert "preflight" in _roles_of(SITE)


def test_the_exactly_one_check_catches_a_role_used_twice(tmp_path: Path) -> None:
    """Negative control: two playbooks both using a role other than bundle are caught."""
    first = tmp_path / "a.yml"
    second = tmp_path / "b.yml"
    play = (
        "- hosts: all\n  tasks:\n    - name: x\n"
        "      ansible.builtin.include_role:\n        name: k3s\n"
    )
    first.write_text(play, encoding="utf-8")
    second.write_text(play, encoding="utf-8")
    assert _roles_of(first) == _roles_of(second) == {"k3s"}
    roles_play = "- hosts: localhost\n  roles:\n    - role: bundle\n    - helm\n"
    third = tmp_path / "c.yml"
    third.write_text(roles_play, encoding="utf-8")
    assert _roles_of(third) == {"bundle", "helm"}
