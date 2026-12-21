"""The label gh-self-runner/managed-by: objects installed by this repo always use infra_managed_by,
never a hardcoded string.

This holds for the observability components (the monitoring namespace, NetworkPolicy, the sidecar
Role, Grafana's admin Secret)
and for the shared pool (the ci-runners namespace, quota, ServiceAccount, NetworkPolicy,
PriorityClass, admission
policy, the listener and probe objects, the Secrets of the two PATs) alike.
The label prefix is always gh-self-runner/, matching what ci-scheduler/internal/kube/pod.go gives
the runner Pod.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from helpers import ROLES, ROOT, group_vars, pool_vars, render_docs, render_string, tasks_in

LABEL = "gh-self-runner/managed-by"
PREFIX = "gh-self-runner/"
# The label value is a hardcoded string: YAML `key: value` (where the value is not {{ a variable
# }}), or a Jinja dict's `'key': 'value'`
LITERAL_VALUE = re.compile(
    r"^\s*gh-self-runner/managed-by:\s*(?!\{\{)\S|['\"]gh-self-runner/managed-by['\"]\s*:\s*['\"]"
)
SENTINEL = "sentinel-owner"
POD_GO = ROOT / "ci-scheduler" / "internal" / "kube" / "pod.go"


def _role_files() -> list[Path]:
    return [
        p
        for p in sorted(ROLES.rglob("*"))
        if p.is_file() and p.suffix in {".yml", ".j2"} and "__pycache__" not in p.parts
    ]


def _variables(**overrides: Any) -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
        **pool_vars(),
        "playbook_dir": "/repo",
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_tools_image": "gh-self-runner-tools:0123456789ab",
        "github_runner_node_ip": "192.0.2.10",
        "github_runner_listener_pat_sha256": "0" * 64,
        "github_runner_alert_uids": ["ci-runner-job-stuck"],
        "role_path": str(ROLES / "github_runner"),
    }
    variables.update(overrides)
    return variables


def test_the_owner_name_is_defined_once() -> None:
    assert group_vars("main.yml")["infra_managed_by"] == "gh-self-runner"


def test_the_managed_by_value_matches_the_one_the_listener_gives_runner_pods() -> None:
    (value,) = re.findall(r'managedByValue\s*=\s*"([^"]+)"', POD_GO.read_text(encoding="utf-8"))
    assert value == group_vars("main.yml")["infra_managed_by"]
    (label,) = re.findall(r'labelManagedBy\s*=\s*"([^"]+)"', POD_GO.read_text(encoding="utf-8"))
    assert label == LABEL


def test_labels_use_variables_not_literals() -> None:
    files = _role_files()
    sites = 0
    literals = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if LABEL not in line or line.lstrip().startswith("#"):
                continue
            sites += 1
            if LITERAL_VALUE.search(line):
                literals.append(f"{path.relative_to(ROLES)}:{number}: {line.strip()}")
    print(f"scanned {len(files)} files, {sites} label sites, {len(literals)} hardcoded")
    assert len(files) >= 20
    assert sites >= 20, (
        "every object of the observability components and the shared pool must have one"
    )
    assert literals == []


def test_the_literal_pattern_catches_both_spellings() -> None:
    assert LITERAL_VALUE.search("    gh-self-runner/managed-by: someone")
    assert LITERAL_VALUE.search("'labels': {'gh-self-runner/managed-by': 'someone'},")
    assert not LITERAL_VALUE.search("    gh-self-runner/managed-by: {{ infra_managed_by }}")
    assert not LITERAL_VALUE.search("{'gh-self-runner/managed-by': infra_managed_by}")


def test_every_custom_label_or_annotation_uses_the_repo_prefix() -> None:
    """Keys like app.kubernetes.io/ belong to Kubernetes; all others are always gh-self-runner/.

    nvidia.com/gpu is a resource name, not a label: admission uses it to block the listener from
    creating a Pod that needs a GPU.
    """
    key = re.compile(r"(?<![\w.-])([a-z0-9.-]+\.[a-z]{2,}/[A-Za-z0-9._-]+)\s*[:'\"]")
    allowed_domains = ("kubernetes.io/", "k8s.io/", "nvidia.com/")
    found = []
    for path in _role_files():
        for match in key.finditer(path.read_text(encoding="utf-8")):
            name = match.group(1)
            if not any(name.split("/")[0].endswith(d.rstrip("/")) for d in allowed_domains):
                found.append(f"{path.relative_to(ROLES)}: {name}")
    print(f"labels or annotations of other domains: {found}")
    assert found == []
    prefixed = sum(t.count(PREFIX) for t in (p.read_text(encoding="utf-8") for p in _role_files()))
    assert prefixed >= 20


def test_the_prefix_scan_catches_a_foreign_prefix() -> None:
    """Negative control: the scan above catches a label of another domain."""
    key = re.compile(r"(?<![\w.-])([a-z0-9.-]+\.[a-z]{2,}/[A-Za-z0-9._-]+)\s*[:'\"]")
    assert key.findall("    example.gc/managed-by: x") == ["example.gc/managed-by"]
    assert key.findall("    gh-self-runner/managed-by: x") == []


# ---------------------------------------------------------------------------
# Observability components
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "count"),
    [
        ("monitoring-namespace.yaml.j2", 1),
        ("monitoring-networkpolicy.yaml.j2", 1),
        ("grafana-sidecar-rbac.yaml.j2", 1),
    ],
)
def test_monitoring_objects_follow_infra_managed_by(template: str, count: int) -> None:
    for owner in ("gh-self-runner", SENTINEL):
        docs = render_docs(
            "observability_fs",
            template,
            **_variables(infra_managed_by=owner),
            lookup=lambda *_args, **_kwargs: "{}",
        )
        assert len(docs) == count, template
        for doc in docs:
            assert doc["metadata"]["labels"][LABEL] == owner, (template, doc["kind"])


def test_the_grafana_admin_secret_follows_infra_managed_by() -> None:
    create = next(
        t
        for t in tasks_in(ROLES / "observability_fs" / "tasks" / "grafana_secret.yml")
        if t["name"].startswith("Create the Grafana admin Secret")
    )
    for owner in ("gh-self-runner", SENTINEL):
        stdin = render_string(
            create["ansible.builtin.command"]["stdin"],
            **_variables(infra_managed_by=owner),
            lookup=lambda *_args, **_kwargs: "placeholder-not-a-real-password",
        )
        assert json.loads(stdin)["metadata"]["labels"] == {LABEL: owner}


# ---------------------------------------------------------------------------
# Shared pool
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "count"),
    [
        ("ci-runner-namespace.yaml.j2", 5),
        ("ci-runner-netpol.yaml.j2", 2),
        ("ci-runner-admission.yaml.j2", 4),
        ("ci-listener.yaml.j2", 7),
        ("ci-reconcile.yaml.j2", 2),
    ],
)
def test_runner_pool_objects_follow_infra_managed_by(template: str, count: int) -> None:
    for owner in ("gh-self-runner", SENTINEL):
        docs = render_docs("github_runner", template, **_variables(infra_managed_by=owner))
        assert len(docs) == count, template
        for doc in docs:
            assert doc["metadata"]["labels"][LABEL] == owner, (template, doc["kind"])


@pytest.mark.parametrize(
    ("template", "count"),
    [("ci-grafana.yaml.j2", 2), ("ci-grafana-alert-delete.yaml.j2", 1)],
)
def test_the_grafana_configmaps_of_the_pool_follow_infra_managed_by(
    template: str, count: int
) -> None:
    for owner in ("gh-self-runner", SENTINEL):
        docs = render_docs(
            "github_runner",
            template,
            **_variables(infra_managed_by=owner),
            lookup=lambda *_args, **_kwargs: "{}",
        )
        assert len(docs) == count, template
        for doc in docs:
            assert doc["metadata"]["labels"][LABEL] == owner, (template, doc["kind"])


@pytest.mark.parametrize(
    ("tasks", "name", "variable"),
    [
        ("present.yml", "Apply the listener PAT Secret", "github_runner_listener_pat"),
        ("reconcile.yml", "Apply the reconcile PAT Secret", "github_runner_probe_pat"),
    ],
)
def test_the_pat_secrets_follow_infra_managed_by(tasks: str, name: str, variable: str) -> None:
    (task,) = [t for t in tasks_in(ROLES / "github_runner" / "tasks" / tasks) if t["name"] == name]
    stdin = render_string(
        task["ansible.builtin.command"]["stdin"],
        **_variables(infra_managed_by=SENTINEL, **{variable: "placeholder"}),
    )
    assert json.loads(stdin)["metadata"]["labels"] == {LABEL: SENTINEL}
