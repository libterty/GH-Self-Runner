"""The vars of include_role must not hold lookup('template'): lazy evaluation goes looking for the
template in the included role.

This really happened: a role wrote, in the vars of include_role (kube's apply.yml),
lookup('ansible.builtin.template', 'namespace.yaml.j2'); on the real render it first looks in the
included role's
templates/, which happened to have a template of the same name, and applied another namespace's
manifest.
The correct way: first render the template into a variable with set_fact in your own role, then pass
the variable to include_role.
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
    """Task files that include kube's apply.yml (detect.yml takes no manifest and does not
    count)."""
    callers = set()
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        for task in tasks_in(path):
            args = include_role_args(task)
            if args and args["name"] == "kube" and args.get("tasks_from") == "apply.yml":
                callers.add(path)
    return sorted(callers)


def test_there_are_role_includes_to_check() -> None:
    names = {t[next(k for k in t if k in INCLUDE_MODULES)]["name"] for _, t in _role_includes()}
    print(f"included roles: {sorted(names)}")
    assert {"kube", "k3s", "helm"} <= names


def test_no_include_role_passes_a_template_lookup_in_its_vars() -> None:
    offenders = []
    for path, task in _role_includes():
        text = dump(task.get("vars", {}))
        if re.search(r"lookup\(", text) and "template" in text:
            offenders.append(f"{rel(path)}: {task['name']}")
        # Also do not allow hiding the whole template lookup in include_role's own parameters
        args = dump(task[module_of(task)])
        assert not (re.search(r"lookup\(", args) and "template" in args), task["name"]
    assert offenders == []


def test_the_manifest_tasks_that_include_kube_render_with_set_fact_first() -> None:
    callers = _kube_apply_callers()
    print(f"task files that include kube's apply.yml: {len(callers)}")
    # With 0 callers the loop below does not run and the test tests nothing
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
    """kube takes only rendered strings; it holds no templates itself, so the trap of a same-named
    template cannot come back."""
    assert not (ROLES / "kube" / "templates").exists()
