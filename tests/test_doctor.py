"""scripts/doctor.sh 印出的安裝提示：`Install:` 後面整段要能直接貼進 shell 執行，說明另起一行。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from helpers import ROOT as REPO_ROOT

DOCTOR = REPO_ROOT / "scripts" / "doctor.sh"
# doctor.sh 自己會用到的外部指令；其餘工具都不放進 PATH，讓每一項都走「缺少」的分支
UTILITIES = ("head", "sed")
INSTALL_LINE = re.compile(r"^\s+Install: (.*)$", re.MULTILINE)
# 安裝指令只會是這幾種開頭；說明文字（含括號、See、macOS only）不准出現在 Install: 後面
COMMAND = re.compile(r"^(brew|sudo apt|curl) [^()#;]*?( \| sh)?$")


def _fake_bin(tmp_path: Path, os_name: str, with_docker: bool) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in UTILITIES:
        found = shutil.which(name)
        assert found, f"測試環境沒有 {name}"
        (bin_dir / name).symlink_to(found)
    (bin_dir / "uname").write_text(f"#!/bin/sh\necho {os_name}\n", encoding="utf-8")
    (bin_dir / "uname").chmod(0o755)
    if with_docker:
        # 只有 docker --version 成功；buildx 與 daemon 都不在，讓 buildx 的提示也印出來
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
    assert not bad, f"{len(bad)}/{len(commands)} 條 Install: 不是可以直接執行的指令：{bad}"
