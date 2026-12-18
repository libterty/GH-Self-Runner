"""label gh-self-runner/managed-by：這個 repo 安裝的物件一律用 infra_managed_by，不寫死字串。

觀測元件（monitoring 的 namespace、NetworkPolicy、sidecar 的 Role、Grafana 的 admin Secret）
與共用池（ci-runners 的 namespace、quota、ServiceAccount、NetworkPolicy、PriorityClass、admission
policy、listener 與探測的物件、兩把 PAT 的 Secret）都一樣。
label 的前綴一律是 gh-self-runner/，跟 ci-scheduler/internal/kube/pod.go 給 runner Pod 的一致。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from helpers import ROLES, ROOT, group_vars, render_docs, render_string, tasks_in

LABEL = "gh-self-runner/managed-by"
PREFIX = "gh-self-runner/"
# label 的值是寫死的字串：YAML 的 `key: 值`（值不是 {{ 變數 }}），或 Jinja dict 的 `'key': '值'`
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
        **group_vars("github_runner.yml"),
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
    print(f"掃了 {len(files)} 個檔案，{sites} 處 label，寫死的 {len(literals)} 處")
    assert len(files) >= 20
    assert sites >= 20, "觀測元件與共用池的每個物件都要有"
    assert literals == []


def test_the_literal_pattern_catches_both_spellings() -> None:
    assert LITERAL_VALUE.search("    gh-self-runner/managed-by: someone")
    assert LITERAL_VALUE.search("'labels': {'gh-self-runner/managed-by': 'someone'},")
    assert not LITERAL_VALUE.search("    gh-self-runner/managed-by: {{ infra_managed_by }}")
    assert not LITERAL_VALUE.search("{'gh-self-runner/managed-by': infra_managed_by}")


def test_every_custom_label_or_annotation_uses_the_repo_prefix() -> None:
    """app.kubernetes.io/ 這類是 Kubernetes 的鍵；其他的一律 gh-self-runner/。

    nvidia.com/gpu 是資源名稱，不是 label：admission 用它擋 listener 建要 GPU 的 Pod。
    """
    key = re.compile(r"(?<![\w.-])([a-z0-9.-]+\.[a-z]{2,}/[A-Za-z0-9._-]+)\s*[:'\"]")
    allowed_domains = ("kubernetes.io/", "k8s.io/", "nvidia.com/")
    found = []
    for path in _role_files():
        for match in key.finditer(path.read_text(encoding="utf-8")):
            name = match.group(1)
            if not any(name.split("/")[0].endswith(d.rstrip("/")) for d in allowed_domains):
                found.append(f"{path.relative_to(ROLES)}: {name}")
    print(f"其他網域的 label 或 annotation：{found}")
    assert found == []
    prefixed = sum(t.count(PREFIX) for t in (p.read_text(encoding="utf-8") for p in _role_files()))
    assert prefixed >= 20


def test_the_prefix_scan_catches_a_foreign_prefix() -> None:
    """負面對照：上面的掃描抓得到別的網域的 label。"""
    key = re.compile(r"(?<![\w.-])([a-z0-9.-]+\.[a-z]{2,}/[A-Za-z0-9._-]+)\s*[:'\"]")
    assert key.findall("    example.gc/managed-by: x") == ["example.gc/managed-by"]
    assert key.findall("    gh-self-runner/managed-by: x") == []


# ---------------------------------------------------------------------------
# 觀測元件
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
# 共用池
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "count"),
    [
        ("ci-runner-namespace.yaml.j2", 5),
        ("ci-runner-netpol.yaml.j2", 2),
        ("ci-runner-admission.yaml.j2", 4),
        ("ci-listener.yaml.j2", 7),
        ("ci-probe.yaml.j2", 2),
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
        ("probe.yml", "Apply the probe PAT Secret", "github_runner_probe_pat"),
    ],
)
def test_the_pat_secrets_follow_infra_managed_by(tasks: str, name: str, variable: str) -> None:
    (task,) = [t for t in tasks_in(ROLES / "github_runner" / "tasks" / tasks) if t["name"] == name]
    stdin = render_string(
        task["ansible.builtin.command"]["stdin"],
        **_variables(infra_managed_by=SENTINEL, **{variable: "placeholder"}),
    )
    assert json.loads(stdin)["metadata"]["labels"] == {LABEL: SENTINEL}
