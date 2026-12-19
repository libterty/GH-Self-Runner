"""Helpers for the secrets_vault.py (pat-store) tests: sandbox, pty runner, vault operations.

The tests do not depend on real repo state:
- Each test builds a fake repo root in tmp (copies the tool, creates inventories/<env>/).
- The tool's PATH is an empty directory: the tool must not call any external program, and fails if
it does.
- The PAT and vault password are typed through the pty's controlling terminal (getpass opens
/dev/tty), not through argv, environment variables or stdin.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import termios
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from helpers import ROOT

ENV_NAME = "local"
VAULT_PASSWORD = "fake-vault-password-Zk3p9Qw"
# Prompt markers: the vault password prompt contains "password", the PAT prompt contains "GitHub
# PAT". Each occurrence is answered once.
PROMPT_MARK = re.compile("password|GitHub PAT")


def makefile_ansible_core_version() -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^ANSIBLE_CORE_VERSION := (\S+)$", text, re.MULTILINE)
    assert match, "ANSIBLE_CORE_VERSION not found in the Makefile"
    return match.group(1)


def makefile_pyyaml_version() -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^PYYAML_VERSION := (\S+)$", text, re.MULTILINE)
    assert match, "PYYAML_VERSION not found in the Makefile"
    return match.group(1)


def makefile_secrets_python() -> str:
    """The Python version condition the Makefile sets for SECRETS_TOOL (ansible-core 2.22 needs 3.13
    or newer)."""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^SECRETS_PYTHON := (\S+)$", text, re.MULTILINE)
    assert match, "SECRETS_PYTHON not found in the Makefile"
    return match.group(1)


def fake_classic_pat() -> str:
    return "ghp" + "_" + "Zk3p9Qw2" * 4 + "Lm7x"


def fake_fine_grained_pat() -> str:
    return "github" + "_pat_" + "11ABCDEFG0Tq8Zm2Lk9Vb4" + "_" + "Wy3Pf6Hd5Nc7Xr1Jg8"


# ---------------------------------------------------------------- vault operations (tests only)

_VAULT_OP = r"""
import base64, json, sys
from ansible.parsing.vault import VaultLib, VaultSecret
req = json.load(sys.stdin)
def lib(pw):
    return VaultLib([("default", VaultSecret(pw.encode()))])
data = base64.b64decode(req["data"])
if req["op"] == "decrypt":
    out = lib(req["password"]).decrypt(data)
elif req["op"] == "encrypt":
    out = lib(req["password"]).encrypt(data)
elif req["op"] == "rekey":
    plain = lib(req["password"]).decrypt(data)
    out = lib(req["new_password"]).encrypt(plain)
print(base64.b64encode(out).decode())
"""


class VaultOps:
    """Encrypt and decrypt with VaultLib using the session venv's python; password and data go
    through stdin, not argv."""

    def __init__(self, python: Path) -> None:
        self.python = python

    def _run(self, **req: str | bytes) -> bytes:
        payload = {k: (base64.b64encode(v).decode() if k == "data" else v) for k, v in req.items()}
        result = subprocess.run(
            [str(self.python), "-c", _VAULT_OP],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise ValueError("vault operation failed")
        return base64.b64decode(result.stdout.strip())

    def decrypt(self, data: bytes, password: str) -> bytes:
        return self._run(op="decrypt", password=password, data=data)

    def encrypt(self, data: bytes, password: str) -> bytes:
        return self._run(op="encrypt", password=password, data=data)

    def rekey(self, data: bytes, old: str, new: str) -> bytes:
        return self._run(op="rekey", password=old, new_password=new, data=data)

    def decrypt_mapping(self, data: bytes, password: str) -> dict[str, str]:
        import yaml

        loaded = yaml.safe_load(self.decrypt(data, password))
        assert isinstance(loaded, dict)
        return loaded


# ---------------------------------------------------------------- pty runner


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    tty: str
    prompts: int
    elapsed: float
    output: str = field(init=False)

    def __post_init__(self) -> None:
        self.output = self.stdout + self.stderr + self.tty


def run_with_pty(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    passwords: list[str],
    timeout: float = 60.0,
    keep_cr: bool = False,
    on_tick: Callable[[subprocess.Popen[bytes]], None] | None = None,
) -> RunResult:
    """The child runs with the pty as its controlling terminal: each prompt containing "password"
    gets the next password in turn; output goes through a pipe."""
    master, slave = os.openpty()
    if keep_cr:
        # Turn off ICRNL: a \r in the input reaches getpass unchanged instead of being turned into a
        # newline by the terminal
        attrs = termios.tcgetattr(slave)
        attrs[0] &= ~termios.ICRNL
        termios.tcsetattr(slave, termios.TCSANOW, attrs)

    def become_controlling_tty() -> None:
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        pass_fds=(slave,),
        preexec_fn=become_controlling_tty,
    )
    os.close(slave)
    sel = selectors.DefaultSelector()
    sel.register(master, selectors.EVENT_READ, "tty")
    assert proc.stdout is not None and proc.stderr is not None
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
    buffers = {"tty": b"", "stdout": b"", "stderr": b""}
    answered = 0
    try:
        # On macOS the pty master does not always give EOF after the child exits, so completion
        # means all pipes closed and the process exited.
        while any(k.data != "tty" for k in sel.get_map().values()) or proc.poll() is None:
            if time.monotonic() - start > timeout:
                proc.kill()
                raise TimeoutError(
                    f"{argv[2:]} exceeded {timeout} seconds; tty={buffers['tty']!r} "
                    f"stdout={buffers['stdout']!r} stderr={buffers['stderr']!r}"
                )
            if on_tick is not None:
                on_tick(proc)  # lets the test send signals or inspect state mid-run
            for key, _ in sel.select(timeout=0.2):
                try:
                    chunk = os.read(key.fd, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                buffers[key.data] += chunk
                if key.data == "tty":
                    seen = len(
                        PROMPT_MARK.findall(buffers["tty"].decode("utf-8", errors="replace"))
                    )
                    while answered < seen and answered < len(passwords):
                        os.write(master, (passwords[answered] + "\n").encode())
                        answered += 1
        returncode = proc.wait(timeout=10)
    finally:
        sel.close()
        os.close(master)
        if proc.poll() is None:
            proc.kill()
    seen_prompts = len(PROMPT_MARK.findall(buffers["tty"].decode("utf-8", errors="replace")))
    return RunResult(
        returncode,
        buffers["stdout"].decode("utf-8", errors="replace"),
        buffers["stderr"].decode("utf-8", errors="replace"),
        buffers["tty"].decode("utf-8", errors="replace"),
        seen_prompts,
        time.monotonic() - start,
    )


# ---------------------------------------------------------------- the whole test environment


class Sandbox:
    """Fake repo, HOME and TMPDIR under tmp; run() runs the tool with fake passwords."""

    def __init__(self, base: Path, python: Path, ops: VaultOps) -> None:
        self.base = base
        self.python = python
        self.ops = ops
        self.repo = base / "repo"
        self.home = base / "home"
        self.tmpdir = base / "tmp"
        self.empty_path = base / "empty-path"
        for d in (self.home, self.tmpdir, self.empty_path):
            d.mkdir(parents=True)
        # The scan must prove it scanned something: put one neutral file in each of HOME and TMPDIR,
        # since an empty directory does not count as scanned
        (self.home / ".canary").write_text("neutral\n", encoding="utf-8")
        (self.tmpdir / ".canary").write_text("neutral\n", encoding="utf-8")
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        src = ROOT / "scripts" / "secrets_vault.py"
        assert src.is_file(), (
            f"{src} does not exist: do not skip silently, or the test runs against an empty repo"
        )
        shutil.copy(src, scripts / "secrets_vault.py")
        for env in (ENV_NAME, "other"):
            inv = self.repo / "inventories" / env
            inv.mkdir(parents=True)
            (inv / "hosts.example.yml").write_text("all: {}\n", encoding="utf-8")

    def vault_path(self, env: str = ENV_NAME) -> Path:
        return self.repo / "inventories" / env / "ci-runner.vault"

    def write_ci_vault(
        self, mapping: dict[str, str], password: str = VAULT_PASSWORD, env: str = ENV_NAME
    ) -> None:
        import yaml

        data = yaml.safe_dump(mapping, allow_unicode=True)
        self.vault_path(env).write_bytes(self.ops.encrypt(data.encode("utf-8"), password))

    def state(self) -> dict[str, bytes]:
        """The content of every file under inventories/ (including hidden temp files)."""
        root = self.repo / "inventories"
        return {
            str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
        }

    def tool_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "PATH": str(self.empty_path),
            "HOME": str(self.home),
            "TMPDIR": str(self.tmpdir),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "en_US.UTF-8",
        }
        env.update(extra or {})
        return env

    def run(
        self,
        *args: str,
        passwords: list[str] | None = None,
        timeout: float = 60.0,
        keep_cr: bool = False,
    ) -> RunResult:
        return run_with_pty(
            [str(self.python), str(self.repo / "scripts" / "secrets_vault.py"), *args],
            cwd=self.repo,
            env=self.tool_env(),
            # Creating a new encrypted file asks twice; extras are never used
            passwords=[VAULT_PASSWORD, VAULT_PASSWORD] if passwords is None else passwords,
            timeout=timeout,
            keep_cr=keep_cr,
        )

    def run_without_tty(self, *args: str, stdin_text: str = "") -> RunResult:
        """No controlling terminal (new session, stdin on a pipe); if the tool falls back to reading
        stdin it gets stdin_text."""
        start = time.monotonic()
        result = subprocess.run(
            [str(self.python), str(self.repo / "scripts" / "secrets_vault.py"), *args],
            cwd=self.repo,
            env=self.tool_env(),
            input=stdin_text,
            capture_output=True,
            text=True,
            start_new_session=True,
            timeout=60,
            check=False,
        )
        return RunResult(
            result.returncode, result.stdout, result.stderr, "", 0, time.monotonic() - start
        )

    def pat_store(self, target: str, *extra: str, **kwargs: object) -> RunResult:
        return self.run(
            "pat-store",
            "--for",
            target,
            "--inventories-dir",
            "inventories",
            *extra,
            **kwargs,  # type: ignore[arg-type]
        )

    def scan_for(self, needles: list[str], roots: list[Path]) -> tuple[dict[str, int], list[str]]:
        """Scan file contents root by root; return how many files each root scanned and the paths
        that matched."""
        encoded = [n.encode() for n in needles]
        per_root: dict[str, int] = {}
        hits: list[str] = []
        for root in roots:
            count = 0
            for path in root.rglob("*"):
                if not path.is_file() or path.is_symlink():
                    continue
                count += 1
                if any(n in path.read_bytes() for n in encoded):
                    hits.append(str(path))
            per_root[str(root)] = count
        return per_root, hits


def python_of_venv(venv: Path) -> Path:
    return venv / ("Scripts" if sys.platform == "win32" else "bin") / "python"


@pytest.fixture(scope="session")
def tool_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A venv with ansible-core (the version the Makefile pins) and pyyaml.

    The Makefile's SECRETS_TOOL is `uv run --with ...`; the tests restrict PATH to shims only,
    and uv's temporary environment cannot find python, so a venv of the same version is built once
    per session and run directly.
    """
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("uv not found", pytrace=False)
    venv = tmp_path_factory.mktemp("secrets-venv") / "venv"
    version = makefile_ansible_core_version()
    for cmd in (
        [uv, "venv", "-q", "--python", makefile_secrets_python(), str(venv)],
        [
            uv,
            "pip",
            "install",
            "-q",
            # no .pyc is written on each run, so compile once up front instead of recompiling
            # ansible every time
            "--compile-bytecode",
            "--python",
            str(python_of_venv(venv)),
            f"ansible-core=={version}",
            f"pyyaml=={makefile_pyyaml_version()}",
        ],
    ):
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            pytest.fail(f"venv creation failed: {result.stderr}", pytrace=False)
    return python_of_venv(venv)
