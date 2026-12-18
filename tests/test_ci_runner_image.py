"""images/ci-runner/：CI runner 的映像（Dockerfile 與進入點腳本）。

規格見 docs/spec/ci-runner.md〈共用一池與 listener〉〈runner Pod 的隔離〉。
進入點腳本在 tmp_path 裡用假的 env.sh、run.sh 實際跑：
JIT 設定只經由環境變數交給 run.sh（不放進 argv）、不印出來，沒有 JIT 設定就失敗。
刻意不測、只能在主機上驗的：docker build 真的建得起來、
官方映像的 run.sh 不帶參數時會不會從環境變數讀到這份 JIT 設定。

還沒有的斷言，等對應的檔案搬進來時補回：
USER 的 uid 跟 group_vars/all/github_runner.yml 一致、bundle role 怎麼建映像與寫紀錄檔。
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from helpers import ROOT, group_vars

IMAGE_DIR = ROOT / "images" / "ci-runner"
DOCKERFILE = IMAGE_DIR / "Dockerfile"
ENTRYPOINT = IMAGE_DIR / "entrypoint.sh"


def _instructions() -> list[str]:
    """Dockerfile 的指令（接起續行、去掉註解）。"""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


# ---------------------------------------------------------------------------
# Dockerfile
# ---------------------------------------------------------------------------


def test_the_base_is_the_official_runner_pinned_by_the_amd64_digest() -> None:
    (base,) = [i for i in _instructions() if i.startswith("FROM ")]
    match = re.fullmatch(r"FROM ghcr\.io/actions/actions-runner:(\S+)@(sha256:[0-9a-f]{64})", base)
    assert match, base
    # 版本跟 versions.yml 一致：升版要兩邊一起改
    assert match.group(1) == group_vars("versions.yml")["github_runner_version"]
    # linux/amd64 的 manifest，不是多平台 index
    assert match.group(2) != (
        "sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300"
    )


def test_the_image_adds_the_ci_tools_and_takes_sudo_away() -> None:
    run = next(i for i in _instructions() if i.startswith("RUN ") and "apt-get" in i)
    assert "--no-install-recommends" in run
    for tool in ("git", "make", "python3", "perl", "libxml2-utils", "jq"):
        assert re.search(rf"\binstall\b.*\b{tool}\b", run), tool
    assert "apt-get purge -y sudo" in run
    assert "gpasswd -d runner sudo" in run
    assert "gpasswd -d runner docker" in run
    assert "rm -rf /var/lib/apt/lists/*" in run


def test_the_image_runs_as_the_numeric_runner_user_with_the_entrypoint() -> None:
    instructions = _instructions()
    users = [i for i in instructions if i.startswith("USER ")]
    # 最後一個 USER 決定執行身分：數字的 1001，跟 Pod 的 runAsUser 一致
    assert users[-1] == "USER 1001:1001"
    assert 'ENTRYPOINT ["/usr/local/bin/ci-runner-entrypoint.sh"]' in instructions
    copies = [i for i in instructions if i.startswith("COPY ")]
    assert copies == [
        "COPY --chown=root:root --chmod=0755 entrypoint.sh /usr/local/bin/ci-runner-entrypoint.sh"
    ]
    assert os.access(ENTRYPOINT, os.X_OK)


# ---------------------------------------------------------------------------
# 進入點：jit（listener 建的 runner Pod）
# ---------------------------------------------------------------------------

FAKE_ENV = "#!/usr/bin/env bash\necho env > .env\n"
FAKE_RUN = (
    '#!/usr/bin/env bash\nls -A > "$LOG_DIR/run-saw"\nprintf "%s\\n" "$@" > "$LOG_DIR/run-args"\n'
    'printf "%s" "${ACTIONS_RUNNER_INPUT_JITCONFIG-}" > "$LOG_DIR/run-env"\n'
    "echo running\n"
)


@pytest.fixture
def runner(tmp_path: Path) -> dict[str, Path]:
    dirs = {name: tmp_path / name for name in ("runner", "log")}
    for path in dirs.values():
        path.mkdir()
    for name, body in (("env.sh", FAKE_ENV), ("run.sh", FAKE_RUN)):
        script = dirs["runner"] / name
        script.write_text(body, encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return dirs


def _entrypoint(
    dirs: dict[str, Path], *args: str, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_DIR": str(dirs["runner"]),
        "LOG_DIR": str(dirs["log"]),
        **extra,
    }
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(
        [bash, str(ENTRYPOINT), *args], env=env, capture_output=True, text=True, check=False
    )


JIT = "eyJ0b2tlbiI6IlNFQ1JFVC1KSVQtQ09ORklHIn0="


def test_jit_hands_the_jit_config_through_the_environment_not_argv(
    runner: dict[str, Path],
) -> None:
    result = _entrypoint(runner, "jit", ACTIONS_RUNNER_INPUT_JITCONFIG=JIT)
    assert result.returncode == 0, result.stderr
    assert "running" in result.stdout
    args = (runner["log"] / "run-args").read_text(encoding="utf-8")
    assert JIT not in args, "JIT 設定不能出現在 run.sh 的命令列"
    assert "--jitconfig" not in args
    assert (runner["log"] / "run-env").read_text(encoding="utf-8") == JIT
    saw = (runner["log"] / "run-saw").read_text(encoding="utf-8").split()
    assert ".env" in saw, "先產生 .env 再啟動 runner"


def test_jit_never_prints_the_jit_config(runner: dict[str, Path]) -> None:
    ok = _entrypoint(runner, "jit", ACTIONS_RUNNER_INPUT_JITCONFIG=JIT)
    assert JIT not in ok.stdout + ok.stderr
    missing = _entrypoint(runner, "jit")
    assert missing.returncode != 0
    assert "ACTIONS_RUNNER_INPUT_JITCONFIG" in missing.stderr
    assert not (runner["log"] / "run-saw").exists() or missing.returncode != 0


def test_jit_refuses_an_empty_jit_config(runner: dict[str, Path]) -> None:
    result = _entrypoint(runner, "jit", ACTIONS_RUNNER_INPUT_JITCONFIG="")
    assert result.returncode != 0
    assert not (runner["log"] / "run-args").exists()


def test_the_script_never_echoes_the_jit_config_variable() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.lstrip().startswith(("echo", "printf")):
            assert "$ACTIONS_RUNNER_INPUT_JITCONFIG" not in line
            assert "${ACTIONS_RUNNER_INPUT_JITCONFIG" not in line.replace(
                "ACTIONS_RUNNER_INPUT_JITCONFIG:?", ""
            )


@pytest.mark.parametrize("args", [("bogus",), ("register",), ("run",), ()])
def test_only_jit_is_accepted(runner: dict[str, Path], args: tuple[str, ...]) -> None:
    result = _entrypoint(runner, *args, ACTIONS_RUNNER_INPUT_JITCONFIG=JIT)
    assert result.returncode == 2
    assert not (runner["log"] / "run-args").exists()


def test_shellcheck_matches_ubuntu_latest_and_is_checksummed() -> None:
    """apt 的 shellcheck（0.9.0）跟 ubuntu-latest（0.11.0）規則不同，改用官方 release 驗 sha256。"""
    instructions = _instructions()
    (add,) = [i for i in instructions if i.startswith("ADD ")]
    assert "--checksum=sha256:" in add
    assert "shellcheck/releases/download/v0.11.0/" in add
    assert any("install -m 0755" in i and "/usr/local/bin/shellcheck" in i for i in instructions)
    apt = next(i for i in instructions if "apt-get install" in i)
    assert not re.search(r"\bshellcheck\b", apt), "不要再用 apt 的 shellcheck"
