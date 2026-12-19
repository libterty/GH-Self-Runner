"""images/ci-runner/: the CI runner image (Dockerfile and entrypoint script), and how bundle
builds it.

The spec is docs/spec/ci-runner.md#shared-pool-and-listener,
docs/spec/ci-runner.md#runner-pod-isolation.
The entrypoint script is run for real in tmp_path with fake env.sh and run.sh:
the JIT config reaches run.sh only through an environment variable (not in argv) and is not printed,
and without a JIT config it fails.
Deliberately not tested, only verifiable on the host: that docker build really succeeds, and
whether the official image's run.sh, given no arguments, reads this JIT config from the environment.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from helpers import ROLES, ROOT, group_vars, jinja_env, load_yaml, tasks_in

IMAGE_DIR = ROOT / "images" / "ci-runner"
DOCKERFILE = IMAGE_DIR / "Dockerfile"
ENTRYPOINT = IMAGE_DIR / "entrypoint.sh"
BUNDLE_TASKS = ROLES / "bundle" / "tasks" / "main.yml"
BUNDLE_DEFAULTS = ROLES / "bundle" / "defaults" / "main.yml"


def _instructions() -> list[str]:
    """The Dockerfile instructions (continuation lines joined, comments removed)."""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


# ---------------------------------------------------------------------------
# Dockerfile
# ---------------------------------------------------------------------------


def test_the_base_is_the_official_runner_pinned_by_the_amd64_digest() -> None:
    (base,) = [i for i in _instructions() if i.startswith("FROM ")]
    match = re.fullmatch(r"FROM ghcr\.io/actions/actions-runner:(\S+)@(sha256:[0-9a-f]{64})", base)
    assert match, base
    # The version matches versions.yml: change both together when upgrading
    assert match.group(1) == group_vars("versions.yml")["github_runner_version"]
    # The linux/amd64 manifest, not the multi-platform index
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
    # The last USER decides the run identity: a numeric uid, matching the Pod's runAsUser
    # (github_runner_uid)
    assert users[-1] == f"USER {group_vars('github_runner.yml')['github_runner_uid']}:1001"
    assert users[-1] == "USER 1001:1001"
    assert 'ENTRYPOINT ["/usr/local/bin/ci-runner-entrypoint.sh"]' in instructions
    copies = [i for i in instructions if i.startswith("COPY ")]
    assert copies == [
        "COPY --chown=root:root --chmod=0755 entrypoint.sh /usr/local/bin/ci-runner-entrypoint.sh"
    ]
    assert os.access(ENTRYPOINT, os.X_OK)


# ---------------------------------------------------------------------------
# bundle: build the runner image, write the record file
# ---------------------------------------------------------------------------


def _bundle_task(name: str) -> dict:
    (task,) = [t for t in tasks_in(BUNDLE_TASKS) if t["name"] == name]
    return task


def _tag(dockerfile: str, entrypoint: str) -> str:
    expression = load_yaml(BUNDLE_DEFAULTS)["bundle_ci_runner_tag"]
    files = {"/i/Dockerfile": dockerfile, "/i/entrypoint.sh": entrypoint}
    env = jinja_env()
    return env.from_string(expression).render(
        github_runner_version="2.338.2",
        github_runner_image_dir="/i",
        lookup=lambda kind, path: files[path],
    )


def test_the_image_tag_is_the_version_and_a_hash_of_the_files() -> None:
    tag = _tag("FROM x", "echo")
    assert re.fullmatch(r"2\.338\.2-[0-9a-f]{12}", tag), tag
    # Changing any file gives a new tag, so the Pods the listener creates switch to the new one
    assert _tag("FROM y", "echo") != tag
    assert _tag("FROM x", "echo hi") != tag
    assert _tag("FROM x", "echo") == tag


def test_bundle_builds_the_runner_image_from_the_repo_and_writes_the_record() -> None:
    build = _bundle_task("Build the CI runner image and save it as a tarball")
    argv = build["ansible.builtin.command"]["argv"]
    assert argv[:3] == ["docker", "buildx", "build"]
    assert argv[argv.index("--file") + 1] == "{{ github_runner_image_dir }}/Dockerfile"
    assert argv[-1] == "{{ github_runner_image_dir }}"
    tag = "{{ github_runner_image_name }}:{{ bundle_ci_runner_tag }}"
    assert argv[argv.index("--tag") + 1] == tag
    assert argv[argv.index("--output") + 1] == (
        "type=docker,dest={{ bundle_dir }}/{{ bundle_ci_runner_tarball }}.tmp"
    )
    assert build["ansible.builtin.command"]["creates"] == (
        "{{ bundle_dir }}/{{ bundle_ci_runner_tarball }}"
    )
    record = _bundle_task("Write the CI runner image name for deploy_runner.yml")
    copy = record["ansible.builtin.copy"]
    assert copy["dest"] == "{{ bundle_dir }}/{{ github_runner_image_record }}"
    assert copy["content"] == "{{ github_runner_image_name }}:{{ bundle_ci_runner_tag }}\n"
    assert group_vars("github_runner.yml")["github_runner_image_record"] == "ci-runner-image"
    assert group_vars("github_runner.yml")["github_runner_image_name"] == "gh-self-runner-runner"


def test_the_runner_tarball_name_matches_what_airgap_images_imports() -> None:
    """airgap_images finds the tarball with docker.io/library/<name:tag> after replacing [/:@] with
    _."""
    defaults = load_yaml(BUNDLE_DEFAULTS)
    rendered = (
        jinja_env()
        .from_string(defaults["bundle_ci_runner_tarball"])
        .render(
            github_runner_image_name="gh-self-runner-runner",
            bundle_ci_runner_tag="2.338.2-0123456789ab",
        )
    )
    ref = "docker.io/library/gh-self-runner-runner:2.338.2-0123456789ab"
    assert rendered == "images/" + re.sub(r"[/:@]", "_", ref) + ".tar"


def test_the_runner_tarball_is_made_private_and_summed_like_the_rest() -> None:
    names = [t["name"] for t in tasks_in(BUNDLE_TASKS)]
    moved = names.index("Move the finished CI runner tarball into place")
    assert moved < names.index("Take group and other access off every bundle file")
    assert names.index("Write the CI runner image name for deploy_runner.yml") < names.index(
        "Write SHA256SUMS for the whole bundle"
    )


# ---------------------------------------------------------------------------
# Entrypoint: jit (the runner Pod created by the listener)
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
    assert JIT not in args, "the JIT config must not appear on run.sh's command line"
    assert "--jitconfig" not in args
    assert (runner["log"] / "run-env").read_text(encoding="utf-8") == JIT
    saw = (runner["log"] / "run-saw").read_text(encoding="utf-8").split()
    assert ".env" in saw, "generate .env before starting the runner"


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
    """apt's shellcheck (0.9.0) has different rules from ubuntu-latest's (0.11.0), so use the
    official release and verify its sha256."""
    instructions = _instructions()
    (add,) = [i for i in instructions if i.startswith("ADD ")]
    assert "--checksum=sha256:" in add
    assert "shellcheck/releases/download/v0.11.0/" in add
    assert any("install -m 0755" in i and "/usr/local/bin/shellcheck" in i for i in instructions)
    apt = next(i for i in instructions if "apt-get install" in i)
    assert not re.search(r"\bshellcheck\b", apt), "do not use apt's shellcheck again"
