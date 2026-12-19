"""The preflight data disk measurement in site.yml: the same check and the same threshold as
deploy_observability.yml.

The filesystem holding the local-path directory carries the Loki and Grafana PVCs and containerd's
images, and when the free space falls below
lgtm_min_free_gb it stops before touching the host.
The judgment itself (the pure function in disk_check.py) is tested in test_observability_fs.py.
"""

from __future__ import annotations

from helpers import ROLES, ROOT, group_vars, include_role_args, module_of, playbook_plays, tasks_in

DISK_TASKS = ROLES / "observability_fs" / "tasks" / "disk.yml"
AS_ROOT = {"name": "observability_fs", "tasks_from": "disk.yml", "apply": {"become": True}}


def test_site_runs_the_disk_check_as_root_in_the_preflight_play() -> None:
    # /var/lib/rancher/k3s is root 0700, so a normal user cannot even tell whether storage exists.
    # The whole play of deploy_observability.yml already uses become, and only site.yml's preflight
    # needs this added
    preflight = playbook_plays(ROOT / "site.yml")[0]
    includes = [include_role_args(t) for t in preflight["pre_tasks"]]
    assert AS_ROOT in includes
    assert playbook_plays(ROOT / "deploy_observability.yml")[0]["become"] is True


def test_the_check_uses_the_observability_threshold_on_the_local_path_disk() -> None:
    tasks = tasks_in(DISK_TASKS)
    script = next(t for t in tasks if module_of(t) == "ansible.builtin.script")
    cmd = script["ansible.builtin.script"]["cmd"]
    assert "--min-free-gb {{ lgtm_min_free_gb | quote }}" in cmd
    assert "{{ lgtm_local_path_dir | quote }}" in cmd
    lgtm = group_vars("lgtm.yml")
    assert lgtm["lgtm_local_path_dir"] == "/var/lib/rancher/k3s/storage"
    assert lgtm["lgtm_min_free_gb"] > 0


def test_the_check_is_read_only_and_runs_in_a_dry_run_too() -> None:
    tasks = tasks_in(DISK_TASKS)
    script = next(t for t in tasks if module_of(t) == "ansible.builtin.script")
    assert script["changed_when"] is False
    assert script["check_mode"] is False
    assert {module_of(t) for t in tasks} == {
        "ansible.builtin.script",
        "ansible.builtin.set_fact",
        "ansible.builtin.fail",
    }


def test_there_is_only_one_disk_check_script() -> None:
    """There is no second percentage-based check: the threshold is only lgtm_min_free_gb."""
    scripts = sorted(p.name for p in ROLES.glob("*/files/*disk*.py"))
    assert scripts == ["disk_check.py"]
    assert not (ROLES / "preflight" / "files").exists()
