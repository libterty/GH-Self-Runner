"""Shared test helpers: repo paths, YAML loading, playbook task walking, template rendering,
condition evaluation."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
INVENTORIES = ROOT / "inventories"
GROUP_VARS = ROOT / "group_vars" / "all"
ROLES = ROOT / "roles"

Task = dict[str, Any]

# Any key that is not one of these is the module name
_TASK_KEYWORDS = frozenset(
    {
        "name",
        "when",
        "register",
        "loop",
        "loop_control",
        "vars",
        "tags",
        "become",
        "no_log",
        "changed_when",
        "failed_when",
        "environment",
        "retries",
        "delay",
        "until",
        "async",
        "poll",
        "notify",
        "args",
        "delegate_to",
        "run_once",
        "ignore_errors",
        "check_mode",
        "block",
        "rescue",
        "always",
    }
)


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def group_vars(name: str) -> dict[str, Any]:
    loaded = load_yaml(GROUP_VARS / name)
    assert isinstance(loaded, dict), name
    return loaded


def pool_vars() -> dict[str, Any]:
    """github_runner.yml plus the repo list of the tracked example host_vars.

    The group_vars default is empty on purpose: the served repos are private
    and live in the untracked host vars.
    """
    example = load_yaml(INVENTORIES / "local" / "host_vars" / "gh-self-runner-local.example.yml")
    assert isinstance(example, dict)
    return {
        **group_vars("github_runner.yml"),
        "github_runner_repos": example["github_runner_repos"],
        # Set by apparmor_check.yml from the host, never an inventory value: "" renders no profile
        "github_runner_apparmor_profile": "",
    }


def environments() -> list[str]:
    """The environments tracked by git: every directory inventories/<env>/ with a tracked file.

    A tracked directory without group_vars/<env>.yml is still returned, so the tests that check
    each environment fail on it instead of skipping it. An administrator's untracked
    inventories/<env>/ is not returned.
    """
    result = git("ls-files", "inventories")
    assert result.returncode == 0, result.stderr
    found = sorted({p.split("/")[1] for p in result.stdout.split() if p.count("/") >= 2})
    assert found, "git tracks no environment under inventories/"
    return found


def flatten(tasks: list[Task] | None) -> Iterator[Task]:
    """Flatten block, rescue and always so only real tasks are returned."""
    for task in tasks or []:
        if "block" in task:
            for key in ("block", "rescue", "always"):
                yield from flatten(task.get(key))
        else:
            yield task


def module_of(task: Task) -> str:
    for key in task:
        if key not in _TASK_KEYWORDS:
            return str(key)
    raise AssertionError(f"no module found: {task}")


def playbook_plays(path: Path) -> list[dict[str, Any]]:
    plays = load_yaml(path)
    assert isinstance(plays, list), path
    return plays


def play_tasks(play: dict[str, Any]) -> list[Task]:
    """A play's pre_tasks, tasks and post_tasks (flattened)."""
    found: list[Task] = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        found.extend(flatten(play.get(section)))
    return found


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)


# ---------------------------------------------------------------------------
# Walking roles and playbooks, rendering templates, evaluating conditions
# ---------------------------------------------------------------------------


def playbook_files() -> list[Path]:
    """Playbooks at the repo root: site.yml, deploy_*.yml, bundle.yml (missing ones are skipped)."""
    return sorted([*ROOT.glob("site.yml"), *ROOT.glob("deploy_*.yml"), *ROOT.glob("bundle.yml")])


def task_files() -> list[Path]:
    """Every YAML file under roles that holds tasks (tasks, handlers); files/ is not included."""
    return sorted([*ROLES.glob("*/tasks/*.yml"), *ROLES.glob("*/handlers/*.yml")])


def tasks_in(path: Path) -> list[Task]:
    loaded = load_yaml(path)
    assert isinstance(loaded, list), path
    return list(flatten(loaded))


def playbook_tasks(path: Path) -> list[Task]:
    """All pre_tasks, tasks and post_tasks of every play in a playbook (flattened)."""
    found: list[Task] = []
    for play in playbook_plays(path):
        found.extend(play_tasks(play))
    return found


def all_tasks() -> list[tuple[Path, Task]]:
    pairs: list[tuple[Path, Task]] = []
    for path in task_files():
        pairs.extend((path, task) for task in tasks_in(path))
    for path in playbook_files():
        pairs.extend((path, task) for task in playbook_tasks(path))
    return pairs


def role_name(path: Path) -> str:
    """The <name> in roles/<name>/...; raises if the path is not under roles."""
    return path.relative_to(ROLES).parts[0]


def rel(path: Path) -> str:
    """Path relative to the repo root: roles/<name>/tasks/x.yml with the roles/ prefix stripped."""
    return str(path.relative_to(ROOT)).removeprefix("roles/")


def include_role_args(task: Task) -> dict[str, Any] | None:
    """The arguments of include_role or import_role; None if the task is neither."""
    for key in ("ansible.builtin.include_role", "ansible.builtin.import_role"):
        if key in task:
            args = task[key]
            assert isinstance(args, dict), task
            return args
    return None


def dump(task: Task) -> str:
    """The task flattened into one string, for keyword search."""
    return json.dumps(task, ensure_ascii=False, default=str)


def argv_text(task: Task) -> str:
    """The string a command-type task actually runs (argv joined, or the cmd or shell string)."""
    args = task[module_of(task)]
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        if "argv" in args:
            return " ".join(str(a) for a in args["argv"])
        if "cmd" in args:
            return str(args["cmd"])
    return ""


def _version_key(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text))


def _version_test(left: str, right: str, operator: str = "==") -> bool:
    """A simplified Ansible version test: compares numbers only, enough for x.y.z ordering."""
    a, b = _version_key(left), _version_key(right)
    return {"<": a < b, "<=": a <= b, "==": a == b, ">=": a >= b, ">": a > b}[operator]


def _flatten(value: Any) -> list[Any]:
    """Ansible's flatten: a nested list becomes a single level."""
    return [
        leaf
        for item in value
        for leaf in (_flatten(item) if isinstance(item, list | tuple) else [item])
    ]


def jinja_env() -> jinja2.Environment:
    """Add the Ansible filters and tests that templates and conditions use (they only need to agree
    with Ansible for these usages)."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["to_json"] = json.dumps
    env.filters["from_json"] = json.loads
    env.filters["from_yaml"] = yaml.safe_load
    env.filters["flatten"] = _flatten
    env.filters["bool"] = lambda value: str(value).lower() in {"true", "yes", "1"}
    env.filters["quote"] = shlex.quote
    env.filters["combine"] = lambda base, *others: {
        **base,
        **{k: v for other in others for k, v in other.items()},
    }
    env.filters["hash"] = lambda value, hashtype="sha1": hashlib.new(
        hashtype, str(value).encode()
    ).hexdigest()
    env.filters["b64decode"] = lambda value: base64.b64decode(value).decode()
    env.filters["regex_replace"] = lambda value, pattern, repl="": re.sub(pattern, repl, str(value))
    env.filters["regex_search"] = lambda value, pattern: (
        m.group(0) if (m := re.search(pattern, str(value))) else ""
    )
    env.tests["match"] = lambda value, pattern: re.match(pattern, str(value)) is not None
    env.tests["search"] = lambda value, pattern, multiline=False: (
        re.search(pattern, str(value), re.MULTILINE if multiline else 0) is not None
    )
    env.tests["version"] = _version_test
    return env


def render_string(source: str, **variables: Any) -> str:
    return jinja_env().from_string(source).render(**variables)


def render_template(role: str, template: str, **variables: Any) -> str:
    """Enable trim_blocks the way Ansible's template module and lookup do (the newline after a block
    tag is eaten).

    Without it, `{{ x }}{% for %}` produces an extra newline in tests that still looks like valid
    YAML, but in Ansible the two lines join into one and break (this happened with Loki values).
    """
    source = (ROLES / role / "templates" / template).read_text(encoding="utf-8")
    env = jinja_env()
    env.trim_blocks = True
    return env.from_string(source).render(**variables)


def render_docs(role: str, template: str, **variables: Any) -> list[dict[str, Any]]:
    rendered = render_template(role, template, **variables)
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def when_holds(task: Task, **variables: Any) -> bool:
    """Evaluate a task's when as an expression (no when means it always runs)."""
    when = task.get("when")
    if when is None:
        return True
    expression = when if isinstance(when, str) else " and ".join(f"({w})" for w in when)
    return bool(jinja_env().compile_expression(expression)(**variables))


# kubectl write verbs, and flags that take a value (the word after such a flag is its value, not a
# subcommand)
WRITE_VERBS = frozenset(
    {
        "apply",
        "replace",
        "patch",
        "edit",
        "delete",
        "label",
        "annotate",
        "set",
        "scale",
        "cordon",
        "drain",
        "taint",
    }
)
VALUE_FLAGS = frozenset({"--namespace", "-n", "--context", "--kubeconfig", "--server", "--user"})


def kubectl_verb(text: str) -> str | None:
    """The kubectl subcommand (skipping flags and their values); None if there is no kubectl or it
    is only a comment."""
    tokens = text.split("#")[0].split()
    if "kubectl" not in tokens:
        return None
    rest = tokens[tokens.index("kubectl") + 1 :]
    i = 0
    while i < len(rest):
        if rest[i].startswith("-"):
            i += 2 if rest[i] in VALUE_FLAGS else 1
            continue
        return rest[i]
    return None
