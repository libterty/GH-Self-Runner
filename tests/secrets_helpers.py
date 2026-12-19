"""secrets_vault.py（pat-store）的測試輔助：沙盒、pty 執行器、vault 操作。

測試不依賴真的 repo 狀態：
- 每個測試在 tmp 建一個假的 repo 根目錄（複製工具、建 inventories/<環境>/）。
- 工具的 PATH 是一個空目錄：工具不該叫任何外部程式，叫了就會失敗。
- PAT 與 vault 密碼經 pty 的控制終端機輸入（getpass 開 /dev/tty），不經 argv、環境變數或 stdin。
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
# 提示的標記：vault 密碼的提示含「password」，PAT 的提示含「GitHub PAT」。每出現一次就答一個。
PROMPT_MARK = re.compile("password|GitHub PAT")


def makefile_ansible_core_version() -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^ANSIBLE_CORE_VERSION := (\S+)$", text, re.MULTILINE)
    assert match, "Makefile 找不到 ANSIBLE_CORE_VERSION"
    return match.group(1)


def makefile_pyyaml_version() -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^PYYAML_VERSION := (\S+)$", text, re.MULTILINE)
    assert match, "Makefile 找不到 PYYAML_VERSION"
    return match.group(1)


def makefile_secrets_python() -> str:
    """Makefile 給 SECRETS_TOOL 指定的 Python 版本條件（ansible-core 2.22 要 3.13 以上）。"""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^SECRETS_PYTHON := (\S+)$", text, re.MULTILINE)
    assert match, "Makefile 找不到 SECRETS_PYTHON"
    return match.group(1)


def fake_classic_pat() -> str:
    return "ghp" + "_" + "Zk3p9Qw2" * 4 + "Lm7x"


def fake_fine_grained_pat() -> str:
    return "github" + "_pat_" + "11ABCDEFG0Tq8Zm2Lk9Vb4" + "_" + "Wy3Pf6Hd5Nc7Xr1Jg8"


# ---------------------------------------------------------------- vault 操作（只在測試裡）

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
    """用 session venv 的 python 做 VaultLib 加解密；密碼與資料經 stdin，不進 argv。"""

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
            raise ValueError("vault 操作失敗")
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


# ---------------------------------------------------------------- pty 執行器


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
    """子行程以 pty 為控制終端機：看到含「password」的提示就依序寫入一組密碼；輸出走 pipe。"""
    master, slave = os.openpty()
    if keep_cr:
        # 關掉 ICRNL：輸入裡的 \r 原樣送給 getpass，不被終端機改成換行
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
        # macOS 的 pty master 在子行程結束後不一定給 EOF，所以以 pipe 都關了且行程結束為準。
        while any(k.data != "tty" for k in sel.get_map().values()) or proc.poll() is None:
            if time.monotonic() - start > timeout:
                proc.kill()
                raise TimeoutError(
                    f"{argv[2:]} 超過 {timeout} 秒；tty={buffers['tty']!r} "
                    f"stdout={buffers['stdout']!r} stderr={buffers['stderr']!r}"
                )
            if on_tick is not None:
                on_tick(proc)  # 測試要在執行途中送訊號、看狀態用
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


# ---------------------------------------------------------------- 整個測試環境


class Sandbox:
    """tmp 底下的假 repo、HOME、TMPDIR；run() 以假密碼執行工具。"""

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
        # 掃描要證明真的掃到東西：HOME 與 TMPDIR 各放一個中性的檔案，空目錄不算「掃過」
        (self.home / ".canary").write_text("neutral\n", encoding="utf-8")
        (self.tmpdir / ".canary").write_text("neutral\n", encoding="utf-8")
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        src = ROOT / "scripts" / "secrets_vault.py"
        assert src.is_file(), f"{src} 不存在：不能靜默跳過，不然測的是空 repo"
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
        """inventories/ 底下每個檔案的內容（含隱藏的暫存檔）。"""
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
            # 新建加密檔問兩次；多給的不會被用到
            passwords=[VAULT_PASSWORD, VAULT_PASSWORD] if passwords is None else passwords,
            timeout=timeout,
            keep_cr=keep_cr,
        )

    def run_without_tty(self, *args: str, stdin_text: str = "") -> RunResult:
        """沒有控制終端機（新 session、stdin 接管線）（工具若退回讀 stdin 會讀到 stdin_text）。"""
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
        """逐 root 掃檔案內容，回傳每個 root 掃了幾個檔案與命中的路徑。"""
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
    """裝了 ansible-core（Makefile 鎖的版本）與 pyyaml 的 venv。

    Makefile 的 SECRETS_TOOL 是 `uv run --with ...`；測試要把 PATH 限縮成只有 shim，
    uv 臨時環境找不到 python，所以改在 session 內建一個同版本的 venv 直接跑。
    """
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("找不到 uv", pytrace=False)
    venv = tmp_path_factory.mktemp("secrets-venv") / "venv"
    version = makefile_ansible_core_version()
    for cmd in (
        [uv, "venv", "-q", "--python", makefile_secrets_python(), str(venv)],
        [
            uv,
            "pip",
            "install",
            "-q",
            "--compile-bytecode",  # 每次執行都不寫 .pyc，先編好才不會每次重編 ansible
            "--python",
            str(python_of_venv(venv)),
            f"ansible-core=={version}",
            f"pyyaml=={makefile_pyyaml_version()}",
        ],
    ):
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            pytest.fail(f"建 venv 失敗：{result.stderr}", pytrace=False)
    return python_of_venv(venv)
