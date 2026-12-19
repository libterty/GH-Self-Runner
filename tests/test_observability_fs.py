"""observability_fs role (Loki, Grafana, Alloy): how helm is used, idempotency, secrets, the disk
check, ordering.

Conditions and templates are evaluated for real with jinja2, without running Ansible or touching a
cluster.
The bundle's download and packaging are in test_bundle.py, airgap_images is in
test_airgap_images.py,
and what the charts render is in test_lgtm_charts.py.
"""

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    ROLES,
    ROOT,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    kubectl_verb,
    module_of,
    render_string,
    tasks_in,
    when_holds,
)

FS = ROLES / "observability_fs" / "tasks"


def _variables(**overrides: Any) -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
    }
    variables.update(overrides)
    return variables


def _named(tasks: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    matches = [t for t in tasks if t["name"].startswith(prefix)]
    assert len(matches) == 1, (
        f"{prefix!r} matched {len(matches)} times: {[t['name'] for t in matches]}"
    )
    return matches[0]


def _all_fs_tasks() -> list[dict[str, Any]]:
    return [t for path in sorted(FS.glob("*.yml")) for t in tasks_in(path)]


def _args(task: dict[str, Any], **variables: Any) -> list[str]:
    """The task's argv, with variables really substituted."""
    merged = _variables(**variables)
    return [render_string(str(a), **merged) for a in task[module_of(task)]["argv"]]


# ---------------------------------------------------------------------------
# Roles and files
# ---------------------------------------------------------------------------


def test_the_role_has_the_files_the_design_asks_for() -> None:
    templates = {p.name for p in (ROLES / "observability_fs" / "templates").iterdir()}
    assert templates == {
        "alloy.yaml.j2",
        "grafana-sidecar-rbac.yaml.j2",
        "grafana.yaml.j2",
        "loki.yaml.j2",
        "monitoring-namespace.yaml.j2",
        "monitoring-networkpolicy.yaml.j2",
    }
    assert (FS / "main.yml").is_file()
    files = {p.name for p in (ROLES / "observability_fs" / "files").iterdir() if p.is_file()}
    # No CI dashboards or alert rules: those are put into ConfigMaps by the github_runner role
    assert files == {"disk_check.py"}
    assert {p.name for p in FS.glob("*.yml")} == {
        "check.yml",
        "chart.yml",
        "disk.yml",
        "grafana_secret.yml",
        "installed.yml",
        "main.yml",
        "release.yml",
    }


# ---------------------------------------------------------------------------
# helm: the Secret driver, infra's helm, secrets stay out of argv
# ---------------------------------------------------------------------------


def _helm_tasks() -> list[dict[str, Any]]:
    found = [t for t in _all_fs_tasks() if "infra_helm_path" in dump(t)]
    assert len(found) >= 3
    return found


def test_every_helm_call_uses_the_infra_helm_and_the_secret_driver() -> None:
    for task in _helm_tasks():
        argv = task[module_of(task)]["argv"]
        assert argv[0] == "{{ infra_helm_path }}", task["name"]
        # Shared components use the default Secret driver: so these releases are visible when
        # someone else takes over or looks with another helm.
        # Not configmap, and not dependent on host environment variables
        assert task["environment"] == {"HELM_DRIVER": "secret"}, task["name"]
        assert "--kubeconfig" in argv, task["name"]
        assert argv[argv.index("--kubeconfig") + 1] == "/etc/rancher/k3s/k3s.yaml"
    # The helm task only installs the release and does not touch ConfigMaps
    text = " ".join(str(t) for t in _helm_tasks()).lower()
    assert "configmap" not in text
    assert "helm_driver=configmap" not in text


def test_the_comment_explains_why_the_secret_driver() -> None:
    source = (FS / "installed.yml").read_text(encoding="utf-8")
    assert "Secret driver" in source
    assert "other helm" in source


def test_observability_fs_uses_kube_and_infra_helm() -> None:
    """apply always goes through kube, and helm uses only infra_helm_path."""
    files = sorted((ROLES / "observability_fs").rglob("*"))
    texts = {
        p: p.read_text(encoding="utf-8")
        for p in files
        if p.is_file() and p.suffix in {".yml", ".j2"}
    }
    print(f"scanned {len(texts)} files")
    assert len(texts) >= 12
    tasks = tasks_in(FS / "main.yml")
    applied = [
        t for t in tasks if (t.get("ansible.builtin.include_role") or {}).get("name") == "kube"
    ]
    assert len(applied) == 3
    assert {t["ansible.builtin.include_role"]["tasks_from"] for t in applied} == {"apply.yml"}
    helm = _helm_tasks()
    assert len(helm) >= 3
    for task in helm:
        assert task[module_of(task)]["argv"][0] == "{{ infra_helm_path }}"


def test_no_task_uses_the_shared_helm_or_a_collection() -> None:
    text = "\n".join(p.read_text(encoding="utf-8") for p in FS.glob("*.yml"))
    assert "kubernetes.core" not in text
    assert "/usr/local/" + "bin/helm" not in text
    assert (
        "helm pull" not in text
    )  # the host does not go out to the internet: downloads are in bundle.yml


def test_the_install_reads_values_from_stdin_and_never_puts_values_in_argv() -> None:
    install = next(t for t in _helm_tasks() if "upgrade" in t[module_of(t)]["argv"])
    argv = install[module_of(install)]["argv"]
    assert argv[1:3] == ["upgrade", "--install"]
    assert "--wait" in argv
    assert argv[argv.index("--values") + 1] == "-"
    assert not {"--set", "--set-string", "--set-file", "--set-json"} & set(argv)
    assert "to_json" in install[module_of(install)]["stdin"]
    assert "--create-namespace" not in argv  # the namespace is created by namespace.yaml.j2


def test_the_chart_comes_from_the_verified_local_file_not_a_repo() -> None:
    install = next(t for t in _helm_tasks() if "upgrade" in t[module_of(t)]["argv"])
    argv = _args(
        install,
        observability_fs_release="loki",
        observability_fs_chart_file="loki-7.7.0.tgz",
    )
    chart = argv[4]
    assert chart == "/var/lib/gh-self-runner/charts/loki-7.7.0.tgz"
    assert "--repo" not in argv
    assert "--version" not in argv


# ---------------------------------------------------------------------------
# Idempotency: if the release is there and the values are unchanged, do not install
# ---------------------------------------------------------------------------


def _needs_install(installed: dict[str, Any], current: Any, values: dict[str, Any]) -> bool:
    task = _named(tasks_in(FS / "release.yml"), "Work out whether")
    expression = task["ansible.builtin.set_fact"]["observability_fs_needs_install"]
    out = render_string(
        expression,
        observability_fs_installed=installed,
        observability_fs_current_values={"stdout": json.dumps(current)},
        observability_fs_values=values,
        observability_fs_chart=group_vars("versions.yml")["lgtm_charts"]["loki"],
    )
    return out.strip().lower() == "true"


DEPLOYED = {"name": "loki", "chart": "loki-7.7.0", "status": "deployed"}
VALUES = {"loki": {"auth_enabled": False}, "singleBinary": {"replicas": 1}}


def test_an_installed_release_with_the_same_chart_and_values_is_left_alone() -> None:
    assert _needs_install(DEPLOYED, VALUES, VALUES) is False
    # The order of keys does not affect the comparison
    assert _needs_install(DEPLOYED, dict(reversed(list(VALUES.items()))), VALUES) is False


@pytest.mark.parametrize(
    ("installed", "current", "why"),
    [
        ({}, None, "not installed yet"),
        ({**DEPLOYED, "chart": "loki-7.6.0"}, VALUES, "different chart version"),
        ({**DEPLOYED, "status": "failed"}, VALUES, "the last install was broken"),
        ({**DEPLOYED, "status": "pending-upgrade"}, VALUES, "the last run was interrupted"),
        (DEPLOYED, {**VALUES, "loki": {"auth_enabled": True}}, "values changed"),
        (DEPLOYED, {"singleBinary": {"replicas": 1}}, "one key missing"),
        (DEPLOYED, {**VALUES, "extra": 1}, "one key extra"),
        (DEPLOYED, None, "currently no user-supplied values at all"),
    ],
)
def test_a_missing_old_or_different_release_is_installed(
    installed: dict[str, Any], current: Any, why: str
) -> None:
    assert _needs_install(installed, current, VALUES) is True, why


def test_the_install_only_runs_when_needed_and_reads_never_report_changed() -> None:
    tasks = tasks_in(FS / "release.yml")
    install = next(t for t in tasks if "upgrade" in dump(t) and "--install" in dump(t))
    assert when_holds(install, observability_fs_needs_install=True)
    assert not when_holds(install, observability_fs_needs_install=False)
    assert install["changed_when"] is True
    for task in tasks:
        if module_of(task) == "ansible.builtin.command" and task is not install:
            assert task["changed_when"] is False, task["name"]
            assert task["check_mode"] is False, task["name"]


def _check_tasks() -> list[dict[str, Any]]:
    return tasks_in(FS / "check.yml")


def _chart_passes(installed_chart: str, target: str = "7.7.0") -> bool:
    env = jinja_env()
    variables = {
        "observability_fs_installed": {"chart": installed_chart},
        "observability_fs_chart": {"name": "loki", "version": target},
    }
    asserts = [t for t in _check_tasks() if module_of(t) == "ansible.builtin.assert"]
    assert len(asserts) == 2  # first understand the version, then compare sizes
    return all(
        env.compile_expression(expr)(**variables)
        for task in asserts
        for expr in task["ansible.builtin.assert"]["that"]
    )


def test_a_release_with_a_newer_chart_than_the_target_stops_the_run() -> None:
    assert _chart_passes("loki-7.6.0")
    assert _chart_passes("loki-7.7.0")
    assert not _chart_passes("loki-7.8.0")
    assert not _chart_passes("loki-8.0.0")
    assert _chart_passes("some-chart-name-6.2.3", "6.2.3")
    assert not _chart_passes("some-chart-name-6.3.0", "6.2.3")


def test_a_pre_release_suffix_is_compared_by_its_numbers_and_never_crashes() -> None:
    assert _chart_passes("loki-7.7.0-rc.1")
    assert _chart_passes("loki-7.6.9-beta")
    assert _chart_passes("loki-7.7.0+build.5")
    assert not _chart_passes("loki-7.8.0-rc.1")


def test_a_chart_version_it_cannot_read_fails_with_a_clear_message() -> None:
    parse = next(t for t in _check_tasks() if module_of(t) == "ansible.builtin.assert")
    assert "Cannot read" in parse["ansible.builtin.assert"]["fail_msg"]
    env = jinja_env()
    for chart in ("garbage", "loki", "loki-latest"):
        ok = all(
            env.compile_expression(e)(observability_fs_installed={"chart": chart})
            for e in parse["ansible.builtin.assert"]["that"]
        )
        assert not ok, chart


def test_the_check_only_runs_for_an_installed_release_and_changes_nothing() -> None:
    for task in _check_tasks():
        if module_of(task) == "ansible.builtin.assert":
            assert when_holds(task, observability_fs_installed={"chart": "loki-7.7.0"})
            assert not when_holds(task, observability_fs_installed={})
    commands = [t for t in _check_tasks() if module_of(t) == "ansible.builtin.command"]
    assert (
        not commands
    )  # check.yml itself runs no command; reading the release relies on installed.yml
    installed = " ".join(argv_text(t) for t in tasks_in(FS / "installed.yml"))
    assert " list " in f" {installed} "
    assert "upgrade" not in installed and "--install" not in installed


def test_every_release_is_checked_before_any_release_is_installed() -> None:
    main = tasks_in(FS / "main.yml")
    check = _named(main, "Check each release before installing any")
    install = _named(main, "Install each release")
    names = [t["name"] for t in main]
    assert names.index(check["name"]) < names.index(install["name"])
    assert check["loop"] == install["loop"] == "{{ lgtm_releases }}"
    assert "check.yml" in dump(check) and "release.yml" in dump(install)
    # The downgrade assert is not in release.yml (that would block only after the earlier releases
    # are already installed)
    assert not [t for t in tasks_in(FS / "release.yml") if module_of(t) == "ansible.builtin.assert"]


# ---------------------------------------------------------------------------
# Secret: the Grafana admin password
# ---------------------------------------------------------------------------


def _secret_tasks() -> tuple[dict[str, Any], dict[str, Any]]:
    tasks = tasks_in(FS / "grafana_secret.yml")
    return _named(tasks, "Look for the Grafana admin Secret"), _named(
        tasks, "Create the Grafana admin"
    )


def test_the_password_is_generated_once_and_kept_when_the_secret_exists() -> None:
    look, create = _secret_tasks()
    reachable = {"kube_cluster_reachable": True}
    assert when_holds(create, observability_fs_secret_lookup={"rc": 1}, **reachable)
    assert not when_holds(create, observability_fs_secret_lookup={"rc": 0}, **reachable)
    assert look["changed_when"] is False
    assert look["check_mode"] is False
    assert "NotFound" in look["failed_when"]
    # Losing the race (two people creating at the same time) does not count as a failure
    assert "AlreadyExists" in create["failed_when"]


def test_the_password_task_hides_its_output_and_keeps_the_password_out_of_argv() -> None:
    _, create = _secret_tasks()
    assert create["no_log"] is True
    argv = " ".join(create[module_of(create)]["argv"])
    assert argv.split() == ["k3s", "kubectl", "create", "--filename", "-"]
    for word in ("password", "literal", "admin-password", "--from"):
        assert word not in argv, word
    stdin = create[module_of(create)]["stdin"]
    assert "ansible.builtin.password" in stdin
    assert "/dev/null" in stdin  # nothing is written to a file on the host
    assert re.search(r"length\s*=\s*(3[2-9]|[4-9]\d)", stdin)
    assert kubectl_verb(argv) == "create"


def test_the_password_secret_is_what_grafana_values_point_at() -> None:
    name = group_vars("lgtm.yml")["lgtm_grafana_secret"]
    _, create = _secret_tasks()
    assert "lgtm_grafana_secret" in create[module_of(create)]["stdin"]
    assert name == "grafana-admin"
    values = render_string(
        (ROLES / "observability_fs" / "templates" / "grafana.yaml.j2").read_text(encoding="utf-8"),
        **_variables(),
    )
    assert f"existingSecret: {name}" in values


# ---------------------------------------------------------------------------
# Directory, namespace, order
# ---------------------------------------------------------------------------


def test_the_alloy_storage_directory_belongs_to_root_and_is_private() -> None:
    """Alloy runs as root (the image has no USER), and positions are readable and writable only by
    it."""
    directory = next(
        t
        for t in _all_fs_tasks()
        if module_of(t) == "ansible.builtin.file" and "lgtm_alloy_storage_dir" in dump(t)
    )
    args = directory["ansible.builtin.file"]
    assert args["path"] == "{{ lgtm_alloy_storage_dir }}"
    assert args["state"] == "directory"
    assert args["owner"] == "root"
    assert args["group"] == "root"
    assert args["mode"] == "0700"


def test_the_role_runs_in_the_order_the_releases_need() -> None:
    """The images are imported first by deploy_observability.yml, and this role starts from the
    namespace."""
    main = tasks_in(FS / "main.yml")
    names = [t["name"] for t in main]
    ordered = [
        "Check the free disk space",
        "Create the namespace",
        # The hostPath type is Directory: if the directory is missing, Alloy's Pod cannot start
        "Create the Alloy storage directory",
        "Settle the Grafana admin password",
        "Copy and verify each chart",
        "Check each release before installing any",
        # The chart's RoleBinding points to this Role (rbac.useExistingRole): create it first
        "Create the read-only Role of the Grafana sidecars",
        "Install each release",
        "Restrict who can reach",
    ]
    positions = [next(i for i, n in enumerate(names) if n.startswith(o)) for o in ordered]
    assert positions == sorted(positions)


def test_loki_is_installed_before_grafana_and_alloy_that_point_at_it() -> None:
    main = tasks_in(FS / "main.yml")
    install = next(t for t in main if t["name"].startswith("Install each release"))
    assert install["loop"] == "{{ lgtm_releases }}"
    assert group_vars("lgtm.yml")["lgtm_releases"] == ["loki", "grafana", "alloy"]


def test_manifests_are_applied_with_kube() -> None:
    main = tasks_in(FS / "main.yml")
    applied = [
        t
        for t in main
        if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "apply.yml"
    ]
    assert len(applied) == 3
    names = {t["vars"]["kube_manifest_name"] for t in applied}
    assert names == {
        "monitoring-namespace",
        "monitoring-grafana-sidecar-rbac",
        "monitoring-networkpolicy",
    }
    for task in applied:
        assert task["ansible.builtin.include_role"]["name"] == "kube"
        assert task["vars"]["kube_manifest"].startswith("{{ observability_fs_manifest_")


def test_the_role_no_longer_owns_or_prunes_any_dashboard_or_alert() -> None:
    """CI dashboards and alerts are put into ConfigMaps by github_runner. If this role also deleted
    labeled
    ConfigMaps, it would delete the runner's ConfigMaps as if they were extras."""
    text = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (ROLES / "observability_fs").rglob("*")
        if p.is_file() and p.suffix in {".yml", ".j2", ".json", ".yaml"}
    )
    for word in ("dashboards_prune", "observability_fs_dashboards", "observability_fs_alerting"):
        assert word not in text, word
    deletes = [
        t["name"]
        for t in _all_fs_tasks()
        if module_of(t) == "ansible.builtin.command" and kubectl_verb(argv_text(t)) == "delete"
    ]
    assert deletes == []


def test_the_sidecar_role_is_applied_before_the_releases_from_a_rendered_fact() -> None:
    main = tasks_in(FS / "main.yml")
    render = _named(main, "Render the manifests of the observability stack")
    assert "grafana-sidecar-rbac.yaml.j2" in str(render)
    apply = _named(main, "Create the read-only Role of the Grafana sidecars")
    assert apply["ansible.builtin.include_role"] == {"name": "kube", "tasks_from": "apply.yml"}
    names = [t["name"] for t in main]
    assert names.index(apply["name"]) < names.index("Install each release")


def test_the_role_does_not_import_images_itself() -> None:
    """The images are imported by deploy_observability.yml (lgtm_images), and the role does not
    include airgap_images."""
    for path in sorted(FS.glob("*.yml")):
        for task in tasks_in(path):
            assert (task.get("ansible.builtin.include_role") or {}).get("name") != "airgap_images"


# ---------------------------------------------------------------------------
# Copying and verifying the charts
# ---------------------------------------------------------------------------


def _chart_tasks() -> list[dict[str, Any]]:
    return tasks_in(FS / "chart.yml")


def test_each_chart_is_checked_against_the_pin_and_against_sha256sums_before_helm_runs() -> None:
    tasks = _chart_tasks()
    names = [t["name"] for t in tasks]
    assert names.index(_named(tasks, "Check the pin")["name"]) < names.index(
        _named(tasks, "Copy the chart")["name"]
    )
    verify = _named(tasks, "Verify the sha256 of the chart")
    chart = group_vars("versions.yml")["lgtm_charts"]["grafana"]
    stdin = render_string(
        verify[module_of(verify)]["stdin"],
        observability_fs_chart=chart,
        observability_fs_chart_file="grafana-14.7.1.tgz",
    )
    assert stdin.strip() == f"{chart['sha256']}  grafana-14.7.1.tgz"
    assert verify[module_of(verify)]["argv"][:3] == ["sha256sum", "--check", "-"]
    assert verify[module_of(verify)]["chdir"] == "{{ infra_deploy_dir }}/charts"


def test_the_pin_must_be_in_sha256sums_with_the_same_hash() -> None:
    check = _named(_chart_tasks(), "Check the pin")
    that = check["ansible.builtin.assert"]["that"]
    chart = group_vars("versions.yml")["lgtm_charts"]["loki"]
    sums = f"{chart['sha256']}  charts/loki-7.7.0.tgz\n{'0' * 64}  images/x.tar\n"
    variables = {
        "observability_fs_chart": chart,
        "observability_fs_chart_file": "loki-7.7.0.tgz",
        "airgap_images_sums": sums,
    }
    env = jinja_env()
    assert all(env.compile_expression(expr)(**variables) for expr in that)
    wrong = {**variables, "airgap_images_sums": sums.replace(chart["sha256"], "f" * 64)}
    assert not all(env.compile_expression(expr)(**wrong) for expr in that)
    missing = {**variables, "airgap_images_sums": f"{'0' * 64}  images/x.tar\n"}
    assert not all(env.compile_expression(expr)(**missing) for expr in that)


def test_chart_files_are_private_to_root_and_go_to_infra_deploy_dir_charts() -> None:
    tasks = _chart_tasks()
    # charts/ is created by deploy_k3s.yml (0700), and this role no longer creates the directory
    assert not [t for t in tasks if module_of(t) == "ansible.builtin.file"]
    copy = _named(tasks, "Copy the chart")
    assert copy["ansible.builtin.copy"]["mode"] == "0600"
    assert copy["ansible.builtin.copy"]["owner"] == "root"
    assert (
        copy["ansible.builtin.copy"]["dest"]
        == "{{ infra_deploy_dir }}/charts/{{ observability_fs_chart_file }}"
    )
    assert (
        copy["ansible.builtin.copy"]["src"]
        == "{{ bundle_dir }}/charts/{{ observability_fs_chart_file }}"
    )


def test_every_lgtm_image_is_a_tag_plus_digest_of_a_single_platform_manifest() -> None:
    images = group_vars("images.yml")["lgtm_images"]
    assert len(images) == 5
    assert len({i["ref"] for i in images}) == len(images)
    for image in images:
        name, _, tag = image["ref"].rpartition(":")
        assert "/" in name and "." in name.split("/")[0], image["ref"]
        assert tag and tag.lower() not in {"latest", "local"}, image["ref"]
        assert "@" not in image["ref"]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"]), image["ref"]


def test_chart_pins_are_exact_and_unique() -> None:
    charts = group_vars("versions.yml")["lgtm_charts"]
    assert list(charts) == ["loki", "grafana", "alloy"]
    assert {c["name"] for c in charts.values()} == {"loki", "grafana", "alloy"}
    for chart in charts.values():
        assert re.fullmatch(r"\d+\.\d+\.\d+", chart["version"])
        assert re.fullmatch(r"[0-9a-f]{64}", chart["sha256"])
        assert chart["repo"].startswith("https://")
    assert len({c["sha256"] for c in charts.values()}) == 3
    # The packed chart is the installed chart
    assert list(charts) == group_vars("lgtm.yml")["lgtm_releases"]


def test_chart_versions_are_the_pinned_ones() -> None:
    charts = group_vars("versions.yml")["lgtm_charts"]
    assert {k: v["version"] for k, v in charts.items()} == {
        "loki": "7.7.0",
        "grafana": "14.7.1",
        "alloy": "1.16.0",
    }
    assert "grafana-community" in charts["grafana"]["repo"]
    assert charts["loki"]["repo"] == charts["alloy"]["repo"]


# ---------------------------------------------------------------------------
# The vars of include_role must not directly lookup('template'): lazy evaluation would look for the
# template in a role other than kube
# ---------------------------------------------------------------------------


def test_no_include_role_passes_a_template_lookup_in_its_vars() -> None:
    offenders = []
    for path in FS.glob("*.yml"):
        for task in tasks_in(path):
            if "ansible.builtin.include_role" in task and "template" in dump(task.get("vars", {})):
                offenders.append(f"{path.name}: {task['name']}")
    assert offenders == []


def test_manifests_are_rendered_into_variables_in_the_own_role_first() -> None:
    main = tasks_in(FS / "main.yml")
    render = _named(main, "Render the manifests of the observability stack")
    facts = render["ansible.builtin.set_fact"]
    assert len(facts) == 3
    assert all("lookup('ansible.builtin.template'" in v for v in facts.values())
    applied = [
        t
        for t in main
        if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "apply.yml"
    ]
    for task in applied:
        assert task["vars"]["kube_manifest"] in {"{{ " + k + " }}" for k in facts}
    names = [t["name"] for t in main]
    assert names.index(render["name"]) < names.index(applied[0]["name"])


def test_our_template_names_never_collide_with_the_roles_we_include() -> None:
    ours = {p.name for p in (ROLES / "observability_fs" / "templates").iterdir()}
    for other in ROLES.iterdir():
        if other.name == "observability_fs" or not (other / "templates").is_dir():
            continue
        assert ours & {p.name for p in (other / "templates").iterdir()} == set(), other.name


# ---------------------------------------------------------------------------
# Disk: the read-only check before installing
# ---------------------------------------------------------------------------


def _disk() -> Any:
    path = ROLES / "observability_fs" / "files" / "disk_check.py"
    spec = importlib.util.spec_from_file_location("disk_check", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_enough_free_space_passes_and_exactly_the_minimum_passes() -> None:
    disk = _disk()
    assert disk.evaluate({"/a": 150.0, "/b": 100.0}, 100) == []


def test_each_filesystem_below_the_minimum_is_reported_with_its_numbers() -> None:
    disk = _disk()
    findings = disk.evaluate({"/var/lib/x": 99.9, "/var/lib/rancher/k3s/storage": 20.0}, 100)
    assert [f["path"] for f in findings] == ["/var/lib/x", "/var/lib/rancher/k3s/storage"]
    message = findings[1]["message"]
    for needle in ("/var/lib/rancher/k3s/storage", "20", "100", "lgtm_min_free_gb"):
        assert needle in message, needle
    assert "evict" in message and "image" in message


def test_a_missing_directory_is_measured_on_its_nearest_existing_parent(tmp_path: Path) -> None:
    disk = _disk()
    target = tmp_path / "not" / "there" / "yet"
    assert disk.nearest_existing(target) == tmp_path
    assert disk.nearest_existing(tmp_path) == tmp_path


def test_free_space_is_what_an_unprivileged_process_could_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = _disk()

    class Stat:
        f_frsize = 4096
        f_bavail = 2 * 1024**3 // 4096 * 3  # 6 GiB available
        f_bfree = 10 * 1024**3 // 4096  # 10 GiB including the reserved area, which must not count

    monkeypatch.setattr(disk.os, "statvfs", lambda _path: Stat())
    assert disk.free_gb(tmp_path) == pytest.approx(6.0)


def test_main_prints_findings_as_json_and_never_writes(tmp_path: Path, capsys: Any) -> None:
    disk = _disk()
    assert disk.main(["--min-free-gb", "0", str(tmp_path / "a" / "b")]) == 0
    assert json.loads(capsys.readouterr().out)["fail"] == []
    assert disk.main(["--min-free-gb", "100000000", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [f["path"] for f in out["fail"]] == [str(tmp_path)]
    assert not list(tmp_path.iterdir())  # nothing was created


def test_the_disk_check_task_is_read_only_first_and_stops_the_install() -> None:
    main = tasks_in(FS / "main.yml")
    assert main[0]["name"].startswith("Check the free disk space")
    check = tasks_in(FS / "disk.yml")
    run = next(t for t in check if module_of(t) == "ansible.builtin.script")
    assert run["changed_when"] is False
    assert run["check_mode"] is False
    cmd = run["ansible.builtin.script"]["cmd"]
    assert "--min-free-gb {{ lgtm_min_free_gb" in cmd
    assert "lgtm_local_path_dir" in cmd
    stop = next(t for t in check if module_of(t) == "ansible.builtin.fail")
    assert "fail | length > 0" in str(stop["when"])
    assert "lgtm_min_free_gb" in stop["ansible.builtin.fail"]["msg"]


def test_the_default_minimum_covers_the_pvc_total_with_room_for_images_and_eviction() -> None:
    lgtm = group_vars("lgtm.yml")
    pvc_gb = sum(int(v.removesuffix("Gi")) for v in lgtm["lgtm_disk"].values())
    assert pvc_gb == 12
    assert (
        lgtm["lgtm_min_free_gb"] >= pvc_gb * 1.75
    )  # leave room for containerd's images and the eviction threshold
    assert lgtm["lgtm_local_path_dir"] == "/var/lib/rancher/k3s/storage"


def test_the_inventory_examples_document_the_disk_minimum() -> None:
    examples = sorted((ROOT / "inventories").glob("*/host_vars/*.example.yml"))
    print(f"example host_vars: {len(examples)}")
    assert examples
    for path in examples:
        assert "lgtm_min_free_gb" in path.read_text(encoding="utf-8"), path.name


# ---------------------------------------------------------------------------
# Grafana password: not in argv, not in values
# ---------------------------------------------------------------------------


def test_grafana_password_never_in_argv_or_values() -> None:
    _, create = _secret_tasks()
    # The task that creates the Secret: output is masked, and the password goes only through stdin,
    # not argv
    assert create["no_log"] is True
    assert create[module_of(create)]["argv"] == ["k3s", "kubectl", "create", "--filename", "-"]
    assert "ansible.builtin.password" in create[module_of(create)]["stdin"]
    # grafana's values have no password field, only a pointer to the Secret
    values = yaml_load(render_template_text("grafana.yaml.j2"))
    assert "adminPassword" not in values
    assert values["admin"]["existingSecret"] == group_vars("lgtm.yml")["lgtm_grafana_secret"]
    # Every helm call: values go through stdin, there is no --set-style flag, and neither argv nor
    # stdin has the password
    checked = 0
    for task in _helm_tasks():
        argv = task[module_of(task)]["argv"]
        assert not {"--set", "--set-string", "--set-file", "--set-json"} & set(argv)
        assert "password" not in " ".join(argv).lower()
        assert "lookup" not in task[module_of(task)].get("stdin", "")
        checked += 1
    print(f"checked {checked} helm tasks")
    assert checked >= 3


def render_template_text(name: str) -> str:
    return render_string(
        (ROLES / "observability_fs" / "templates" / name).read_text(encoding="utf-8"),
        **_variables(),
    )


def yaml_load(text: str) -> dict[str, Any]:
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


# ---------------------------------------------------------------------------
# --check on a clean host: the cluster cannot be read, so the Grafana Secret and all three releases
# are treated as not there yet
# ---------------------------------------------------------------------------


def test_a_dry_run_without_a_cluster_skips_the_password_lookup_and_says_so() -> None:
    look, create = _secret_tasks()
    warn = _named(tasks_in(FS / "grafana_secret.yml"), "Warn that the Grafana admin password")
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False) is True
    assert when_holds(warn, kube_cluster_reachable=True) is False
    assert when_holds(look, kube_cluster_reachable=False) is False
    # When the query is skipped there is no rc: the condition must first look at
    # kube_cluster_reachable
    skipped = {"skipped": True}
    assert (
        when_holds(create, kube_cluster_reachable=False, observability_fs_secret_lookup=skipped)
        is False
    )


def test_a_dry_run_without_a_cluster_counts_every_release_as_not_installed() -> None:
    tasks = tasks_in(FS / "installed.yml")
    listing = _named(tasks, "List the installed release")
    remember = _named(tasks, "Remember what is installed")
    assert when_holds(listing, kube_cluster_reachable=False) is False
    assert when_holds(listing, kube_cluster_reachable=True) is True
    expression = remember["ansible.builtin.set_fact"]["observability_fs_installed"]
    assert render_string(expression, observability_fs_listed={"skipped": True}).strip() == "{}"
    listed = {"stdout": '[{"name": "loki", "chart": "loki-7.7.0", "status": "deployed"}]'}
    assert "loki-7.7.0" in render_string(expression, observability_fs_listed=listed)
    warn = _named(tasks_in(FS / "check.yml"), "Warn that this dry-run cannot read the release")
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False) is True
    assert when_holds(warn, kube_cluster_reachable=True) is False
