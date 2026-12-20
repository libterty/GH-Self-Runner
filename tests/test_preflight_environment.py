"""Which inventories are valid environments: roles/preflight/tasks/environment.yml run by a real
ansible-core.

The spec is docs/spec/k3s-host.md, "What makes an environment valid". Each case builds a tree shaped
like this repository in a temp directory (a playbook at its root, roles/preflight linked to the
real role, inventories/<env>/ copied from the tracked examples) and runs only the environment
checks. No host is contacted: the play does not gather facts and asserts run on the control node.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from helpers import INVENTORIES, ROOT

CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "roles").mkdir(parents=True)
    (repo / "roles" / "preflight").symlink_to(ROOT / "roles" / "preflight")
    play = [
        {
            "hosts": "all",
            "gather_facts": False,
            "tasks": [
                {
                    "ansible.builtin.include_role": {
                        "name": "preflight",
                        "tasks_from": "environment.yml",
                    }
                }
            ],
        }
    ]
    (repo / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    return repo


def _environment(root: Path, name: str, group: str | None = None, group_vars: bool = True) -> Path:
    """inventories/<name>/ copied from the tracked server example, renamed to name."""
    group = group or name
    dest = root / name
    (dest / "group_vars").mkdir(parents=True)
    if group_vars:
        shutil.copy2(
            INVENTORIES / "server" / "group_vars" / "server.yml",
            dest / "group_vars" / f"{name}.yml",
        )
    hosts = {"all": {"children": {group: {"hosts": {"gh-self-runner-test": {}}}}}}
    inventory = dest / "hosts.yml"
    inventory.write_text(yaml.safe_dump(hosts), encoding="utf-8")
    return inventory


def _run(repo: Path, inventory: Path) -> subprocess.CompletedProcess[str]:
    uvx = shutil.which("uvx")
    if uvx is None:
        if os.environ.get("CI"):
            pytest.fail("uvx is not available on CI", pytrace=False)
        pytest.skip("uvx is not available, skipping the test that really runs ansible.")
    assert CORE_VERSION, "ANSIBLE_CORE_VERSION not found in the Makefile"
    return subprocess.run(
        [
            uvx,
            "--from",
            f"ansible-core=={CORE_VERSION.group(1)}",
            "ansible-playbook",
            "--inventory",
            str(inventory),
            "-e",
            "ansible_connection=local",
            str(repo / "play.yml"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
        env={
            **os.environ,
            "ANSIBLE_CONFIG": str(repo / "none.cfg"),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_STDOUT_CALLBACK": "default",
        },
        cwd=repo,
    )


def test_the_tracked_server_example_is_a_valid_environment(tmp_path: Path):
    repo = _repo(tmp_path)
    dest = repo / "inventories" / "server"
    shutil.copytree(INVENTORIES / "server", dest)
    result = _run(repo, dest / "hosts.example.yml")
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]


@pytest.mark.parametrize(
    ("layout", "message"),
    [
        ("renamed", None),
        ("missing_group_vars", "group_vars/prod.yml is missing"),
        ("outside", "is not in this repository"),
        ("bad_name", "must match ^[a-z][a-z0-9_]*$"),
        ("wrong_group", "Put the host under all.children.prod.hosts"),
    ],
)
def test_the_environment_rules(tmp_path: Path, layout: str, message: str | None):
    repo = _repo(tmp_path)
    inventories = repo / "inventories"
    _environment(inventories, "server")  # a valid neighbour, listed in every failure message
    if layout == "renamed":
        # The steps of docs/operations/deploy.md, "Add an environment": copy server, rename the
        # group_vars file and the group, run the example inventory
        dest = inventories / "prod"
        shutil.copytree(INVENTORIES / "server", dest)
        (dest / "group_vars" / "server.yml").rename(dest / "group_vars" / "prod.yml")
        hosts = dest / "hosts.example.yml"
        hosts.write_text(
            hosts.read_text(encoding="utf-8").replace("\n    server:\n", "\n    prod:\n"),
            encoding="utf-8",
        )
        assert "    prod:\n" in hosts.read_text(encoding="utf-8")
        inventory = hosts
    elif layout == "missing_group_vars":
        inventory = _environment(inventories, "prod", group_vars=False)
    elif layout == "outside":
        inventory = _environment(tmp_path / "elsewhere", "prod")
    elif layout == "bad_name":
        inventory = _environment(inventories, "Prod-1", group="prod_1")
    else:
        inventory = _environment(inventories, "prod", group="other")
    result = _run(repo, inventory)
    output = result.stdout + result.stderr
    if message is None:
        assert result.returncode == 0, output[-3000:]
        return
    print(f"{layout}: rc={result.returncode}")
    assert result.returncode != 0, output[-3000:]
    assert message in output, output[-3000:]
    if layout != "wrong_group":
        assert "Valid environments here: server." in " ".join(output.split()), output[-3000:]
