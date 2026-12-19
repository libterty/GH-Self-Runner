"""CODEOWNERS and dependabot: who reviews every change, and which dependencies get update PRs.

Dependabot covers exactly three ecosystems: Go modules of ci-scheduler, the uv lock of this repo,
and the GitHub Actions of the workflows. Docker is left out on purpose: the images/ci-runner
versions are tied to group_vars/all/versions.yml, and dependabot would only bump one side.
"""

from __future__ import annotations

import yaml
from helpers import ROOT

GITHUB = ROOT / ".github"
EXPECTED_ECOSYSTEMS = {
    ("gomod", "/ci-scheduler"),
    ("uv", "/"),
    ("github-actions", "/"),
}


def _updates() -> list[dict]:
    config = yaml.safe_load((GITHUB / "dependabot.yml").read_text(encoding="utf-8"))
    assert config["version"] == 2
    return config["updates"]


def test_codeowners_assigns_every_path_to_the_maintainer() -> None:
    lines = (GITHUB / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
    rules = [line.split() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    assert rules == [["*", "@libterty"]]


def test_dependabot_covers_exactly_the_three_ecosystems() -> None:
    found = [(u["package-ecosystem"], u["directory"]) for u in _updates()]
    assert sorted(found) == sorted(EXPECTED_ECOSYSTEMS)


def test_dependabot_leaves_docker_out() -> None:
    assert all(u["package-ecosystem"] != "docker" for u in _updates())


def test_dependabot_runs_monthly_with_a_cooldown_and_grouped_minor_and_patch() -> None:
    for update in _updates():
        assert update["schedule"]["interval"] == "monthly", update["package-ecosystem"]
        assert update["cooldown"]["default-days"] == 7, update["package-ecosystem"]
        groups = list(update["groups"].values())
        assert len(groups) == 1, update["package-ecosystem"]
        assert groups[0]["patterns"] == ["*"], update["package-ecosystem"]
        assert "exclude-patterns" not in groups[0], update["package-ecosystem"]
        assert sorted(groups[0]["update-types"]) == ["minor", "patch"]


def test_dependabot_labels_each_pr_with_dependencies_and_its_ecosystem() -> None:
    ecosystem_label = {"gomod": "go", "uv": "python", "github-actions": "github-actions"}
    for update in _updates():
        assert update["labels"] == ["dependencies", ecosystem_label[update["package-ecosystem"]]]
