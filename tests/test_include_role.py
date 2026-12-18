"""include_role 的 vars 不能放 lookup('template')：延遲求值會跑到被 include 的 role 去找模板。

實際發生過：某個 role 在 include_role（kube 的 apply.yml）的 vars 裡寫
lookup('ansible.builtin.template', 'namespace.yaml.j2')，真正 render 時先到被 include 的 role 的
templates/ 找，那裡剛好也有同名的模板，結果套成另一個 namespace 的 manifest。
正確的寫法：先在自己的 role 用 set_fact 把模板 render 成變數，再把變數傳給 include_role。
"""

from __future__ import annotations

import re
from pathlib import Path

from helpers import ROLES, all_tasks, dump, include_role_args, module_of, rel, tasks_in

INCLUDE_MODULES = {
    "ansible.builtin.include_role",
    "ansible.builtin.import_role",
    "include_role",
    "import_role",
}


def _role_includes() -> list[tuple[Path, dict[str, object]]]:
    return [(p, t) for p, t in all_tasks() if module_of(t) in INCLUDE_MODULES]


def _kube_apply_callers() -> list[Path]:
    """include kube 的 apply.yml 的 task 檔（detect.yml 不收 manifest，不算）。"""
    callers = set()
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        for task in tasks_in(path):
            args = include_role_args(task)
            if args and args["name"] == "kube" and args.get("tasks_from") == "apply.yml":
                callers.add(path)
    return sorted(callers)


def test_there_are_role_includes_to_check() -> None:
    names = {t[next(k for k in t if k in INCLUDE_MODULES)]["name"] for _, t in _role_includes()}
    print(f"被 include 的 role：{sorted(names)}")
    assert {"kube", "k3s", "helm"} <= names


def test_no_include_role_passes_a_template_lookup_in_its_vars() -> None:
    offenders = []
    for path, task in _role_includes():
        text = dump(task.get("vars", {}))
        if re.search(r"lookup\(", text) and "template" in text:
            offenders.append(f"{rel(path)}: {task['name']}")
        # 也不准把整個 template 查詢藏在 include_role 自己的參數裡
        args = dump(task[module_of(task)])
        assert not (re.search(r"lookup\(", args) and "template" in args), task["name"]
    assert offenders == []


def test_the_manifest_tasks_that_include_kube_render_with_set_fact_first() -> None:
    callers = _kube_apply_callers()
    print(f"include kube 的 apply.yml 的 task 檔：{len(callers)} 個")
    # 呼叫端是 0 個的話下面的迴圈不會跑，測試等於沒測
    assert callers
    for path in callers:
        text = path.read_text(encoding="utf-8")
        assert "ansible.builtin.set_fact" in text, rel(path)
        assert text.index("ansible.builtin.set_fact") < text.index(
            "ansible.builtin.include_role"
        ), rel(path)


def test_kube_has_no_templates_so_a_template_lookup_in_its_vars_cannot_pick_the_wrong_file() -> (
    None
):
    """kube 只收 render 好的字串；它自己不放模板，同名模板的陷阱就不會再出現。"""
    assert not (ROLES / "kube" / "templates").exists()
