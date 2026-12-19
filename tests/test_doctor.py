"""The install hints printed by scripts/doctor.sh: everything after `Install:` must be pasteable
into a shell and run, with explanations on a separate line."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from helpers import ROOT as REPO_ROOT

DOCTOR = REPO_ROOT / "scripts" / "doctor.sh"
# External commands doctor.sh itself uses; no other tool is put on PATH, so every item takes the
# "missing" branch
UTILITIES = ("head", "sed")
INSTALL_LINE = re.compile(r"^\s+Install: (.*)$", re.MULTILINE)
# An install command only starts with one of these; explanatory text (parentheses, See, macOS only)
# must not appear after Install:
COMMAND = re.compile(r"^(brew|sudo apt|curl) [^()#;]*?( \| sh)?$")


def _fake_bin(tmp_path: Path, os_name: str, with_docker: bool) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in UTILITIES:
        found = shutil.which(name)
        assert found, f"the test environment has no {name}"
        (bin_dir / name).symlink_to(found)
    (bin_dir / "uname").write_text(f"#!/bin/sh\necho {os_name}\n", encoding="utf-8")
    (bin_dir / "uname").chmod(0o755)
    if with_docker:
        # Only docker --version succeeds; neither buildx nor the daemon is present, so the buildx
        # hint is printed too
        script = '#!/bin/sh\n[ "$1" = "--version" ] && echo "Docker version 0" && exit 0\nexit 1\n'
        (bin_dir / "docker").write_text(script, encoding="utf-8")
        (bin_dir / "docker").chmod(0o755)
    return bin_dir


@pytest.mark.parametrize("os_name", ["Darwin", "Linux"])
@pytest.mark.parametrize("with_docker", [False, True])
def test_install_hints_are_copy_pasteable_commands(
    tmp_path: Path, os_name: str, with_docker: bool
) -> None:
    bin_dir = _fake_bin(tmp_path, os_name, with_docker)
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(DOCTOR)],
        env={**os.environ, "PATH": str(bin_dir)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    commands = INSTALL_LINE.findall(result.stdout)
    assert commands, result.stdout
    bad = [c for c in commands if not COMMAND.match(c)]
    assert not bad, (
        f"{len(bad)}/{len(commands)} Install: lines are not directly runnable commands: {bad}"
    )
