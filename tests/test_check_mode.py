"""--check on a clean host: k3s is not installed yet, so steps that read the cluster are
skipped with a warning and the dry run continues to the end.

Whether the cluster is there is decided by roles/kube/tasks/detect.yml: it probes the API only under
--check,
and puts the result in kube_cluster_reachable.
A real run does not probe and always treats the cluster as present, as before; --check with the
cluster present also behaves as before.
"""

from __future__ import annotations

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
    all_tasks,
    argv_text,
    include_role_args,
    module_of,
    rel,
    render_string,
    task_files,
    tasks_in,
    when_holds,
)

DETECT = ROLES / "kube" / "tasks" / "detect.yml"
COMMAND_MODULES = {"ansible.builtin.command", "ansible.builtin.shell"}
# Commands that read the cluster: k3s kubectl, k3s ctr, and this repo's helm
CLUSTER_COMMAND = re.compile(r"\bk3s (kubectl|ctr)\b|helm_path")
Task = dict[str, Any]


def _named(path: Path, prefix: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} matched {len(matches)} times"
    return matches[0]


# ---------------------------------------------------------------------------
# Detection: probe only under --check, and only once per run
# ---------------------------------------------------------------------------


def test_the_probe_reads_the_api_only_in_check_mode_and_never_fails() -> None:
    probe = _named(DETECT, "Probe the cluster API")
    assert argv_text(probe) == "k3s kubectl get --raw /readyz"
    assert probe["changed_when"] is False
    assert probe["check_mode"] is False
    # A failed probe is the answer (the cluster is absent), not an error
    assert probe["failed_when"] is False
    assert probe["register"] == "kube_cluster_probe"
    assert when_holds(probe, ansible_check_mode=True) is True
    # A real run does not probe: same behavior as before this file existed
    assert when_holds(probe, ansible_check_mode=False) is False
    # Already probed (by an earlier role or play): do not probe again
    assert when_holds(probe, ansible_check_mode=True, kube_cluster_reachable=False) is False


@pytest.mark.parametrize(
    ("check_mode", "probe", "reachable"),
    [
        (
            False,
            {"skipped": True},
            True,
        ),  # real run: always treated as present; if it cannot be read the original task fails
        (True, {"rc": 0, "stdout": "ok"}, True),  # --check with the cluster present: same as before
        (
            True,
            {"rc": 1, "stderr": "connection refused"},
            False,
        ),  # k3s installed but the API does not answer
        (True, {"rc": 2, "msg": "No such file or directory"}, False),  # clean host: no k3s
    ],
)
def test_the_cluster_counts_as_reachable_unless_a_dry_run_probe_failed(
    check_mode: bool, probe: dict[str, Any], reachable: bool
) -> None:
    record = _named(DETECT, "Record whether the cluster can be read")
    expression = record["ansible.builtin.set_fact"]["kube_cluster_reachable"]
    rendered = render_string(expression, ansible_check_mode=check_mode, kube_cluster_probe=probe)
    assert rendered.strip() == str(reachable)
    assert when_holds(record, ansible_check_mode=check_mode) is True
    assert when_holds(record, ansible_check_mode=check_mode, kube_cluster_reachable=True) is False


def _includes_detect(task: Task) -> bool:
    args = include_role_args(task)
    if args is not None:
        return args.get("name") == "kube" and args.get("tasks_from") == "detect.yml"
    return task.get("ansible.builtin.include_tasks") == "detect.yml"


def test_every_task_file_that_uses_the_fact_detects_the_cluster_first() -> None:
    """Using kube_cluster_reachable without defining it fails outright: the task file that uses it
    must include detect.yml first."""
    users = 0
    for path in task_files():
        if path == DETECT:
            continue
        tasks = tasks_in(path)
        using = [i for i, t in enumerate(tasks) if "kube_cluster_reachable" in str(t.get("when"))]
        if not using:
            continue
        users += 1
        detects = [i for i, t in enumerate(tasks) if _includes_detect(t)]
        assert detects, (
            f"{rel(path)} uses kube_cluster_reachable without including detect.yml first"
        )
        assert detects[0] < using[0], rel(path)
    print(f"task files that use kube_cluster_reachable: {users}")
    assert users >= 3


# ---------------------------------------------------------------------------
# Every cluster read that also runs in a dry run must either be skipped or not fail when the cluster
# is absent
# ---------------------------------------------------------------------------


def _survives_a_missing_cluster(task: Task) -> bool:
    when = str(task.get("when", ""))
    # Skip condition: the cluster cannot be read, or the whole --check does not run it (for example
    # waiting for Ready)
    if "kube_cluster_reachable" in when or "not ansible_check_mode" in when:
        return True
    failed_when = task.get("failed_when")
    return failed_when is False or "ansible_check_mode" in str(failed_when)


def test_every_cluster_read_that_runs_in_check_mode_survives_a_missing_cluster() -> None:
    reads = 0
    offenders = []
    for path, task in all_tasks():
        if module_of(task) not in COMMAND_MODULES or task.get("check_mode") is not False:
            continue
        if not CLUSTER_COMMAND.search(argv_text(task)):
            continue
        reads += 1
        if not _survives_a_missing_cluster(task):
            offenders.append(f"{rel(path)}: {task['name']}")
    print(
        f"cluster reads that also run under --check: {reads}, "
        f"of which fail when the cluster is absent: {len(offenders)}"
    )
    assert reads >= 4
    assert offenders == []


def test_the_survival_check_catches_a_cluster_read_that_would_fail() -> None:
    """Negative control: a cluster read with no when and no relaxed failed_when is caught."""
    bare: Task = {
        "name": "Read it",
        "ansible.builtin.command": {"argv": ["k3s", "kubectl", "get", "nodes"]},
        "check_mode": False,
    }
    assert not _survives_a_missing_cluster(bare)
    assert _survives_a_missing_cluster({**bare, "when": "kube_cluster_reachable | bool"})
    assert _survives_a_missing_cluster({**bare, "failed_when": False})
    assert _survives_a_missing_cluster({**bare, "when": "not ansible_check_mode"})


# ---------------------------------------------------------------------------
# Real ansible-core: --check runs to the end when k3s is absent, and prints what was skipped
# ---------------------------------------------------------------------------

CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


@pytest.fixture(scope="module")
def uvx() -> str:
    found = shutil.which("uvx")
    if found is None:
        if os.environ.get("CI"):
            pytest.fail(
                "uvx is not available on CI, "
                "so the test that really runs ansible cannot count as passed.",
                pytrace=False,
            )
        pytest.skip("uvx is not available, skipping the test that really runs ansible.")
    assert CORE_VERSION, "ANSIBLE_CORE_VERSION not found in the Makefile"
    return found


def _fake_bundle(
    root: Path, images: list[dict[str, str]], charts: tuple[str, ...] = (), pinned: str = ""
) -> Path:
    """Files that --check reads: SHA256SUMS and the tarball of every image.

    The content does not matter: --check does not verify sha256.
    """
    bundle = root / "bundle"
    (bundle / "images").mkdir(parents=True)
    lines = []
    for image in images:
        name = "images/" + re.sub(r"[/:@]", "_", image["ref"]) + ".tar"
        (bundle / name).write_bytes(b"not a real image")
        lines.append(f"{'0' * 64}  {name}")
    if charts:
        (bundle / "charts").mkdir()
    for chart in charts:
        (bundle / "charts" / chart).write_bytes(b"not a real chart")
    # Charts with a pinned sha256 (LGTM): the SHA256SUMS line must equal versions.yml, and --check
    # compares only that line
    lines += pinned.splitlines()
    (bundle / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bundle.chmod(0o755)
    (bundle / "SHA256SUMS").chmod(0o644)
    return bundle


def run_check_without_cluster(
    uvx: str, tmp_path: Path, tasks: list[Task], extra: list[str] | None = None
) -> str:
    """Run the tasks on localhost with --check; any k3s on PATH always fails (the API does not
    answer). Returns the output."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    k3s = fake_bin / "k3s"
    k3s.write_text(
        "#!/bin/sh\necho 'The connection to the server 127.0.0.1:6443 was refused' >&2\nexit 1\n",
        encoding="utf-8",
    )
    k3s.chmod(0o755)
    playbook = tmp_path / "play.yml"
    # Gather facts like deploy_*.yml does (the templates use the host name)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": True, "tasks": tasks}]
    playbook.write_text(yaml.safe_dump(play, allow_unicode=True), encoding="utf-8")
    command = [
        uvx,
        "--from",
        f"ansible-core=={CORE_VERSION.group(1) if CORE_VERSION else ''}",
        "ansible-playbook",
        str(playbook),
        "--check",
    ]
    for group_vars_file in sorted(GROUP_VARS.glob("*.yml")):
        command += ["-e", f"@{group_vars_file}"]
    command += [
        "-e",
        f"infra_deploy_dir={tmp_path / 'deploy'}",
        "-e",
        f"bundle_dir={tmp_path / 'bundle'}",
        *(extra or []),
    ]
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "ANSIBLE_ROLES_PATH": str(ROLES),
        "ANSIBLE_CONFIG": str(tmp_path / "none.cfg"),
        "ANSIBLE_LOCALHOST_WARNING": "False",
        "ANSIBLE_NOCOLOR": "1",
    }
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=300, env=env, cwd=tmp_path
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    assert "failed=0" in output
    return output


def _include(role: str, tasks_from: str = "main.yml", **variables: Any) -> Task:
    task: Task = {"ansible.builtin.include_role": {"name": role, "tasks_from": tasks_from}}
    if variables:
        task["vars"] = variables
    return task


def _assert_no_release_reported(output: str) -> None:
    """When the cluster cannot be read it already warns "treated as not installed", so it must not
    also report that a helm release would be installed (#44)."""
    assert "--check: helm release" not in output


def test_a_dry_run_without_a_cluster_gets_through_the_observability_stack(
    uvx: str, tmp_path: Path
) -> None:
    images = yaml.safe_load((GROUP_VARS / "images.yml").read_text(encoding="utf-8"))
    versions = yaml.safe_load((GROUP_VARS / "versions.yml").read_text(encoding="utf-8"))
    charts = versions["lgtm_charts"]
    files = {f"{c['name']}-{c['version']}.tgz": c["sha256"] for c in charts.values()}
    pinned = "\n".join(f"{sha}  charts/{name}" for name, sha in files.items())
    _fake_bundle(tmp_path, images["lgtm_images"], charts=tuple(files), pinned=pinned)
    output = run_check_without_cluster(
        uvx,
        tmp_path,
        [
            _include("airgap_images", airgap_images_list="{{ lgtm_images }}"),
            _include("observability_fs"),
        ],
        # What is measured is the disk of the machine running the tests, unrelated to the host
        extra=["-e", "lgtm_min_free_gb=0"],
    )
    warnings = [line for line in output.splitlines() if "[WARNING] --check" in line]
    print("\n".join(warnings))
    for skipped in (
        "monitoring-namespace",
        "Grafana",
        *(f"helm release {release} was not read" for release in charts),
    ):
        assert any(skipped in line for line in warnings), skipped
    _assert_no_release_reported(output)
