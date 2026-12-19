"""make ci-pat-store: encrypt the CI runner PAT into inventories/<env>/ci-runner.vault.

The encrypted file is not version-controlled (.gitignore blocks it), and the tool does not touch
git, writing only that one file.
PATs are always assembled at run time (fake_classic_pat, fake_fine_grained_pat), so no full token
appears in the test files
and hygiene-check does not block them. How the deploy side reads the encrypted file is in
test_ci_pool_wiring.py and the last section here.
"""

from __future__ import annotations

import stat
import subprocess

import pytest
from helpers import ROOT, jinja_env, playbook_plays
from secrets_helpers import (
    ENV_NAME,
    VAULT_PASSWORD,
    Sandbox,
    VaultOps,
    fake_classic_pat,
    fake_fine_grained_pat,
    tool_python,  # noqa: F401  (session fixture)
)

CLASSIC = fake_classic_pat()
FINE = fake_fine_grained_pat()
VAULT_HEADER = b"$ANSIBLE_VAULT;1.1;AES256\n"


@pytest.fixture
def sb(tmp_path, tool_python):  # noqa: F811
    return Sandbox(tmp_path, tool_python, VaultOps(tool_python))


def ci_mapping(sb: Sandbox, env: str = ENV_NAME, password: str = VAULT_PASSWORD) -> dict[str, str]:
    return sb.ops.decrypt_mapping(sb.vault_path(env).read_bytes(), password)


def assert_no_pat(text: str) -> None:
    for pat in (CLASSIC, FINE):
        assert pat not in text


# ---------------------------------------------------------------- writing


def test_store_both_writes_the_same_pat_to_listener_and_probe(sb):
    result = sb.pat_store("both", passwords=[CLASSIC, VAULT_PASSWORD, VAULT_PASSWORD])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"listener": CLASSIC, "probe": CLASSIC}
    assert sb.vault_path().read_bytes().startswith(VAULT_HEADER)
    # Only the owner can read it; no temp file is left behind
    assert stat.S_IMODE(sb.vault_path().stat().st_mode) == 0o600
    assert sorted(sb.state()) == [
        f"{ENV_NAME}/ci-runner.vault",
        f"{ENV_NAME}/hosts.example.yml",
        "other/hosts.example.yml",
    ]
    assert "not committed to git" in result.output
    assert_no_pat(result.output)
    assert result.prompts == 3  # PAT, vault password, confirmation


def test_the_environment_defaults_to_local_and_can_be_chosen(sb):
    result = sb.pat_store("listener", "--env", "other", passwords=[FINE, *[VAULT_PASSWORD] * 2])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb, "other") == {"listener": FINE}
    assert not sb.vault_path(ENV_NAME).exists()
    result = sb.pat_store("listener", passwords=[CLASSIC, *[VAULT_PASSWORD] * 2])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"listener": CLASSIC}


@pytest.mark.parametrize("env", ["missing", "../local", "-x", ""])
def test_an_unknown_or_odd_environment_stops_before_asking_anything(sb, env):
    before = sb.state()
    result = sb.pat_store("both", "--env", env)
    assert result.returncode != 0
    assert result.prompts == 0
    assert sb.state() == before


def test_store_for_one_role_keeps_the_other(sb):
    sb.write_ci_vault({"listener": CLASSIC, "probe": CLASSIC})
    result = sb.pat_store("listener", passwords=[FINE, VAULT_PASSWORD])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"listener": FINE, "probe": CLASSIC}
    assert result.prompts == 2  # an old file exists: the vault password is asked only once
    result = sb.pat_store("probe", passwords=[FINE, VAULT_PASSWORD])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"listener": FINE, "probe": FINE}


def test_store_probe_only_into_a_new_file_leaves_listener_absent(sb):
    result = sb.pat_store("probe", passwords=[FINE, VAULT_PASSWORD, VAULT_PASSWORD])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"probe": FINE}


def test_store_same_content_changes_nothing(sb):
    sb.write_ci_vault({"listener": CLASSIC, "probe": CLASSIC})
    before = sb.state()
    result = sb.pat_store("both", passwords=[CLASSIC, VAULT_PASSWORD])
    assert result.returncode == 0, result.output
    assert "No change" in result.output
    assert sb.state() == before


# ---------------------------------------------------------------- rejected input


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "not-a-token",
        "ghp" + "_tooshort",
        "ghp" + "_" + "a" * 37,
        "github" + "_pat_short",
        VAULT_PASSWORD,
        CLASSIC + "x",
    ],
    ids=[
        "empty",
        "blank",
        "junk",
        "short-classic",
        "long-classic",
        "short-fine",
        "vault-pw",
        "extra",
    ],
)
def test_bad_pat_input_stops_without_writing_or_echoing_it(sb, bad):
    before = sb.state()
    result = sb.pat_store("both", passwords=[bad, VAULT_PASSWORD, VAULT_PASSWORD])
    assert result.returncode != 0
    assert sb.state() == before
    assert result.prompts == 1  # an invalid PAT stops it, and the vault password is not asked
    if bad.strip():
        assert bad not in result.output


def test_wrong_vault_password_for_an_existing_file_stops(sb):
    sb.write_ci_vault({"listener": CLASSIC})
    before = sb.state()
    result = sb.pat_store("both", passwords=[FINE, "wrong-vault-password-xx"])
    assert result.returncode != 0
    assert "cannot be decrypted" in result.output
    assert sb.state() == before
    assert_no_pat(result.output)


def test_new_file_needs_a_password_of_at_least_20_characters(sb):
    before = sb.state()
    short = "x" * 19
    result = sb.pat_store("both", passwords=[CLASSIC, short, short])
    assert result.returncode != 0
    assert "20" in result.output
    assert sb.state() == before
    ok = "y" * 20
    assert sb.pat_store("both", passwords=[CLASSIC, ok, ok]).returncode == 0


def test_existing_file_with_a_short_password_is_still_opened(sb):
    sb.write_ci_vault({"listener": CLASSIC}, password="short-pw")
    result = sb.pat_store("probe", passwords=[FINE, "short-pw"])
    assert result.returncode == 0, result.output
    assert ci_mapping(sb, password="short-pw") == {"listener": CLASSIC, "probe": FINE}


def test_mismatched_vault_password_confirmation_writes_nothing(sb):
    before = sb.state()
    result = sb.pat_store(
        "both", passwords=[CLASSIC, VAULT_PASSWORD, "another-password-of-20-chars"]
    )
    assert result.returncode != 0
    assert sb.state() == before


def test_store_without_a_tty_stops_and_never_reads_stdin(sb):
    before = sb.state()
    result = sb.run_without_tty(
        "pat-store", "--for", "both", "--inventories-dir", "inventories", stdin_text=CLASSIC + "\n"
    )
    assert result.returncode != 0
    assert "terminal" in result.output
    assert sb.state() == before
    assert_no_pat(result.output)


def test_store_rejects_an_unknown_target(sb):
    before = sb.state()
    result = sb.run("pat-store", "--for", "everyone", "--inventories-dir", "inventories")
    assert result.returncode != 0
    assert result.prompts == 0
    assert sb.state() == before


def test_ci_vault_with_unknown_keys_is_refused_by_store(sb):
    sb.write_ci_vault({"listener": CLASSIC, "mystery": "x"})
    before = sb.state()
    result = sb.pat_store("probe", passwords=[FINE, VAULT_PASSWORD])
    assert result.returncode != 0
    assert "mystery" in result.output
    assert sb.state() == before


def test_a_failed_write_leaves_no_partial_file(sb):
    """The directory is not writable: no half-written file and no temp file is left behind."""
    directory = sb.vault_path().parent
    directory.chmod(0o500)
    try:
        before = sb.state()
        result = sb.pat_store("both", passwords=[CLASSIC, VAULT_PASSWORD, VAULT_PASSWORD])
    finally:
        directory.chmod(0o700)
    assert result.returncode != 0
    assert sb.state() == before
    assert_no_pat(result.output)


def test_store_never_leaves_the_pat_on_the_mac_in_plain_text(sb):
    result = sb.pat_store("both", passwords=[CLASSIC, VAULT_PASSWORD, VAULT_PASSWORD])
    assert result.returncode == 0
    per_root, hits = sb.scan_for([CLASSIC, VAULT_PASSWORD], [sb.tmpdir, sb.home, sb.repo])
    print(f"files={per_root} hits={len(hits)}")
    assert all(count > 0 for count in per_root.values())
    assert hits == []


# ---------------------------------------------------------------- whitespace


@pytest.mark.parametrize(
    "raw",
    [CLASSIC + "\r", "  " + CLASSIC, CLASSIC + "   ", "\t" + CLASSIC + "\t"],
    ids=["crlf", "leading", "trailing", "tabs"],
)
def test_whitespace_around_a_pat_is_stripped_before_storing(sb, raw):
    result = sb.pat_store("listener", passwords=[raw, VAULT_PASSWORD, VAULT_PASSWORD], keep_cr=True)
    assert result.returncode == 0, result.output
    assert ci_mapping(sb) == {"listener": CLASSIC}
    assert "\r" not in sb.ops.decrypt(sb.vault_path().read_bytes(), VAULT_PASSWORD).decode()


def test_whitespace_inside_a_pat_is_rejected(sb):
    before = sb.state()
    bad = CLASSIC[:10] + " " + CLASSIC[10:]
    result = sb.pat_store("listener", passwords=[bad, VAULT_PASSWORD, VAULT_PASSWORD])
    assert result.returncode != 0
    assert sb.state() == before


# ---------------------------------------------------------------- the encrypted file stays out of
# version control


def test_the_encrypted_file_is_ignored_by_git() -> None:
    for env in ("local", "other"):
        result = subprocess.run(
            ["git", "check-ignore", "-q", f"inventories/{env}/ci-runner.vault"],
            cwd=ROOT,
            check=False,
        )
        assert result.returncode == 0, env
    tracked = subprocess.run(
        ["git", "ls-files", "--", ":(glob)inventories/*/ci-runner.vault"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert tracked == ""


# ---------------------------------------- deploy side: deploy_runner.yml and the Makefile


def _read_vault_task() -> dict:
    (play,) = playbook_plays(ROOT / "deploy_runner.yml")
    (task,) = [t for t in play["pre_tasks"] if "ansible.builtin.include_vars" in t]
    return task


def test_deploy_runner_reads_the_vault_file_on_the_mac_with_no_log() -> None:
    task = _read_vault_task()
    args = task["ansible.builtin.include_vars"]
    assert args == {"file": "{{ github_runner_ci_vault_file }}", "name": "github_runner_ci_vault"}
    assert task["no_log"] is True
    (play,) = playbook_plays(ROOT / "deploy_runner.yml")
    assert play["vars"]["github_runner_ci_vault_file"] == "{{ inventory_dir }}/ci-runner.vault"


@pytest.mark.parametrize(
    ("state", "exists", "check_mode", "reads"),
    [
        ("present", True, False, True),
        ("present", False, False, False),
        ("present", True, True, False),
        ("present", False, True, False),
        # Removal does not need the PAT: it is not read even if the encrypted file is there, so
        # removal still works without a vault password (or with a broken encrypted file)
        ("absent", True, False, False),
        ("absent", False, False, False),
        ("absent", True, True, False),
    ],
)
def test_the_vault_file_is_read_only_to_deploy_when_it_exists_and_never_in_check_mode(
    state: str, exists: bool, check_mode: bool, reads: bool
) -> None:
    task = _read_vault_task()
    env = jinja_env()
    env.tests["file"] = lambda path: exists and path == "/inv/local/ci-runner.vault"
    expression = " and ".join(f"({w})" for w in task["when"])
    held = env.compile_expression(expression)(
        github_runner_ci_vault_file="/inv/local/ci-runner.vault",
        ansible_check_mode=check_mode,
        github_runner_state=state,
    )
    assert bool(held) is reads


def _make_dry_run(target: str, inventories: str) -> str:
    result = subprocess.run(
        ["make", "-n", target, "ENV=local", f"INVENTORIES_DIR={inventories}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# The last playbook in site.yml is deploy_runner.yml, so deploy-site and deploy-runner ask for the
# vault password under the same conditions
@pytest.mark.parametrize("target", ["deploy-runner", "deploy-site"])
def test_make_deploy_asks_for_the_vault_password_only_when_the_file_exists(
    tmp_path, target: str
) -> None:
    (tmp_path / "local").mkdir()
    assert "--ask-vault-pass" not in _make_dry_run(target, str(tmp_path))
    (tmp_path / "local" / "ci-runner.vault").write_bytes(VAULT_HEADER)
    assert "--ask-vault-pass" in _make_dry_run(target, str(tmp_path))
    # --check does not read the encrypted file, so it does not ask for the vault password
    assert "--ask-vault-pass" not in _make_dry_run(f"{target}-check", str(tmp_path))


def test_make_remove_runner_removes_without_asking_for_the_vault_password(tmp_path) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "ci-runner.vault").write_bytes(VAULT_HEADER)
    out = _make_dry_run("remove-runner", str(tmp_path))
    (command,) = [line for line in out.splitlines() if "deploy_runner.yml" in line]
    assert "-e github_runner_state=absent" in command
    assert "--ask-vault-pass" not in command
    assert "--check" not in command


def test_make_ci_pat_store_runs_the_tool_with_the_environment_and_target() -> None:
    result = subprocess.run(
        ["make", "-n", "ci-pat-store", "FOR=both"], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "ENV='local'" in result.stdout
    assert 'pat-store --for "$FOR" --env "$ENV"' in result.stdout
    assert "--with ansible-core==" in result.stdout
    other = subprocess.run(
        ["make", "-n", "ci-pat-store", "FOR=probe", "ENV=other"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert "ENV='other'" in other.stdout


def test_make_ci_pat_store_needs_a_target() -> None:
    result = subprocess.run(["make", "ci-pat-store"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "FOR=" in result.stdout + result.stderr
