"""deploy-* targets always need ENV; when the environment or inventory is not found they stop at
deploy-inventory without calling ansible."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from helpers import INVENTORIES, ROOT

DEPLOY_TARGETS = [
    "deploy-k3s-check",
    "deploy-observability-check",
    "deploy-runner-check",
    "deploy-site-check",
    "deploy-k3s",
    "deploy-observability",
    "deploy-runner",
    "deploy-site",
]
# The matching playbook: without -check it is the real deploy, with -check it is --check --diff
PLAYBOOK_OF = {
    "k3s": "deploy_k3s.yml",
    "observability": "deploy_observability.yml",
    "runner": "deploy_runner.yml",
    "site": "site.yml",
}
ENV_NAME = "local"
HOST = "gh-self-runner-local"
PAT_VARIABLES = {"CI_LISTENER_PAT", "CI_PROBE_PAT"}
SENTINEL = "ANSIBLE_WAS_CALLED"


def run_make(
    target: str, inventories: Path, *args: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in {"ENV", *PAT_VARIABLES}}
    env.update(extra_env or {})
    return subprocess.run(
        [
            "make",
            target,
            f"INVENTORIES_DIR={inventories}",
            f"ANSIBLE_PLAYBOOK=echo {SENTINEL}",
            *args,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def examples_only(tmp_path: Path) -> Path:
    """A copy of inventories with only the example files: unaffected by a real hosts.yml on the dev
    machine."""
    target = tmp_path / "inventories"
    for example in INVENTORIES.rglob("*.example.yml"):
        destination = target / example.relative_to(INVENTORIES)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(example, destination)
    return target


def _complete(examples_only: Path) -> Path:
    """Complete the example into a full inventory: hosts.yml and a filled-in host_vars."""
    env_dir = examples_only / ENV_NAME
    (env_dir / "hosts.yml").write_text("all: {}\n", encoding="utf-8")
    (env_dir / "host_vars" / f"{HOST}.yml").write_text("{}\n", encoding="utf-8")
    return env_dir


@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_deploy_targets_require_env(target, examples_only):
    result = run_make(target, examples_only)
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert ENV_NAME in output
    assert SENTINEL not in output


@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_deploy_targets_reject_unknown_env(target, examples_only):
    result = run_make(target, examples_only, "ENV=nope")
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "nope" in output
    assert ENV_NAME in output
    assert SENTINEL not in output


@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_deploy_targets_point_at_the_example_when_hosts_yml_is_missing(target, examples_only):
    result = run_make(target, examples_only, f"ENV={ENV_NAME}")
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "hosts.example.yml" in output
    assert "host_vars" in output
    assert SENTINEL not in output


@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_deploy_targets_ask_for_host_vars_when_only_hosts_yml_exists(target, examples_only):
    (examples_only / ENV_NAME / "hosts.yml").write_text("all: {}\n", encoding="utf-8")
    result = run_make(target, examples_only, f"ENV={ENV_NAME}")
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "host_vars" in output
    assert SENTINEL not in output


@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_deploy_targets_reach_ansible_with_a_complete_inventory(target, examples_only):
    env_dir = _complete(examples_only)
    result = run_make(target, examples_only, f"ENV={ENV_NAME}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert SENTINEL in result.stdout
    assert str(env_dir / "hosts.yml") in result.stdout


def test_ansible_check_covers_every_playbook_that_exists():
    """PLAYBOOKS is a wildcard: a new deploy_*.yml needs no Makefile change, but it must be
    confirmed to be covered."""
    result = subprocess.run(
        ["make", "-pn", "ansible-check"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    (line,) = [x for x in result.stdout.splitlines() if x.startswith("PLAYBOOKS :=")]
    covered = line.removeprefix("PLAYBOOKS :=").split()
    existing = sorted(
        p.name for p in ROOT.glob("*.yml") if p.name.startswith(("site", "deploy_", "bundle"))
    )
    assert {
        "site.yml",
        "deploy_k3s.yml",
        "deploy_observability.yml",
        "deploy_runner.yml",
        "bundle.yml",
    } <= set(covered)
    assert sorted(covered) == existing
    # Every environment's example inventory must run once (the loop is in the recipe, and
    # test_ansible_config.py confirms it exists)
    assert len(list(INVENTORIES.glob("*/hosts.example.yml"))) >= 1


@pytest.mark.parametrize("target", [t for t in DEPLOY_TARGETS if not t.endswith("-check")])
def test_real_deploy_targets_run_their_playbook_without_check(target, examples_only):
    _complete(examples_only)
    result = run_make(target, examples_only, f"ENV={ENV_NAME}", "ANSIBLE_ARGS=-K")
    assert result.returncode == 0, result.stdout + result.stderr
    command = next(x for x in result.stdout.splitlines() if x.startswith(SENTINEL))
    playbook = PLAYBOOK_OF[target.removeprefix("deploy-")]
    assert playbook in command.split()
    assert "-K" in command.split()
    assert "--check" not in command
    assert "--diff" not in command


@pytest.mark.parametrize("target", [t for t in DEPLOY_TARGETS if t.endswith("-check")])
def test_check_targets_dry_run_their_playbook(target, examples_only):
    _complete(examples_only)
    result = run_make(target, examples_only, f"ENV={ENV_NAME}")
    command = next(x for x in result.stdout.splitlines() if x.startswith(SENTINEL))
    playbook = PLAYBOOK_OF[target.removeprefix("deploy-").removesuffix("-check")]
    assert playbook in command.split()
    assert "--check" in command and "--diff" in command


def test_deploy_bundle_needs_no_inventory_and_runs_bundle_yml_on_localhost():
    """Packaging runs locally, independent of ENV and the inventory, and it must not be --check
    (which would skip every command)."""
    env = {k: v for k, v in os.environ.items() if k != "ENV"}
    result = subprocess.run(
        ["make", "deploy-bundle", f"ANSIBLE_PLAYBOOK=echo {SENTINEL}"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    command = next(x for x in result.stdout.splitlines() if x.startswith(SENTINEL))
    assert "bundle.yml" in command.split()
    assert "localhost," in command
    assert "--check" not in command


# ---------------------------------------------------------------------------
# deploy-runner and deploy-site: the PAT is read by the playbook itself (encrypted file, environment
# variable or a prompt); make does not touch the PAT
# ---------------------------------------------------------------------------


def _ansible_line(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return next(x for x in result.stdout.splitlines() if x.startswith(SENTINEL))


@pytest.mark.parametrize("target", ["deploy-runner", "deploy-site"])
def test_deploy_passes_no_pat_on_the_command_line(target, examples_only):
    _complete(examples_only)
    command = _ansible_line(run_make(target, examples_only, f"ENV={ENV_NAME}"))
    assert "--check" not in command.split()
    # Look only at the arguments, not the paths (pytest's temp directory name itself contains pat)
    flags = [x for x in command.split()[1:] if x.startswith("-")]
    assert not [x for x in flags if "pat" in x.lower() or x == "-e"], flags


@pytest.mark.parametrize("target", ["deploy-runner", "deploy-site"])
def test_deploy_never_echoes_the_pat_from_the_environment(target, examples_only):
    _complete(examples_only)
    pat = "AAAAEXAMPLEPATVALUE"
    result = run_make(
        target,
        examples_only,
        f"ENV={ENV_NAME}",
        extra_env=dict.fromkeys(PAT_VARIABLES, pat),
    )
    _ansible_line(result)
    assert pat not in result.stdout + result.stderr


def test_make_help_lists_the_deploy_targets():
    result = subprocess.run(["make", "help"], cwd=ROOT, capture_output=True, text=True, check=True)
    for target in ("deploy-site", "deploy-site-check", "deploy-runner", "deploy-runner-check"):
        assert f"make {target} ENV={ENV_NAME}" in result.stdout, target
