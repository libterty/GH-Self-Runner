#!/usr/bin/env python3
"""Encrypt the CI runner PATs into inventories/<env>/ci-runner.vault (pat-store).

Runs on the administrator's Mac. The encrypted file is not committed (.gitignore blocks it);
it lives only on this Mac and must be backed up separately. deploy_runner.yml reads it with
include_vars at deploy time (make deploy-runner asks for the vault password).
The encrypted file is a YAML mapping whose only keys are listener and probe.

Rules for handling values and the vault password:
- The PAT and the vault password are read only from a non-echoing terminal prompt (getpass).
  The tool does not read ANSIBLE_VAULT_PASSWORD_FILE or ansible.cfg and never writes a
  password file. With no terminal it stops instead of falling back to stdin.
- Values never go into argv or environment variables and are never written as a plaintext
  file; the tool calls no external program.
- Encryption and decryption happen in-process with ansible's VaultLib, not the ansible-vault
  CLI.
- Error messages name only the file and the situation; they never print a value or echo an
  exception's content.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import re
import signal
import sys
import tempfile
from pathlib import Path

import yaml
from ansible.parsing.vault import VaultLib, VaultSecret

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV = "local"
ENV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CI_VAULT_FILENAME = "ci-runner.vault"
PAT_ROLES = ("listener", "probe")
PAT_RE = re.compile(r"ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}")
# Minimum password length when the encrypted file is first created: a leaked file can be
# brute-forced offline, and ansible vault's KDF is fixed at 10000 PBKDF2 iterations.
MIN_NEW_PASSWORD_LENGTH = 20


class ToolError(Exception):
    """A failure shown to the administrator as is; the message must not contain a value."""


# ---------------------------------------------------------------- settings and validation


def resolve_env_dir(env: str, inventories_dir: str) -> Path:
    if not ENV_RE.fullmatch(env):
        raise ToolError(
            f"Environment name {env!r} is invalid: "
            "use only letters, digits, dots, underscores and hyphens"
        )
    base = Path(inventories_dir)
    if not base.is_absolute():
        base = ROOT / base
    env_dir = base / env
    if not env_dir.is_dir():
        raise ToolError(f"Environment directory not found: {env_dir}")
    return env_dir


def require_tty() -> None:
    """Accept passwords only from a terminal.

    getpass falls back to stdin when /dev/tty cannot be opened; block that here.
    """
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise ToolError(
            "This command must run in a terminal; "
            "the PAT and vault password are accepted only from a terminal"
        ) from None
    os.close(fd)


# ---------------------------------------------------------------- vault


def ask_password(*, confirm: bool) -> str:
    try:
        password = getpass.getpass("Vault password: ")
        if not password:
            raise ToolError("The vault password cannot be empty")
        if confirm and len(password) < MIN_NEW_PASSWORD_LENGTH:
            raise ToolError(
                f"The vault password for a new encrypted file must be at least "
                f"{MIN_NEW_PASSWORD_LENGTH} characters. Nothing was written."
            )
        if confirm and getpass.getpass("Re-enter the vault password to confirm: ") != password:
            raise ToolError("The two vault passwords do not match. Nothing was written")
    except (EOFError, KeyboardInterrupt):
        raise ToolError("No vault password entered") from None
    return password


def make_vault(password: str) -> VaultLib:
    return VaultLib([("default", VaultSecret(password.encode("utf-8")))])


def decrypt_mapping(vault: VaultLib, data: bytes) -> dict[str, str]:
    """Decrypt and parse into {name: value}.

    Any failure yields only a fixed message and never echoes the exception (it may carry content).
    """
    try:
        loaded = yaml.safe_load(vault.decrypt(data))
    except Exception:
        raise ToolError(
            f"{CI_VAULT_FILENAME} cannot be decrypted: "
            "wrong vault password, or the file was modified"
        ) from None
    if not isinstance(loaded, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in loaded.items()
    ):
        raise ToolError(f"{CI_VAULT_FILENAME} did not decrypt to a {{name: string}} mapping")
    return loaded


def encrypt_mapping(vault: VaultLib, values: dict[str, str]) -> bytes:
    plain = yaml.safe_dump(values, default_flow_style=False, allow_unicode=True, width=10**6)
    ciphertext = vault.encrypt(plain.encode("utf-8"))
    # Read it back and compare before writing, so YAML type coercion cannot silently change a value
    if decrypt_mapping(vault, ciphertext) != values:
        raise ToolError(
            "The content read back after encryption differs from the original. Nothing was written"
        )
    return ciphertext


# ---------------------------------------------------------------- files


def read_existing(vault_path: Path) -> bytes | None:
    if not vault_path.exists() and not vault_path.is_symlink():
        return None
    if not vault_path.is_file() or vault_path.is_symlink():
        raise ToolError(f"{vault_path} is not a regular file")
    return vault_path.read_bytes()


def write_atomically(vault_path: Path, ciphertext: bytes) -> None:
    """Write a temporary file (0600) in the same directory, then rename it.

    A failure midway never leaves a half-written encrypted file.
    """
    fd, tmp_name = tempfile.mkstemp(dir=vault_path.parent, prefix=f".{vault_path.name}.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(ciphertext)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, vault_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- pat-store


def check_pat_mapping(values: dict[str, str]) -> None:
    unknown = sorted(set(values) - set(PAT_ROLES))
    if unknown:
        raise ToolError(f"{CI_VAULT_FILENAME} contains unrecognized keys: {', '.join(unknown)}")


def ask_pat() -> str:
    """Read one PAT without echo. Messages never print the input (it may be another secret)."""
    try:
        pat = getpass.getpass("GitHub PAT (input is hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        raise ToolError("No PAT entered") from None
    if not pat:
        raise ToolError("The PAT is empty. Nothing was written")
    if not PAT_RE.fullmatch(pat):
        raise ToolError(
            "The input is not in GitHub PAT format "
            "(ghp_ plus 36 alphanumerics, or starting with github_pat_). Nothing was written"
        )
    return pat


def cmd_pat_store(target: str, env: str, inventories_dir: str) -> int:
    roles = PAT_ROLES if target == "both" else (target,)
    vault_path = resolve_env_dir(env, inventories_dir) / CI_VAULT_FILENAME
    old_bytes = read_existing(vault_path)
    require_tty()
    pat = ask_pat()
    vault = make_vault(ask_password(confirm=old_bytes is None))
    current: dict[str, str] = {}
    if old_bytes is not None:
        current = decrypt_mapping(vault, old_bytes)
        check_pat_mapping(current)
    updated = {**current, **dict.fromkeys(roles, pat)}
    names = ", ".join(roles)
    if old_bytes is not None and updated == current:
        print(
            f"No change: {names} in {CI_VAULT_FILENAME} for {env} already holds this PAT; "
            "the file was not modified."
        )
        return 0
    write_atomically(vault_path, encrypt_mapping(vault, updated))
    print(
        f"Stored the {names} PAT in {vault_path}. "
        "This file is not committed to git; back it up separately. "
        "make deploy-runner will ask for the vault password at deploy time."
    )
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    store = sub.add_parser("pat-store")
    store.add_argument("--for", dest="target", required=True, choices=["listener", "probe", "both"])
    store.add_argument("--env", default=DEFAULT_ENV)
    store.add_argument("--inventories-dir", default="inventories")
    return parser.parse_args(argv)


def _terminate(signum: int, frame: object) -> None:
    """Treat SIGTERM like Ctrl-C so the cleanup in write_atomically runs."""
    raise KeyboardInterrupt


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    signal.signal(signal.SIGTERM, _terminate)
    try:
        return cmd_pat_store(args.target, args.env, args.inventories_dir)
    except ToolError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        # An exception message or traceback may carry a value (a fragment from a failed parse);
        # never print it, keep only the class name.
        print(f"Unexpected error ({type(exc).__name__}); details withheld", file=sys.stderr)
        return 1


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main(sys.argv[1:]))
