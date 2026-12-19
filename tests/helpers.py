"""測試共用工具：repo 路徑、讀 YAML、走訪 playbook 的 task、render 模板與求值條件式。"""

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

# 不是這些 key 的就是 module 名稱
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
    }


def environments() -> list[str]:
    """inventories/ 底下有哪些環境。"""
    return sorted(p.name for p in INVENTORIES.iterdir() if p.is_dir())


def flatten(tasks: list[Task] | None) -> Iterator[Task]:
    """把 block、rescue、always 攤平，只回傳真正的 task。"""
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
    raise AssertionError(f"找不到 module：{task}")


def playbook_plays(path: Path) -> list[dict[str, Any]]:
    plays = load_yaml(path)
    assert isinstance(plays, list), path
    return plays


def play_tasks(play: dict[str, Any]) -> list[Task]:
    """一個 play 的 pre_tasks、tasks、post_tasks（攤平）。"""
    found: list[Task] = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        found.extend(flatten(play.get(section)))
    return found


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)


# ---------------------------------------------------------------------------
# role 與 playbook 的走訪、模板 render、條件式求值
# ---------------------------------------------------------------------------


def playbook_files() -> list[Path]:
    """repo 根目錄現有的 playbook：site.yml、deploy_*.yml、bundle.yml（還沒搬進來的不存在）。"""
    return sorted([*ROOT.glob("site.yml"), *ROOT.glob("deploy_*.yml"), *ROOT.glob("bundle.yml")])


def task_files() -> list[Path]:
    """roles 底下所有放 task 的 YAML（tasks、handlers）；files/ 不算。"""
    return sorted([*ROLES.glob("*/tasks/*.yml"), *ROLES.glob("*/handlers/*.yml")])


def tasks_in(path: Path) -> list[Task]:
    loaded = load_yaml(path)
    assert isinstance(loaded, list), path
    return list(flatten(loaded))


def playbook_tasks(path: Path) -> list[Task]:
    """playbook 裡所有 play 的 pre_tasks、tasks、post_tasks（攤平）。"""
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
    """roles/<名稱>/... 的名稱；不在 roles 底下就丟錯。"""
    return path.relative_to(ROLES).parts[0]


def rel(path: Path) -> str:
    """相對於 repo 根目錄的路徑，roles/<名稱>/tasks/x.yml 去掉 roles/ 前綴。"""
    return str(path.relative_to(ROOT)).removeprefix("roles/")


def include_role_args(task: Task) -> dict[str, Any] | None:
    """include_role 或 import_role 的參數；不是的話回傳 None。"""
    for key in ("ansible.builtin.include_role", "ansible.builtin.import_role"):
        if key in task:
            args = task[key]
            assert isinstance(args, dict), task
            return args
    return None


def dump(task: Task) -> str:
    """task 轉成一整串文字，用來找關鍵字。"""
    return json.dumps(task, ensure_ascii=False, default=str)


def argv_text(task: Task) -> str:
    """command 類 task 實際會執行的字串（argv 接起來，或 cmd、shell 的字串）。"""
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
    """Ansible 的 version test 的簡化版：只比數字，夠測 x.y.z 的大小。"""
    a, b = _version_key(left), _version_key(right)
    return {"<": a < b, "<=": a <= b, "==": a == b, ">=": a >= b, ">": a > b}[operator]


def _flatten(value: Any) -> list[Any]:
    """Ansible 的 flatten：巢狀的 list 攤平成一層。"""
    return [
        leaf
        for item in value
        for leaf in (_flatten(item) if isinstance(item, list | tuple) else [item])
    ]


def jinja_env() -> jinja2.Environment:
    """加上模板與條件式用到的 Ansible filter 與 test（行為只求跟 Ansible 在這些用法上一致）。"""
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
    """跟 Ansible 的 template 模組與 lookup 一樣開 trim_blocks（區塊標籤後的換行會被吃掉）。

    沒開的話，`{{ x }}{% for %}` 這類寫法在測試裡多一個換行、看起來是合法 YAML，
    到 Ansible 裡兩行接成一行就壞了（Loki 的 values 實際遇到過）。
    """
    source = (ROLES / role / "templates" / template).read_text(encoding="utf-8")
    env = jinja_env()
    env.trim_blocks = True
    return env.from_string(source).render(**variables)


def render_docs(role: str, template: str, **variables: Any) -> list[dict[str, Any]]:
    rendered = render_template(role, template, **variables)
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def when_holds(task: Task, **variables: Any) -> bool:
    """把 task 的 when 當運算式實際評估（沒有 when 就是無條件執行）。"""
    when = task.get("when")
    if when is None:
        return True
    expression = when if isinstance(when, str) else " and ".join(f"({w})" for w in when)
    return bool(jinja_env().compile_expression(expression)(**variables))


# kubectl 的寫入動詞，以及帶值的旗標（旗標後面那個字是值，不是子命令）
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
    """kubectl 的子命令（跳過旗標與旗標的值）；沒有 kubectl 或只是註解時回傳 None。"""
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
