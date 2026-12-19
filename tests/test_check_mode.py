"""乾淨主機上的 --check：k3s 還沒裝，讀叢集的步驟要跳過並警告，dry-run 繼續跑完。

叢集在不在由 roles/kube/tasks/detect.yml 判斷：只在 --check 時探測 API，
結果放 kube_cluster_reachable。
正式跑時不探測、一律當成叢集在，行為跟以前一樣；--check 而且叢集在時也跟以前一樣。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    all_tasks,
    argv_text,
    include_role_args,
    module_of,
    rel,
    render_string,
    task_files,
    tasks_in,
    when_holds,
)

DETECT = ROLES / "kube" / "tasks" / "detect.yml"
COMMAND_MODULES = {"ansible.builtin.command", "ansible.builtin.shell"}
# 讀叢集的指令：k3s kubectl、k3s ctr，以及這個 repo 的 helm
CLUSTER_COMMAND = re.compile(r"\bk3s (kubectl|ctr)\b|helm_path")
Task = dict[str, Any]


def _named(path: Path, prefix: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} 找到 {len(matches)} 個"
    return matches[0]


# ---------------------------------------------------------------------------
# 偵測：只在 --check 時探測，一次執行只探測一次
# ---------------------------------------------------------------------------


def test_the_probe_reads_the_api_only_in_check_mode_and_never_fails() -> None:
    probe = _named(DETECT, "Probe the cluster API")
    assert argv_text(probe) == "k3s kubectl get --raw /readyz"
    assert probe["changed_when"] is False
    assert probe["check_mode"] is False
    # 探測失敗就是答案（叢集不在），不是錯誤
    assert probe["failed_when"] is False
    assert probe["register"] == "kube_cluster_probe"
    assert when_holds(probe, ansible_check_mode=True) is True
    # 正式跑不探測：行為跟加這個檔案之前一樣
    assert when_holds(probe, ansible_check_mode=False) is False
    # 已經探測過（前一個 role 或前一個 play）就不再探測
    assert when_holds(probe, ansible_check_mode=True, kube_cluster_reachable=False) is False


@pytest.mark.parametrize(
    ("check_mode", "probe", "reachable"),
    [
        (False, {"skipped": True}, True),  # 正式跑：一律當成叢集在，讀不到就讓原本的 task 失敗
        (True, {"rc": 0, "stdout": "ok"}, True),  # --check 而且叢集在：跟以前一樣
        (True, {"rc": 1, "stderr": "connection refused"}, False),  # k3s 裝了但 API 沒回應
        (True, {"rc": 2, "msg": "No such file or directory"}, False),  # 乾淨主機：沒有 k3s
    ],
)
def test_the_cluster_counts_as_reachable_unless_a_dry_run_probe_failed(
    check_mode: bool, probe: dict[str, Any], reachable: bool
) -> None:
    record = _named(DETECT, "Record whether the cluster can be read")
    expression = record["ansible.builtin.set_fact"]["kube_cluster_reachable"]
    rendered = render_string(expression, ansible_check_mode=check_mode, kube_cluster_probe=probe)
    assert rendered.strip() == str(reachable)
    assert when_holds(record, ansible_check_mode=check_mode) is True
    assert when_holds(record, ansible_check_mode=check_mode, kube_cluster_reachable=True) is False


def _includes_detect(task: Task) -> bool:
    args = include_role_args(task)
    if args is not None:
        return args.get("name") == "kube" and args.get("tasks_from") == "detect.yml"
    return task.get("ansible.builtin.include_tasks") == "detect.yml"


def test_every_task_file_that_uses_the_fact_detects_the_cluster_first() -> None:
    """kube_cluster_reachable 沒定義就用到會直接失敗：用它的 task 檔案自己先 include detect.yml。"""
    users = 0
    for path in task_files():
        if path == DETECT:
            continue
        tasks = tasks_in(path)
        using = [i for i, t in enumerate(tasks) if "kube_cluster_reachable" in str(t.get("when"))]
        if not using:
            continue
        users += 1
        detects = [i for i, t in enumerate(tasks) if _includes_detect(t)]
        assert detects, f"{rel(path)} 用了 kube_cluster_reachable，卻沒有先 include detect.yml"
        assert detects[0] < using[0], rel(path)
    print(f"用到 kube_cluster_reachable 的 task 檔案：{users} 個")
    assert users >= 3


# ---------------------------------------------------------------------------
# 每個 dry-run 也照跑的叢集讀取，叢集不在時要嘛跳過、要嘛不會失敗
# ---------------------------------------------------------------------------


def _survives_a_missing_cluster(task: Task) -> bool:
    when = str(task.get("when", ""))
    # 跳過的條件：叢集讀不到，或整個 --check 都不跑（例如等 Ready）
    if "kube_cluster_reachable" in when or "not ansible_check_mode" in when:
        return True
    failed_when = task.get("failed_when")
    return failed_when is False or "ansible_check_mode" in str(failed_when)


def test_every_cluster_read_that_runs_in_check_mode_survives_a_missing_cluster() -> None:
    reads = 0
    offenders = []
    for path, task in all_tasks():
        if module_of(task) not in COMMAND_MODULES or task.get("check_mode") is not False:
            continue
        if not CLUSTER_COMMAND.search(argv_text(task)):
            continue
        reads += 1
        if not _survives_a_missing_cluster(task):
            offenders.append(f"{rel(path)}: {task['name']}")
    print(f"--check 也照跑的叢集讀取：{reads} 個，叢集不在時會失敗的 {len(offenders)} 個")
    assert reads >= 4
    assert offenders == []


def test_the_survival_check_catches_a_cluster_read_that_would_fail() -> None:
    """負面對照：沒有 when、也沒有放寬 failed_when 的叢集讀取會被抓到。"""
    bare: Task = {
        "name": "Read it",
        "ansible.builtin.command": {"argv": ["k3s", "kubectl", "get", "nodes"]},
        "check_mode": False,
    }
    assert not _survives_a_missing_cluster(bare)
    assert _survives_a_missing_cluster({**bare, "when": "kube_cluster_reachable | bool"})
    assert _survives_a_missing_cluster({**bare, "failed_when": False})
    assert _survives_a_missing_cluster({**bare, "when": "not ansible_check_mode"})


# ---------------------------------------------------------------------------
# 真的 ansible-core：k3s 不在時 --check 跑得完，而且印出跳過了什麼
# ---------------------------------------------------------------------------

CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


@pytest.fixture(scope="module")
def uvx() -> str:
    found = shutil.which("uvx")
    if found is None:
        if os.environ.get("CI"):
            pytest.fail("CI 上沒有 uvx，實際跑 ansible 的測試不能當成通過。", pytrace=False)
        pytest.skip("沒有 uvx，略過實際跑 ansible 的測試。")
    assert CORE_VERSION, "Makefile 找不到 ANSIBLE_CORE_VERSION"
    return found


def _fake_bundle(
    root: Path, images: list[dict[str, str]], charts: tuple[str, ...] = (), pinned: str = ""
) -> Path:
    """--check 會讀到的檔案：SHA256SUMS 與每個映像的 tarball。

    內容不重要：--check 不驗 sha256。
    """
    bundle = root / "bundle"
    (bundle / "images").mkdir(parents=True)
    lines = []
    for image in images:
        name = "images/" + re.sub(r"[/:@]", "_", image["ref"]) + ".tar"
        (bundle / name).write_bytes(b"not a real image")
        lines.append(f"{'0' * 64}  {name}")
    if charts:
        (bundle / "charts").mkdir()
    for chart in charts:
        (bundle / "charts" / chart).write_bytes(b"not a real chart")
    # 有釘 sha256 的 chart（LGTM）：SHA256SUMS 那一行要跟 versions.yml 一樣，--check 只比對這一行
    lines += pinned.splitlines()
    (bundle / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bundle.chmod(0o755)
    (bundle / "SHA256SUMS").chmod(0o644)
    return bundle


def run_check_without_cluster(
    uvx: str, tmp_path: Path, tasks: list[Task], extra: list[str] | None = None
) -> str:
    """在 localhost 用 --check 跑 tasks；PATH 上的 k3s 一律失敗（API 沒回應）。回傳輸出。"""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    k3s = fake_bin / "k3s"
    k3s.write_text(
        "#!/bin/sh\necho 'The connection to the server 127.0.0.1:6443 was refused' >&2\nexit 1\n",
        encoding="utf-8",
    )
    k3s.chmod(0o755)
    playbook = tmp_path / "play.yml"
    # 跟 deploy_*.yml 一樣收集 facts（模板會用到主機名稱）
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": True, "tasks": tasks}]
    playbook.write_text(yaml.safe_dump(play, allow_unicode=True), encoding="utf-8")
    command = [
        uvx,
        "--from",
        f"ansible-core=={CORE_VERSION.group(1) if CORE_VERSION else ''}",
        "ansible-playbook",
        str(playbook),
        "--check",
    ]
    for group_vars_file in sorted(GROUP_VARS.glob("*.yml")):
        command += ["-e", f"@{group_vars_file}"]
    command += [
        "-e",
        f"infra_deploy_dir={tmp_path / 'deploy'}",
        "-e",
        f"bundle_dir={tmp_path / 'bundle'}",
        *(extra or []),
    ]
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "ANSIBLE_ROLES_PATH": str(ROLES),
        "ANSIBLE_CONFIG": str(tmp_path / "none.cfg"),
        "ANSIBLE_LOCALHOST_WARNING": "False",
        "ANSIBLE_NOCOLOR": "1",
    }
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=300, env=env, cwd=tmp_path
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    assert "failed=0" in output
    return output


def _include(role: str, tasks_from: str = "main.yml", **variables: Any) -> Task:
    task: Task = {"ansible.builtin.include_role": {"name": role, "tasks_from": tasks_from}}
    if variables:
        task["vars"] = variables
    return task


def _assert_no_release_reported(output: str) -> None:
    """叢集讀不到時已經警告「當成還沒安裝」，不能同時又報 helm release 會安裝（#44）。"""
    assert "--check: helm release" not in output


def test_a_dry_run_without_a_cluster_gets_through_the_observability_stack(
    uvx: str, tmp_path: Path
) -> None:
    images = yaml.safe_load((GROUP_VARS / "images.yml").read_text(encoding="utf-8"))
    versions = yaml.safe_load((GROUP_VARS / "versions.yml").read_text(encoding="utf-8"))
    charts = versions["lgtm_charts"]
    files = {f"{c['name']}-{c['version']}.tgz": c["sha256"] for c in charts.values()}
    pinned = "\n".join(f"{sha}  charts/{name}" for name, sha in files.items())
    _fake_bundle(tmp_path, images["lgtm_images"], charts=tuple(files), pinned=pinned)
    output = run_check_without_cluster(
        uvx,
        tmp_path,
        [
            _include("airgap_images", airgap_images_list="{{ lgtm_images }}"),
            _include("observability_fs"),
        ],
        # 量的是跑測試這台電腦的磁碟，跟主機無關
        extra=["-e", "lgtm_min_free_gb=0"],
    )
    warnings = [line for line in output.splitlines() if "[WARNING] --check" in line]
    print("\n".join(warnings))
    for skipped in (
        "monitoring-namespace",
        "Grafana",
        *(f"helm release {release} was not read" for release in charts),
    ):
        assert any(skipped in line for line in warnings), skipped
    _assert_no_release_reported(output)
