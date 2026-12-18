#!/usr/bin/env python3
"""把 CI runner 的 PAT 加密存進 inventories/<環境>/ci-runner.vault（pat-store）。

在管理者的 Mac 上跑。加密檔不進版控（.gitignore 擋住），只放在這台 Mac，要另外備份；
deploy_runner.yml 部署時用 include_vars 讀它（make deploy-runner 會問 vault 密碼）。
加密檔是 YAML mapping，鍵只有 listener 與 probe。

值與 vault 密碼的處理規則：
- PAT 與 vault 密碼只從不回顯的終端機提示（getpass）讀，不讀 ANSIBLE_VAULT_PASSWORD_FILE
  或 ansible.cfg，也不寫密碼檔。沒有終端機就停，不退回讀 stdin。
- 值不進 argv、環境變數，也不寫成明文檔；不呼叫任何外部程式。
- 在行程內用 ansible 的 VaultLib 加解密，不呼叫 ansible-vault CLI。
- 錯誤訊息只講檔名與狀況，不印值，也不轉印例外的內容。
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
# 第一次建加密檔時的密碼下限：加密檔外流時可以被離線暴力破解，
# ansible vault 的 KDF 固定 10000 次 PBKDF2。
MIN_NEW_PASSWORD_LENGTH = 20


class ToolError(Exception):
    """可以直接顯示給管理者的失敗；訊息裡不能有值。"""


# ---------------------------------------------------------------- 設定與驗證


def resolve_env_dir(env: str, inventories_dir: str) -> Path:
    if not ENV_RE.fullmatch(env):
        raise ToolError(f"環境名稱 {env!r} 不合法：只能用英數、點、底線、減號")
    base = Path(inventories_dir)
    if not base.is_absolute():
        base = ROOT / base
    env_dir = base / env
    if not env_dir.is_dir():
        raise ToolError(f"找不到環境目錄 {env_dir}")
    return env_dir


def require_tty() -> None:
    """密碼只從終端機輸入。getpass 在開不了 /dev/tty 時會退回讀 stdin，這裡先擋掉。"""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise ToolError("這個指令要在終端機裡跑，PAT 與 vault 密碼只從終端機輸入") from None
    os.close(fd)


# ---------------------------------------------------------------- vault


def ask_password(*, confirm: bool) -> str:
    try:
        password = getpass.getpass("Vault 密碼：")
        if not password:
            raise ToolError("vault 密碼不能是空的")
        if confirm and len(password) < MIN_NEW_PASSWORD_LENGTH:
            raise ToolError(
                f"新建加密檔的 vault 密碼至少要 {MIN_NEW_PASSWORD_LENGTH} 個字元，沒有寫任何東西。"
            )
        if confirm and getpass.getpass("再輸入一次 Vault 密碼確認：") != password:
            raise ToolError("兩次輸入的 vault 密碼不一樣，沒有寫任何東西")
    except (EOFError, KeyboardInterrupt):
        raise ToolError("沒有輸入 vault 密碼") from None
    return password


def make_vault(password: str) -> VaultLib:
    return VaultLib([("default", VaultSecret(password.encode("utf-8")))])


def decrypt_mapping(vault: VaultLib, data: bytes) -> dict[str, str]:
    """解密並解析成 {名稱: 值}。任何失敗都只回固定訊息，不轉印例外（可能帶內容）。"""
    try:
        loaded = yaml.safe_load(vault.decrypt(data))
    except Exception:
        raise ToolError(f"{CI_VAULT_FILENAME} 解不開：vault 密碼不對，或檔案被改過") from None
    if not isinstance(loaded, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in loaded.items()
    ):
        raise ToolError(f"{CI_VAULT_FILENAME} 解開後不是 {{名稱: 字串}} 的 mapping")
    return loaded


def encrypt_mapping(vault: VaultLib, values: dict[str, str]) -> bytes:
    plain = yaml.safe_dump(values, default_flow_style=False, allow_unicode=True, width=10**6)
    ciphertext = vault.encrypt(plain.encode("utf-8"))
    # 寫出去之前先讀回比對，免得 YAML 的型別轉換悄悄改掉值
    if decrypt_mapping(vault, ciphertext) != values:
        raise ToolError("加密後讀回的內容跟原本不一致，沒有寫任何東西")
    return ciphertext


# ---------------------------------------------------------------- 檔案


def read_existing(vault_path: Path) -> bytes | None:
    if not vault_path.exists() and not vault_path.is_symlink():
        return None
    if not vault_path.is_file() or vault_path.is_symlink():
        raise ToolError(f"{vault_path} 不是一般檔案")
    return vault_path.read_bytes()


def write_atomically(vault_path: Path, ciphertext: bytes) -> None:
    """先寫同目錄的暫存檔（0600）再換名：中途失敗不會留下寫一半的加密檔。"""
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
        raise ToolError(f"{CI_VAULT_FILENAME} 裡有不認得的鍵：{', '.join(unknown)}")


def ask_pat() -> str:
    """不回顯地讀一把 PAT。訊息不印輸入的內容（貼錯的可能是別的機密）。"""
    try:
        pat = getpass.getpass("GitHub PAT（輸入不會顯示）：").strip()
    except (EOFError, KeyboardInterrupt):
        raise ToolError("沒有輸入 PAT") from None
    if not pat:
        raise ToolError("PAT 是空的，沒有寫任何東西")
    if not PAT_RE.fullmatch(pat):
        raise ToolError(
            "輸入的不是 GitHub PAT 的格式（ghp_ 加 36 個英數，或 github_pat_ 開頭），沒有寫任何東西"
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
    names = "、".join(roles)
    if old_bytes is not None and updated == current:
        print(f"內容沒變：{env} 的 {CI_VAULT_FILENAME} 的 {names} 已經是這把 PAT，沒有改檔案。")
        return 0
    write_atomically(vault_path, encrypt_mapping(vault, updated))
    print(
        f"已存 {names} 的 PAT 到 {vault_path}。這個檔案不進版控，記得另外備份；"
        "部署時 make deploy-runner 會問 vault 密碼。"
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
    """SIGTERM 當 Ctrl-C 處理，讓 write_atomically 的清理會跑。"""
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
        print("已中斷", file=sys.stderr)
        return 130
    except Exception as exc:
        # 例外的訊息與 traceback 可能帶著值（解析失敗時的片段），一律不印，只留類別名稱。
        print(f"未預期的錯誤（{type(exc).__name__}），沒有印出細節", file=sys.stderr)
        return 1


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main(sys.argv[1:]))
