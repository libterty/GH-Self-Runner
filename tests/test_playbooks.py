"""playbook 與 role 的通用靜態檢查：結構、機密、claim 殘留、airgap、順序。

沒有 claim 與主機鎖：安裝順序由 site.yml 決定。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    all_tasks,
    argv_text,
    dump,
    include_role_args,
    load_yaml,
    module_of,
    playbook_plays,
    playbook_tasks,
    rel,
)

SITE = ROOT / "site.yml"
DEPLOY_K3S = ROOT / "deploy_k3s.yml"
DEPLOY_OBSERVABILITY = ROOT / "deploy_observability.yml"
DEPLOY_RUNNER = ROOT / "deploy_runner.yml"
Task = dict[str, Any]

EXPECTED_ROLES = {
    "k3s",
    "helm",
    "kube",
    "airgap_images",
    "bundle",
    "observability_fs",
    "github_runner",
    "preflight",
}


def own_yaml_files() -> list[Path]:
    """repo 自己的 YAML：playbook、group_vars、inventory、role 的 tasks 等。"""
    files = [*ROOT.glob("*.yml"), *GROUP_VARS.glob("*.yml"), *(ROOT / "inventories").rglob("*.yml")]
    for kind in ("tasks", "handlers", "defaults", "vars"):
        files.extend(ROLES.glob(f"*/{kind}/*.yml"))
    return sorted(set(files))


# ---------------------------------------------------------------------------
# 結構
# ---------------------------------------------------------------------------


def test_every_yaml_file_parses() -> None:
    files = own_yaml_files()
    assert len(files) >= 25, f"只找到 {len(files)} 個 YAML，路徑可能錯了"
    for path in files:
        load_yaml(path)


def test_every_task_has_a_name() -> None:
    pairs = all_tasks()
    assert len(pairs) >= 40, f"只走訪到 {len(pairs)} 個 task"
    unnamed = [f"{rel(p)}: {module_of(t)}" for p, t in pairs if not t.get("name")]
    assert unnamed == []


def _real_roles() -> set[str]:
    return {p.name for p in ROLES.iterdir() if p.is_dir() and (p / "tasks").is_dir()}


def test_the_expected_roles_exist_and_nothing_else() -> None:
    present = {p.name for p in ROLES.iterdir() if p.is_dir()}
    assert present >= EXPECTED_ROLES, EXPECTED_ROLES - present
    for name in EXPECTED_ROLES:
        assert any((ROLES / name).glob("tasks/*.yml")), name
    # 沒有 EXPECTED_ROLES 以外的 role：多了就要想清楚它屬於哪支 deploy playbook
    assert _real_roles() == EXPECTED_ROLES


# ---------------------------------------------------------------------------
# claim、主機鎖、安裝標記一個都不留
# ---------------------------------------------------------------------------

REMOVED_WORDS = (
    "shared_state",
    "shared_claim",
    "shared_precheck",
    "shared-owner",
    "shared_adopt",
    "install-started",
    "shared_self",
    "shared_peer",
)


def _scanned_files() -> list[Path]:
    """roles/、根目錄的 *.yml、group_vars/ 底下的檔案。"""
    files = [*ROOT.glob("*.yml")]
    files += [p for p in GROUP_VARS.parent.rglob("*") if p.is_file()]
    files += [p for p in ROLES.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    return sorted(files)


def test_no_claim_or_lock_remains() -> None:
    files = _scanned_files()
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits.extend(f"{path.relative_to(ROOT)}: {word}" for word in REMOVED_WORDS if word in text)
    print(f"掃了 {len(files)} 個檔案，命中 {len(hits)} 個")
    # 掃描範圍不能是空的：兩邊都是 0 看起來跟「全部乾淨」一模一樣
    assert len(files) >= 25
    assert hits == []


def test_the_scan_would_catch_a_claim_word(tmp_path: Path) -> None:
    """負面對照：掃描的寫法真的抓得到。"""
    sample = tmp_path / "x.yml"
    sample.write_text("when: shared_state.k3s == 'owned'\n", encoding="utf-8")
    text = sample.read_text(encoding="utf-8")
    assert [w for w in REMOVED_WORDS if w in text] == ["shared_state"]


# ---------------------------------------------------------------------------
# 機密：碰到 token、kubeconfig 內容的 task 都要 no_log
# ---------------------------------------------------------------------------

SENSITIVE = re.compile(r"token|kubeconfig|api[-_]key|\bsecret\b|ca\.crt|server-ca", re.IGNORECASE)
# 只碰名稱或公開內容、不碰機密內容的 task：寫明理由，不要為了過測試而放寬 SENSITIVE
NO_LOG_EXEMPT = {
    # 顯示給人看的 diff：每一行都先過遮蔽的 regex（token、secret、password、key 的值換掉），
    # test_k3s.py 驗證；no_log 會讓人看不到差異
    ("k3s/tasks/backup_config.yml", "Show what will change"),
    # 只查 Grafana admin Secret 在不在（--output name），不讀內容
    ("observability_fs/tasks/grafana_secret.yml", "Look for the Grafana admin Secret"),
    # helm 的 --kubeconfig 只帶路徑，不碰內容；values 經 stdin，沒有任何機密
    # （Grafana 的密碼在 Secret，不在 values，test_lgtm_charts.py 驗證）；helm 的錯誤輸出要看得到
    (
        "observability_fs/tasks/installed.yml",
        "List the installed release {{ observability_fs_release }}",
    ),
    (
        "observability_fs/tasks/release.yml",
        "Read the values of the installed release {{ observability_fs_release }}",
    ),
    ("observability_fs/tasks/release.yml", "Install or upgrade {{ observability_fs_release }}"),
}
# 真的碰到機密內容的 task：一定要有 no_log
MUST_HAVE_NO_LOG = {
    # stdin 帶 Grafana admin 的隨機密碼
    (
        "observability_fs/tasks/grafana_secret.yml",
        "Create the Grafana admin Secret with a random password",
    ),
    # config.yaml 可能帶 cluster token，diff 的原始輸出不能進 log（顯示給人看的是遮蔽過的版本）
    ("k3s/tasks/backup_config.yml", "Diff the current file against the new one"),
    # 共用池的兩把 PAT：讀進來、算雜湊、經 stdin 組成 Secret
    ("github_runner/tasks/present.yml", "Ask for the listener PAT"),
    ("github_runner/tasks/present.yml", "Keep the listener PAT that was typed in"),
    ("github_runner/tasks/present.yml", "Apply the listener PAT Secret"),
    ("github_runner/tasks/present.yml", "Hash the listener PAT"),
    ("github_runner/tasks/probe.yml", "Ask for the probe PAT"),
    ("github_runner/tasks/probe.yml", "Keep the probe PAT that was typed in"),
    ("github_runner/tasks/probe.yml", "Apply the probe PAT Secret"),
    # 在 Mac 上解密 PAT 的加密檔
    ("deploy_runner.yml", "Read the PATs from the encrypted file of this environment"),
}


def _tasks_missing_no_log(pairs: list[tuple[Path, Task]]) -> tuple[int, list[str]]:
    """回傳（碰到機密字眼的 task 數, 沒有 no_log 的 task 清單）。"""
    sensitive = 0
    missing: list[str] = []
    for path, task in pairs:
        key = (rel(path), task["name"])
        if not SENSITIVE.search(dump(task)) or key in NO_LOG_EXEMPT:
            continue
        sensitive += 1
        if task.get("no_log") is not True:
            missing.append(f"{key[0]}: {key[1]}")
    return sensitive, missing


def test_every_task_touching_secrets_has_no_log() -> None:
    pairs = all_tasks()
    sensitive, missing = _tasks_missing_no_log(pairs)
    # 命中的 task 靠 NO_LOG_EXEMPT 與 MUST_HAVE_NO_LOG 兩份清單另外鎖；
    # 所以掃描範圍要印出來，不能讓「0 命中」看起來像「已涵蓋」
    print(
        f"掃了 {len(pairs)} 個 task，碰到機密字眼的 {sensitive} 個，缺 no_log 的 {len(missing)} 個"
    )
    assert len(pairs) >= 40
    assert sensitive >= 3
    assert missing == []


def test_the_no_log_check_catches_a_task_that_touches_a_token(tmp_path: Path) -> None:
    """負面對照：碰到 token 又沒 no_log 的 task 會被抓到，有 no_log 的不會。"""
    leaky: Task = {"name": "Read it", "ansible.builtin.command": {"argv": ["cat", "token"]}}
    quiet: Task = {**leaky, "name": "Read it quietly", "no_log": True}
    path = ROLES / "k3s" / "tasks" / "main.yml"
    assert _tasks_missing_no_log([(path, leaky), (path, quiet)]) == (
        2,
        ["k3s/tasks/main.yml: Read it"],
    )


def test_the_exemptions_and_the_no_log_tasks_still_match_a_real_task() -> None:
    found = {(rel(p), t["name"]): t for p, t in all_tasks()}
    assert set(found) >= NO_LOG_EXEMPT | MUST_HAVE_NO_LOG
    for key in MUST_HAVE_NO_LOG:
        assert found[key].get("no_log") is True, key
    for key in NO_LOG_EXEMPT:
        # 豁免的 task 不准帶任何內容（from-literal、stringData、token 的值）
        assert not re.search(r"from-literal|from-file|stringData|b64decode", dump(found[key]))


# ---------------------------------------------------------------------------
# --check：唯讀的 command 在 dry-run 時照跑，跑不了的才跳過
# ---------------------------------------------------------------------------

COMMAND_MODULES = {"ansible.builtin.command", "ansible.builtin.shell", "ansible.builtin.script"}


def test_read_only_commands_run_in_check_mode_too() -> None:
    offenders = []
    checked = 0
    for path, task in all_tasks():
        if module_of(task) not in COMMAND_MODULES or task.get("changed_when") is not False:
            continue
        checked += 1
        skipped_on_purpose = "ansible_check_mode" in str(task.get("when", ""))
        if task.get("check_mode") is not False and not skipped_on_purpose:
            offenders.append(f"{rel(path)}: {task['name']}")
    print(f"檢查了 {checked} 個唯讀 command，違規 {len(offenders)} 個")
    assert checked >= 8
    assert offenders == []


# ---------------------------------------------------------------------------
# helm 只放在這個 repo 自己的目錄；主機端不連外
# ---------------------------------------------------------------------------


def test_nothing_uses_the_shared_helm_location() -> None:
    forbidden = "/usr/local/" + "bin/helm"
    files = _scanned_files()
    offenders = [
        str(p.relative_to(ROOT))
        for p in files
        if forbidden in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert len(files) >= 25
    assert offenders == []


PULL = re.compile(r"\b(docker|ctr|crictl|podman|nerdctl)\b.*\bpull\b")
# 主機端（所有 playbook 與除了 bundle 以外的 role）不准連外：下載只在 bundle.yml
OUTBOUND_MODULES = {
    "ansible.builtin.get_url",
    "ansible.builtin.uri",
    "ansible.builtin.apt",
    "ansible.builtin.apt_key",
    "ansible.builtin.apt_repository",
    "ansible.builtin.pip",
    "ansible.builtin.yum",
    "ansible.builtin.dnf",
    "ansible.builtin.package",
    "ansible.builtin.git",
    "ansible.builtin.subversion",
}
OUTBOUND_COMMANDS = re.compile(r"\b(curl|wget|apt|apt-get|pip|pip3|npm|git\s+clone|helm\s+pull)\b")


def test_no_task_pulls_an_image_from_a_registry() -> None:
    for path, task in all_tasks():
        assert not PULL.search(argv_text(task)), f"{rel(path)}: {task['name']}"
        assert not PULL.search(dump(task)), f"{rel(path)}: {task['name']}"


# 例外：共用池部署前不帶憑證查 GitHub API，確認 repo 是 private
# （docs/spec/ci-runner.md#deployment-and-registration）。只讀、不下載任何東西；
# 映像仍然只從 bundle/ 匯入。只有這個 role，不擴大到別的
OUTBOUND_ROLES = {"bundle", "github_runner"}


def _reaches_the_internet(task: Task) -> bool:
    return module_of(task) in OUTBOUND_MODULES or bool(OUTBOUND_COMMANDS.search(argv_text(task)))


def test_host_side_tasks_never_reach_the_internet() -> None:
    host_side = [
        (p, t)
        for p, t in all_tasks()
        if p.name != "bundle.yml" and rel(p).split("/")[0] not in OUTBOUND_ROLES
    ]
    assert len(host_side) > 30
    for path, task in host_side:
        assert not _reaches_the_internet(task), f"{rel(path)}: {task['name']}"


def test_the_runner_is_the_only_host_side_exception_and_really_downloads() -> None:
    """例外清單沒有過時：github_runner 真的有連外的 task（查 repo 是不是 private）。

    而且只有 deploy_runner.yml 用它。
    """
    runner = [(p, t) for p, t in all_tasks() if rel(p).split("/")[0] == "github_runner"]
    outbound = [t["name"] for _, t in runner if _reaches_the_internet(t)]
    print(f"github_runner 有 {len(runner)} 個 task，連外的 {len(outbound)} 個：{outbound}")
    assert outbound, "github_runner 沒有連外的 task，例外可以拿掉"
    assert _users_by_role()["github_runner"] == ["deploy_runner.yml"]


# ---------------------------------------------------------------------------
# deploy_k3s.yml 與 site.yml 的順序
# ---------------------------------------------------------------------------


def _role_names(path: Path) -> list[str]:
    return [
        args["name"] for t in playbook_tasks(path) if (args := include_role_args(t)) is not None
    ]


def test_deploy_k3s_order() -> None:
    play = playbook_plays(DEPLOY_K3S)
    assert len(play) == 1
    assert play[0].get("become") is True
    # 目錄先建（pre_tasks），再依序 k3s、helm
    pre = [module_of(t) for t in play[0]["pre_tasks"]]
    assert pre == ["ansible.builtin.file"]
    assert _role_names(DEPLOY_K3S) == ["k3s", "helm"]


def test_deploy_k3s_creates_the_deploy_directories_for_root_only() -> None:
    (task,) = playbook_plays(DEPLOY_K3S)[0]["pre_tasks"]
    args = task["ansible.builtin.file"]
    assert args["owner"] == "root"
    assert args["state"] == "directory"
    paths = list(task["loop"])
    assert paths[0] == "{{ infra_deploy_dir }}"
    for sub in ("bin", "manifests", "airgap", "airgap/images", "charts"):
        assert f"{{{{ infra_deploy_dir }}}}/{sub}" in paths, sub
    assert args["mode"] == "0700"
    assert all(p.startswith("{{ infra_deploy_dir }}") for p in paths)


def test_site_runs_preflight_then_the_three_deploy_playbooks_in_order() -> None:
    plays = load_yaml(SITE)
    assert plays[0]["name"].startswith("Preflight")
    imports = [p["ansible.builtin.import_playbook"] for p in plays[1:]]
    # 順序就是安裝順序：k3s 先，觀測元件其次（共用池的告警與 dashboard 要裝進 Grafana），共用池最後
    assert imports == ["deploy_k3s.yml", "deploy_observability.yml", "deploy_runner.yml"]
    assert len(plays) == 4
    # 每支 deploy_*.yml 都被 site.yml import 一次：新增了 playbook 卻忘了加進 site 會在這裡紅
    deploy_files = sorted(p.name for p in ROOT.glob("deploy_*.yml"))
    print(f"deploy playbook {len(deploy_files)} 支：{deploy_files}")
    assert sorted(imports) == deploy_files
    assert len(set(imports)) == len(imports)


def test_site_runs_preflight_before_first_import() -> None:
    plays = load_yaml(SITE)
    first_import = next(i for i, p in enumerate(plays) if "ansible.builtin.import_playbook" in p)
    assert first_import == 1
    assert plays[0]["hosts"] == "all"
    for path in (DEPLOY_K3S, DEPLOY_OBSERVABILITY, DEPLOY_RUNNER):
        assert path.is_file(), path.name
    # 每支被 import 的 playbook 都存在，而且路徑相對於 site.yml 所在的目錄
    for play in plays[1:]:
        assert (ROOT / play["ansible.builtin.import_playbook"]).is_file()


def test_deploy_k3s_gathers_facts_because_the_k3s_backup_name_uses_them() -> None:
    (play,) = playbook_plays(DEPLOY_K3S)
    assert play.get("gather_facts", True) is not False
    backup = (ROLES / "k3s" / "tasks" / "backup_config.yml").read_text(encoding="utf-8")
    assert "ansible_date_time" in backup


# ---------------------------------------------------------------------------
# 每個 role 只被一支 deploy playbook 使用（bundle 只在 bundle.yml）
# ---------------------------------------------------------------------------

# 例外：工具 role，不屬於任何單一元件，只被其他 role 用（include_role 套 manifest），
# playbook 不直接引用
TOOL_ROLES = {"kube"}
# 只給 site.yml 的 preflight 用：單獨跑 deploy_*.yml 時各自的 pre_tasks 自己檢查
SITE_ONLY_ROLES = {"preflight"}


def _roles_of(path: Path) -> set[str]:
    """一支 playbook 直接用到的 role：include_role、import_role 與 play 的 roles 清單。"""
    names = {a["name"] for t in playbook_tasks(path) if (a := include_role_args(t)) is not None}
    for play in playbook_plays(path):
        for entry in play.get("roles") or []:
            names.add(entry if isinstance(entry, str) else entry.get("role") or entry["name"])
    return names


def _users_by_role() -> dict[str, list[str]]:
    """role 名稱 -> 直接用它的 playbook（deploy_*.yml 與 bundle.yml；site.yml 只排順序，不算）。"""
    playbooks = [*sorted(ROOT.glob("deploy_*.yml")), ROOT / "bundle.yml"]
    users: dict[str, list[str]] = {name: [] for name in _real_roles()}
    for path in playbooks:
        for name in _roles_of(path):
            users.setdefault(name, []).append(path.name)
    return users


def test_every_role_is_used_by_exactly_one_deploy_playbook() -> None:
    users = _users_by_role()
    print(f"{len(users)} 個 role：{ {k: v for k, v in sorted(users.items())} }")
    assert len(users) >= 7
    exempt = TOOL_ROLES | SITE_ONLY_ROLES
    offenders = {name: v for name, v in users.items() if name not in exempt and len(v) != 1}
    assert offenders == {}
    # 沒有 playbook 引用不存在的 role
    assert set(users) == _real_roles()


def test_bundle_is_used_only_by_bundle_yml() -> None:
    users = _users_by_role()
    assert users["bundle"] == ["bundle.yml"]
    assert users["observability_fs"] == ["deploy_observability.yml"]


def test_the_tool_and_site_only_exemptions_are_real_exemptions() -> None:
    users = _users_by_role()
    for name in TOOL_ROLES | SITE_ONLY_ROLES:
        assert users[name] == [], f"{name} 被 deploy playbook 直接用了，不需要例外"
    assert "preflight" in _roles_of(SITE)


def test_the_exactly_one_check_catches_a_role_used_twice(tmp_path: Path) -> None:
    """負面對照：兩支 playbook 都用 bundle 以外的 role，會被抓到。"""
    first = tmp_path / "a.yml"
    second = tmp_path / "b.yml"
    play = (
        "- hosts: all\n  tasks:\n    - name: x\n"
        "      ansible.builtin.include_role:\n        name: k3s\n"
    )
    first.write_text(play, encoding="utf-8")
    second.write_text(play, encoding="utf-8")
    assert _roles_of(first) == _roles_of(second) == {"k3s"}
    roles_play = "- hosts: localhost\n  roles:\n    - role: bundle\n    - helm\n"
    third = tmp_path / "c.yml"
    third.write_text(roles_play, encoding="utf-8")
    assert _roles_of(third) == {"bundle", "helm"}
