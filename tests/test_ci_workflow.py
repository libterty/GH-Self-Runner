"""This repo's workflows and the templates for served repos: guardrails and test policy.

This repo is public and PRs from forks also trigger CI, so the runs-on of every job in
.github/workflows/
may only be the literal ubuntu-latest and can never reach the shared pool (D10);
no workflow may use pull_request_target or workflow_run.
CI runs everything in make check, including pytest and ruff format.

examples/consumer-workflows/ holds templates that are copied into served repos, and their jobs may
run on the shared pool:
no write permission, secret, reusable workflow, sudo or deploy
(docs/spec/ci-runner.md#what-the-workflow-tests-block).
Every rule has a counterexample using a fake workflow.
Deliberately not tested: which runner an expression actually evaluates to on GitHub (check
runner_name after switching), and commands hidden in the Makefile or
scripts/ (this test only looks at the literal content of workflows).
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import socket
import subprocess
import tempfile
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import ROOT, group_vars

WORKFLOWS = ROOT / ".github" / "workflows"
EXAMPLES = ROOT / "examples" / "consumer-workflows"
CI_YML = WORKFLOWS / "ci.yml"
GITHUB_HOSTED = "ubuntu-latest"
# Workflows that may use other GitHub-hosted labels: only these literals, never an expression, a
# scale set name or a self-hosted label (docs/spec/ci-runner.md#what-the-workflow-tests-block)
HOSTED_LABELS = {"compatibility.yml": {"ubuntu-latest", "ubuntu-24.04", "macos-latest"}}
COMPATIBILITY_YML = WORKFLOWS / "compatibility.yml"
CI_JOBS = {"changes", "test", "hygiene", "docs", "shell", "agent-config", "ansible", "go", "ci-ok"}
# Jobs with a path filter: the filter has the same name as the job (scripts/ci_ok.py relies on this
# mapping)
FILTERED_JOBS = {"docs", "shell", "agent-config", "ansible", "go"}
FORBIDDEN_TRIGGERS = {"pull_request_target", "workflow_run"}

# The templates use the validation repo as an example; a served repo replaces it with its own name
# after copying
EXAMPLE_REPO = "example-repo"
SWITCHED_RUNS_ON = (
    "${{ vars.CI_SELF_HOSTED != 'true' && 'ubuntu-latest' || "
    '(contains(fromJSON(\'["push","workflow_dispatch"]\'), github.event_name) && '
    f"'{EXAMPLE_REPO}-push' || '{EXAMPLE_REPO}-pr') }}}}"
)

SECRET_REF = re.compile(r"\bsecrets\s*[.\[)]", re.IGNORECASE)
SUDO = re.compile(r"\bsudo\b")
DEPLOY = re.compile(r"deploy-")


def _load(directory: Path) -> dict[str, dict]:
    files = sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")])
    return {p.name: yaml.safe_load(p.read_text(encoding="utf-8")) for p in files}


def load_workflows() -> dict[str, dict]:
    return _load(WORKFLOWS)


def load_examples() -> dict[str, dict]:
    return _load(EXAMPLES)


def load_ci() -> dict:
    return load_workflows()["ci.yml"]


def _on(workflow: dict) -> Any:
    """Triggers. PyYAML reads an unquoted `on` as the boolean True; the templates write "on" (to
    avoid yaml[truthy])."""
    return workflow.get("on", workflow.get(True))


def triggers(workflow: dict) -> set[str]:
    """Names of the trigger events; looks at both keys ("on" and True)."""
    on = _on(workflow)
    if isinstance(on, str):
        return {on}
    if isinstance(on, list | dict):
        return {str(event) for event in on}
    return set()


def may_be_self_hosted(job: dict) -> bool:
    """Allow list: only the literal ubuntu-latest counts as GitHub-hosted, and any other spelling is
    treated as possibly self-hosted."""
    return job.get("runs-on") != GITHUB_HOSTED


def make_recipe(target: str) -> str:
    """The whole recipe of a Makefile target (up to the next line that is not indented)."""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(rf"^{re.escape(target)}:.*?\n((?:\t.*\n|\n)*)", text, re.MULTILINE)
    assert match, f"the Makefile has no {target} target"
    return match.group(1)


# ---------------------------------------------------------------------------
# This repo's workflows: every job is GitHub-hosted, and no dangerous trigger is allowed
# ---------------------------------------------------------------------------


def github_hosted_violations(workflows: dict[str, dict]) -> list[str]:
    """Jobs whose runs-on is not an allowed GitHub-hosted literal (only ubuntu-latest, except the
    workflows in HOSTED_LABELS), including reusable workflows; returns "file:job"."""
    return [
        f"{name}:{job_name}"
        for name, workflow in workflows.items()
        for job_name, job in (workflow.get("jobs") or {}).items()
        if "uses" in job
        or not isinstance(job.get("runs-on"), str)
        or job["runs-on"] not in HOSTED_LABELS.get(name, {GITHUB_HOSTED})
    ]


def compatibility_violations(workflow: dict, text: str) -> list[str]:
    """compatibility.yml deploys on the runner itself: no secret, no write permission."""
    problems = []
    if SECRET_REF.search(text):
        problems.append("secret")
    levels = [workflow.get("permissions")] + [
        job.get("permissions") for job in (workflow.get("jobs") or {}).values()
    ]
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append("top-level permissions")
    for level in levels:
        if isinstance(level, str) or (
            isinstance(level, dict) and "write" in {str(v) for v in level.values()}
        ):
            problems.append("write permission")
    return problems


def forbidden_trigger_violations(workflows: dict[str, dict]) -> list[str]:
    return [
        f"{name}: {event}"
        for name, workflow in workflows.items()
        for event in sorted(triggers(workflow) & FORBIDDEN_TRIGGERS)
    ]


def test_every_job_of_this_repo_runs_on_the_literal_ubuntu_latest() -> None:
    workflows = load_workflows()
    jobs = [job for w in workflows.values() for job in (w.get("jobs") or {}).values()]
    problems = github_hosted_violations(workflows)
    print(f"scanned {len(workflows)} workflows, {len(jobs)} jobs, {len(problems)} violations")
    # An empty set looks the same as "all compliant": ci.yml and release.yml must be present
    assert set(workflows) == {"ci.yml", "release.yml", "compatibility.yml"}
    assert len(jobs) >= len(CI_JOBS) + 1
    assert problems == []


def test_no_workflow_mentions_the_switch_or_a_scale_set() -> None:
    """This repo's CI has no self-hosted switch; the templates' switch wording lives only in
    examples/."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert "CI_SELF_HOSTED" not in text, path.name
        assert "self-hosted" not in text.replace("# ", ""), path.name
        assert f"{EXAMPLE_REPO}-" not in text, path.name


def test_no_workflow_or_example_runs_on_pull_request_target_or_workflow_run() -> None:
    workflows = {**load_workflows(), **load_examples()}
    assert all(triggers(w) for w in workflows.values()), "a workflow's triggers cannot be read"
    assert forbidden_trigger_violations(workflows) == []


def test_ci_has_exactly_the_planned_jobs() -> None:
    assert set(load_ci()["jobs"]) == CI_JOBS


def test_ci_permissions_are_read_only_at_the_top() -> None:
    workflow = load_ci()
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        levels = (job.get("permissions") or {}).values()
        assert "write" not in [str(level) for level in levels], name


def test_ci_runs_everything_make_check_runs() -> None:
    """CI runs make check: every make check target is run by at least one job."""
    check_line = next(
        line
        for line in (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
        if line.startswith("check:")
    )
    targets = check_line.removeprefix("check:").split()
    runs = " ".join(
        str(step.get("run", ""))
        for job in load_ci()["jobs"].values()
        for step in job.get("steps") or []
    )
    missing = [t for t in targets if f"make {t}" not in runs]
    print(f"make check has {len(targets)} targets: {targets}")
    assert len(targets) >= 8
    assert missing == []


def test_the_test_job_always_runs_and_sets_up_uv() -> None:
    job = load_ci()["jobs"]["test"]
    assert job["if"] == DRAFT_GUARD, "test ignores the path filter and runs every time"
    runs = [step.get("run") for step in job["steps"]]
    assert "make test" in runs and "make format-check" in runs
    uses = [str(step.get("uses", "")) for step in job["steps"]]
    assert any(u.startswith("astral-sh/setup-uv@") for u in uses)


def test_make_test_runs_everything_and_check_includes_it() -> None:
    assert "pytest" in make_recipe("test")
    check_line = next(
        line
        for line in (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
        if line.startswith("check:")
    )
    assert {"test", "format-check"} <= set(check_line.split())


def test_go_job_runs_go_check_with_the_go_version_of_go_mod() -> None:
    workflow = load_ci()
    job = workflow["jobs"]["go"]
    assert job["timeout-minutes"] == 10
    assert job["needs"] == "changes"
    assert "needs.changes.outputs.go == 'true'" in job["if"]
    (setup,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/setup-go@")]
    assert setup["with"]["go-version-file"] == "ci-scheduler/go.mod"
    assert "make go-check" in [s.get("run") for s in job["steps"]]


DRAFT_GUARD = "(github.event_name != 'pull_request' || !github.event.pull_request.draft)"


def test_ready_for_review_triggers_ci() -> None:
    """On draft every job is skipped, so the moment it is marked ready it must trigger itself, with
    no extra push."""
    on = _on(load_ci())
    assert on["pull_request"]["types"] == ["opened", "synchronize", "reopened", "ready_for_review"]
    assert on["push"]["branches"] == ["main"]


def _has_top_level_or(expr: str) -> bool:
    """`a && b || c` is read as `(a && b) || c`: with a top-level ||, the draft check before it no
    longer blocks."""
    depth = 0
    for i, ch in enumerate(expr):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and expr.startswith("||", i):
            return True
    return False


def test_every_ci_job_skips_draft_pull_requests() -> None:
    """The draft check must come first and be joined to the other conditions with &&; joining
    with || or negating lets draft run anyway.

    ci-ok is always() followed by the draft check: without it, a draft would also produce a
    meaningless green check.
    """
    wrong = []
    for name, job in load_ci()["jobs"].items():
        cond = job.get("if", "")
        if name == "ci-ok":
            ok = cond == f"always() && {DRAFT_GUARD}"
        elif cond == DRAFT_GUARD:
            ok = True
        else:
            rest = cond.removeprefix(f"{DRAFT_GUARD} && ")
            ok = rest != cond and not _has_top_level_or(rest)
        if not ok:
            wrong.append(name)
    assert wrong == []


@pytest.mark.parametrize(
    "cond",
    [
        f"{DRAFT_GUARD} || needs.changes.outputs.go == 'true'",
        f"{DRAFT_GUARD} && a == 'x' || b == 'y'",
        f"!{DRAFT_GUARD}",
        "needs.changes.outputs.go == 'true'",
    ],
)
def test_draft_guard_check_rejects_conditions_that_let_drafts_run(cond: str) -> None:
    rest = cond.removeprefix(f"{DRAFT_GUARD} && ")
    assert cond != DRAFT_GUARD and (rest == cond or _has_top_level_or(rest))


def _filters() -> dict[str, list[str]]:
    (step,) = [
        s for s in load_ci()["jobs"]["changes"]["steps"] if "paths-filter" in str(s.get("uses"))
    ]
    return yaml.safe_load(step["with"]["filters"])


def test_every_filter_matches_a_job_and_covers_the_checks_themselves() -> None:
    filters = _filters()
    workflow = load_ci()
    assert set(filters) == FILTERED_JOBS
    assert _ci_ok_module().PATH_FILTERED == FILTERED_JOBS
    assert set(workflow["jobs"]["changes"]["outputs"]) == FILTERED_JOBS
    for name, paths in filters.items():
        # A PR that only changes how a check works must also run the changed check once
        assert ".github/workflows/ci.yml" in paths, name
        assert f"needs.changes.outputs.{name} == 'true'" in workflow["jobs"][name]["if"], name
    assert "ci-scheduler/**" in filters["go"]
    # ansible-lint also lints the templates and workflows: a PR that only changes them must run
    # ansible
    assert {".github/**/*.yml", "examples/**/*.yml"} <= set(filters["ansible"])


def test_ci_ok_waits_for_every_job_and_runs_the_allow_list() -> None:
    workflow = load_ci()
    job = workflow["jobs"]["ci-ok"]
    assert set(job["needs"]) == CI_JOBS - {"ci-ok"}
    (step,) = [s for s in job["steps"] if "run" in s]
    assert step["run"] == "python3 scripts/ci_ok.py"
    assert step["env"] == {
        "NEEDS_JSON": "${{ toJSON(needs) }}",
        "EVENT_NAME": "${{ github.event_name }}",
    }


def test_every_action_is_pinned_to_a_commit_sha() -> None:
    uses = [
        str(step["uses"])
        for workflow in {**load_workflows(), **load_examples()}.values()
        for job in (workflow.get("jobs") or {}).values()
        for step in job.get("steps") or []
        if "uses" in step
    ]
    print(f"checked {len(uses)} actions")
    assert len(uses) >= 10
    unpinned = [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}", u)]
    assert unpinned == []


RELEASE_YML = WORKFLOWS / "release.yml"
RELEASE_ENVIRONMENT = "release"
SKIP_ON_DRY_RUN = "${{ !inputs.dry_run }}"
# Commands that create a tag or a Release; a job running one must go through the environment
CREATING_COMMANDS = ("gh release create", "git tag", "git push")


def release_environment_violations(workflow: dict) -> list[str]:
    """A job that writes or creates a tag/Release must use the release environment and be skipped
    on a dry run; a job that runs on a dry run must not reference any environment (otherwise the
    dry run waits for approval)."""
    problems = []
    for name, job in (workflow.get("jobs") or {}).items():
        environment = job.get("environment")
        env_name = environment.get("name") if isinstance(environment, dict) else environment
        permissions = job.get("permissions") or {}
        levels = (
            [str(permissions)]
            if isinstance(permissions, str)
            else [str(level) for level in permissions.values()]
        )
        runs = "\n".join(str(step.get("run", "")) for step in job.get("steps") or [])
        publishes = any("write" in level for level in levels) or any(
            cmd in runs for cmd in CREATING_COMMANDS
        )
        skipped_on_dry_run = job.get("if") == SKIP_ON_DRY_RUN
        if publishes and env_name != RELEASE_ENVIRONMENT:
            problems.append(f"{name}: publishes without the {RELEASE_ENVIRONMENT} environment")
        if publishes and not skipped_on_dry_run:
            problems.append(f"{name}: publishes on a dry run")
        if environment is not None and not skipped_on_dry_run:
            problems.append(f"{name}: references an environment on the dry-run path")
    return problems


def test_release_tags_main_on_github_hosted() -> None:
    workflow = load_workflows()["release.yml"]
    assert triggers(workflow) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {"group": "release", "cancel-in-progress": False}
    jobs = workflow["jobs"]
    assert set(jobs) == {"check", "publish"}
    for job in jobs.values():
        assert job["runs-on"] == GITHUB_HOSTED
        (checkout,) = [
            s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        assert checkout["with"] == {"ref": "main", "fetch-depth": 0}
    assert jobs["check"]["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"] == {"contents": "write"}
    text = RELEASE_YML.read_text(encoding="utf-8")
    # Only the main branch is used: no mention of a dev branch (/dev/null does not count)
    assert not re.search(r"(?<!/)\bdev\b", text), "only the main branch is used"


def test_only_the_publish_job_goes_through_the_release_environment() -> None:
    workflow = load_workflows()["release.yml"]
    jobs = workflow["jobs"]
    assert jobs["publish"]["environment"] == RELEASE_ENVIRONMENT
    assert jobs["publish"]["if"] == SKIP_ON_DRY_RUN
    assert jobs["publish"]["needs"] == "check"
    assert "environment" not in jobs["check"]
    assert "if" not in jobs["check"]
    assert release_environment_violations(workflow) == []


def test_release_keeps_its_guards() -> None:
    jobs = load_workflows()["release.yml"]["jobs"]
    check = "\n".join(str(s.get("run", "")) for s in jobs["check"]["steps"])
    publish = "\n".join(str(s.get("run", "")) for s in jobs["publish"]["steps"])
    # expected_sha is compared, and an existing tag stops the run in both jobs
    assert "$EXPECTED" in check
    tag_check = 'git rev-parse -q --verify "refs/tags/$VERSION"'
    assert tag_check in check
    assert tag_check in publish
    # publish tags the SHA check resolved, never a branch name
    assert '--target "$SHA"' in publish
    (create,) = [s for s in jobs["publish"]["steps"] if "gh release create" in str(s.get("run"))]
    assert create["env"]["SHA"] == "${{ needs.check.outputs.sha }}"
    assert "gh release create" not in check
    assert jobs["check"]["outputs"] == {"sha": "${{ steps.target.outputs.sha }}"}


def test_release_rules_catch_write_all_on_the_dry_run_path() -> None:
    text = RELEASE_YML.read_text(encoding="utf-8")
    bad = text.replace(
        "    permissions:\n      contents: read\n    outputs:",
        "    permissions: write-all\n    outputs:",
        1,
    )
    assert bad != text
    problems = release_environment_violations(yaml.safe_load(bad))
    assert "check: publishes without the release environment" in problems


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("    environment: release\n", "publish: publishes without the release environment"),
        (f"    if: {SKIP_ON_DRY_RUN}\n", "publish: publishes on a dry run"),
    ],
    ids=["environment-removed", "dry-run-not-skipped"],
)
def test_release_rules_catch_a_missing_gate(change: str, reason: str) -> None:
    text = RELEASE_YML.read_text(encoding="utf-8")
    bad = text.replace(change, "", 1)
    assert bad != text
    assert reason in release_environment_violations(yaml.safe_load(bad))


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        (
            "    environment: ${{ inputs.dry_run && '' || 'release' }}\n",
            "publish: publishes without the release environment",
        ),
        ("    environment:\n      name: release\n", None),
    ],
    ids=["conditional-name", "mapping-form"],
)
def test_release_rules_read_the_environment_name(replacement: str, reason: str | None) -> None:
    text = RELEASE_YML.read_text(encoding="utf-8")
    bad = text.replace("    environment: release\n", replacement, 1)
    assert bad != text
    problems = release_environment_violations(yaml.safe_load(bad))
    assert (reason in problems) if reason else problems == []


def test_release_rules_catch_an_environment_or_a_tag_on_the_dry_run_path() -> None:
    text = RELEASE_YML.read_text(encoding="utf-8")
    with_env = text.replace(
        "  check:\n    runs-on: ubuntu-latest\n",
        "  check:\n    runs-on: ubuntu-latest\n    environment: release\n",
        1,
    )
    assert with_env != text
    assert "check: references an environment on the dry-run path" in (
        release_environment_violations(yaml.safe_load(with_env))
    )
    with_tag = text.replace(
        "      - name: Write the job summary\n",
        '      - run: git tag "$VERSION" && git push origin "$VERSION"\n'
        "      - name: Write the job summary\n",
        1,
    )
    assert with_tag != text
    problems = release_environment_violations(yaml.safe_load(with_tag))
    assert "check: publishes without the release environment" in problems
    assert "check: publishes on a dry run" in problems


# ---------------------------------------------------------------------------
# The ci-ok allow list (scripts/ci_ok.py)
# ---------------------------------------------------------------------------


def _ci_ok_module() -> Any:
    spec = importlib.util.spec_from_file_location("ci_ok", ROOT / "scripts" / "ci_ok.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _needs(**results: str) -> dict:
    needs: dict = {
        "changes": {"result": "success", "outputs": dict.fromkeys(FILTERED_JOBS, "true")},
        **{job: {"result": "success", "outputs": {}} for job in CI_JOBS - {"changes", "ci-ok"}},
    }
    for job, result in results.items():
        needs[job.replace("_", "-")]["result"] = result
    return needs


def test_ci_ok_passes_when_every_job_succeeded() -> None:
    assert _ci_ok_module().ci_ok(_needs(), "push") == []


def test_ci_ok_accepts_a_skip_only_when_the_pr_did_not_touch_the_paths() -> None:
    ci_ok = _ci_ok_module().ci_ok
    needs = _needs(go="skipped")
    needs["changes"]["outputs"]["go"] = "false"
    assert ci_ok(needs, "pull_request") == []
    # push does not look at the path filter: being skipped is wrong
    assert ci_ok(needs, "push") == ["go was skipped without a valid reason"]
    # The filter says there was a change, but it was skipped
    needs["changes"]["outputs"]["go"] = "true"
    assert ci_ok(needs, "pull_request") == ["go was skipped without a valid reason"]


@pytest.mark.parametrize("job", ["test", "hygiene"])
def test_ci_ok_never_accepts_a_skip_of_a_job_without_a_filter(job: str) -> None:
    needs = _needs(**{job: "skipped"})
    needs["changes"]["outputs"][job] = (
        "false"  # even if someone slips in an output with the same name, it does not count
    )
    assert _ci_ok_module().ci_ok(needs, "pull_request") == [
        f"{job} was skipped without a valid reason"
    ]


@pytest.mark.parametrize("result", ["failure", "cancelled", None])
def test_ci_ok_fails_on_anything_but_success_or_a_legal_skip(result: str | None) -> None:
    needs = _needs()
    needs["ansible"]["result"] = result
    assert _ci_ok_module().ci_ok(needs, "pull_request") == [f"ansible result is {result!r}"]


def test_ci_ok_fails_when_changes_failed_even_if_the_rest_skipped() -> None:
    needs = _needs(docs="skipped")
    needs["changes"]["result"] = "failure"
    needs["changes"]["outputs"]["docs"] = "false"
    problems = _ci_ok_module().ci_ok(needs, "pull_request")
    assert "changes did not succeed ('failure')" in problems
    assert "docs was skipped without a valid reason" in problems


@pytest.mark.parametrize("needs", [None, [], {}, "x"])
def test_ci_ok_fails_on_malformed_needs(needs: object) -> None:
    assert _ci_ok_module().ci_ok(needs, "push") != []


def test_ci_ok_script_exits_nonzero_on_failure(tmp_path: Path) -> None:
    import json
    import os
    import sys

    env = {**os.environ, "NEEDS_JSON": json.dumps(_needs(go="failure")), "EVENT_NAME": "push"}
    script = str(ROOT / "scripts" / "ci_ok.py")
    failed = subprocess.run([sys.executable, script], env=env, capture_output=True, text=True)
    assert failed.returncode == 1
    assert "go result is 'failure'" in failed.stdout
    env["NEEDS_JSON"] = json.dumps(_needs())
    passed = subprocess.run([sys.executable, script], env=env, capture_output=True, text=True)
    assert passed.returncode == 0, passed.stdout
    env["NEEDS_JSON"] = "not json"
    broken = subprocess.run([sys.executable, script], env=env, capture_output=True, text=True)
    assert broken.returncode == 1


# ---------------------------------------------------------------------------
# examples/consumer-workflows/: what jobs that may run on the shared pool must not do
# (docs/spec/ci-runner.md#what-the-workflow-tests-block). This is a guardrail against slips, not an
# isolation boundary:
# after a template is copied into a served repo, that repo needs its own tests.
# ---------------------------------------------------------------------------


def _grants_write(permissions: object) -> bool:
    """When unset (None), the repo default takes effect and may include write, so that counts
    too."""
    if permissions is None:
        return True
    if isinstance(permissions, str):
        return permissions != "read-all"
    if isinstance(permissions, dict):
        return any(str(level) == "write" for level in permissions.values())
    return True


def _runs_ansible_playbook_beyond_syntax_check(run: str) -> bool:
    joined = run.replace("\\\n", " ")
    return any(
        "ansible-playbook" in line and "--syntax-check" not in line for line in joined.splitlines()
    )


def self_hosted_violations(workflows: dict[str, dict]) -> list[str]:
    """A job that may run on self-hosted did something the spec forbids; returns "file:job:
    reason"."""
    problems: list[str] = []
    for name, workflow in workflows.items():
        # Workflow-level env and defaults also carry into every job
        outer = yaml.safe_dump({str(k): v for k, v in workflow.items() if k != "jobs"})
        for job_name, job in (workflow.get("jobs") or {}).items():
            if not may_be_self_hosted(job):
                continue
            where = f"{name}:{job_name}"
            permissions = (
                job["permissions"] if "permissions" in job else workflow.get("permissions")
            )
            if _grants_write(permissions):
                problems.append(f"{where}: effective permissions include write (or are unset)")
            if SECRET_REF.search(yaml.safe_dump(job) + outer):
                problems.append(f"{where}: references a secret")
            if "uses" in job:
                problems.append(f"{where}: calls a reusable workflow")
            # The shell of steps and defaults also executes: `shell: sudo bash {0}` is sudo as well
            shells = yaml.safe_dump([job.get("defaults"), workflow.get("defaults")])
            shells += yaml.safe_dump([step.get("shell") for step in job.get("steps") or []])
            if SUDO.search(shells):
                problems.append(f"{where}: sudo in shell or defaults")
            for step in job.get("steps") or []:
                run = str(step.get("run", ""))
                if SUDO.search(run):
                    problems.append(f"{where}: sudo in run")
                if DEPLOY.search(run):
                    problems.append(f"{where}: deploy- in run")
                if _runs_ansible_playbook_beyond_syntax_check(run):
                    problems.append(f"{where}: ansible-playbook without --syntax-check in run")
    return problems


def test_the_examples_keep_self_hosted_jobs_harmless() -> None:
    examples = load_examples()
    jobs = [job for w in examples.values() for job in (w.get("jobs") or {}).values()]
    risky = [job for job in jobs if may_be_self_hosted(job)]
    problems = self_hosted_violations(examples)
    print(
        f"scanned {len(examples)} templates, {len(jobs)} jobs, "
        f"{len(risky)} may run on self-hosted, {len(problems)} violations"
    )
    assert set(examples) == {"runner-selftest.yml"}
    assert len(risky) == 1
    assert problems == []


def test_the_probe_template_is_gone_and_the_readme_says_it_may_be_deleted() -> None:
    """Nothing dispatches ci-probe.yml since the probe was removed; the README tells served repos
    they may delete their copy (docs/prd/__ARCHIVED__/2026-12-21-remove-probe-dispatch.md, D7)."""
    assert not (EXAMPLES / "ci-probe.yml").exists()
    for name in ("README.md", "README.zh-TW.md"):
        readme = (EXAMPLES / name).read_text(encoding="utf-8")
        assert ".github/workflows/ci-probe.yml" in readme, name


def test_the_example_scale_sets_match_the_repo_of_the_example_inventory() -> None:
    """The scale set in the templates uses a placeholder repo: it has the same name as the repo list
    in the example host_vars, so copying both lines up."""
    example = yaml.safe_load(
        (ROOT / "inventories/local/host_vars/gh-self-runner-local.example.yml").read_text(
            encoding="utf-8"
        )
    )
    assert [repo["name"] for repo in example["github_runner_repos"]] == [EXAMPLE_REPO]
    readme = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    assert f"{EXAMPLE_REPO}-push" in readme and "<your repository name>-push" in readme


def test_the_switch_expression_parses_to_the_spec_text() -> None:
    """The runs-on example in both READMEs, a >- folded into two lines (ansible-lint's line
    length limit is 160), reads back as exactly the same line."""
    head, tail = SWITCHED_RUNS_ON.split(" || (", 1)
    block = f"    runs-on: >-\n      {head} ||\n      ({tail}\n"
    assert yaml.safe_load(f"x: >-\n  {head} ||\n  ({tail}\n")["x"] == SWITCHED_RUNS_ON
    for name in ("README.md", "README.zh-TW.md"):
        text = (EXAMPLES / name).read_text(encoding="utf-8")
        assert text.count(block) == 1, name
        snippet = text.split("```yaml\n", 1)[1].split("```", 1)[0]
        assert yaml.safe_load(snippet)["jobs"]["test"]["runs-on"] == SWITCHED_RUNS_ON, name


def test_runner_selftest_is_manual_only_and_runs_on_the_runner() -> None:
    workflow = load_examples()["runner-selftest.yml"]
    assert triggers(workflow) == {"workflow_dispatch"}
    assert workflow["permissions"] == {}
    (job,) = workflow["jobs"].values()
    assert job["runs-on"] == f"{EXAMPLE_REPO}-push"
    script = "\n".join(str(step.get("run", "")) for step in job["steps"])
    joined = script.replace("\\\n", " ")
    # The lines that actually run checks (excluding the function definition):
    # every item of docs/spec/ci-runner.md#isolation-self-test needs a line (a check command that
    # spans lines is joined before looking)
    checks = [
        line.strip()
        for line in joined.splitlines()
        if line.strip().startswith(("check ", "check_target_blocked "))
    ]
    print(f"the self-test has {len(checks)} check lines")
    for needle in (
        "id -u",
        "NoNewPrivs",
        "serviceaccount/token",
        "/var/run/docker.sock",
        "/dev/nvidia0",
        "k3s API",
        "kubernetes.default",
        "CoreDNS",
        "Loki",
        "6443",
        "host IP port 443",
        "/etc/resolv.conf",
        "same network",
        "DNS resolves api.github.com",
        "Can connect to api.github.com:443",
    ):
        assert any(needle in line for line in checks), needle
    # Mimir is not installed: do not check it
    assert "mimir" not in script.lower()
    # Every input is checked
    inputs = _on(workflow)["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"api_server", "coredns", "loki", "host_ip", "lan_host"}
    # The runner's nameserver is the same as group_vars: the self-test confirms /etc/resolv.conf has
    # only these addresses
    nameservers = group_vars("github_runner.yml")["github_runner_nameservers"]
    (env,) = [step["env"] for step in job["steps"] if "env" in step]
    assert env["EXPECTED_NAMESERVERS"].split() == nameservers
    # Print the number of checked items, and if any check fails the whole job fails
    assert "total" in script and "failed" in script
    assert "exit 1" in script


def _selftest_function(name: str) -> str:
    workflow = load_examples()["runner-selftest.yml"]
    (job,) = workflow["jobs"].values()
    (step,) = [step for step in job["steps"] if "run" in step]
    lines = step["run"].splitlines()
    start = lines.index(f"{name}() {{")
    end = lines.index("}", start)
    return "\n".join(lines[start : end + 1])


def _run_cannot_connect_unix(tmp_path: Path, target: Path, path_env: str) -> int:
    script = tmp_path / "f.sh"
    script.write_text(_selftest_function("cannot_connect_unix") + '\ncannot_connect_unix "$1"\n')
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(
        [bash, str(script), str(target)], env={"PATH": path_env}, capture_output=True, check=False
    ).returncode


def test_the_socket_check_passes_only_when_the_connection_is_refused(tmp_path: Path) -> None:
    """A socket nobody listens on is blocked (pass); one that accepts is not (fail).

    A check that cannot run, such as a missing python3, must fail instead of passing.
    """
    path = os.environ["PATH"]
    # A Unix socket path is limited to about 100 bytes, and tmp_path on macOS is longer
    with tempfile.TemporaryDirectory(prefix="sock", dir="/tmp") as short:
        sockets = Path(short)
        assert _run_cannot_connect_unix(tmp_path, sockets / "absent.sock", path) == 0
        refused = sockets / "refused.sock"
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(refused))
        s.close()
        assert _run_cannot_connect_unix(tmp_path, refused, path) == 0
        listening = sockets / "listening.sock"
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(listening))
            server.listen(1)
            assert _run_cannot_connect_unix(tmp_path, listening, path) != 0
        no_python = tmp_path / "bin"
        no_python.mkdir()
        assert _run_cannot_connect_unix(tmp_path, refused, str(no_python)) != 0


def test_the_selftest_script_passes_shellcheck(tmp_path: Path) -> None:
    """make shellcheck looks only at scripts/, .githooks/ and images/, so the bash in the templates
    is checked here."""
    workflow = load_examples()["runner-selftest.yml"]
    (job,) = workflow["jobs"].values()
    (step,) = [step for step in job["steps"] if "run" in step]
    assert step["shell"] == "bash"
    script = tmp_path / "selftest.sh"
    script.write_text("#!/usr/bin/env bash\n" + step["run"], encoding="utf-8")
    shellcheck = shutil.which("shellcheck")
    assert shellcheck, "no shellcheck (make check needs it too)"
    result = subprocess.run(
        [shellcheck, "--shell=bash", str(script)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Counterexamples: every rule catches a violation (using fake workflows built into the test)
# ---------------------------------------------------------------------------


def _fake(text: str) -> dict[str, dict]:
    return {"fake.yml": yaml.safe_load(textwrap.dedent(text))}


_SAFE_JOB = """
    on: pull_request
    permissions:
      contents: read
    jobs:
      lint:
        runs-on: RUNS_ON
        steps:
          - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
          - run: STEP
"""


def _job(runs_on: str = f"{EXAMPLE_REPO}-pr", step: str = "make shellcheck") -> str:
    return _SAFE_JOB.replace("RUNS_ON", runs_on).replace("STEP", step)


def test_a_harmless_self_hosted_job_passes() -> None:
    assert self_hosted_violations(_fake(_job())) == []
    assert self_hosted_violations(_fake(_job(step="make ansible-check"))) == []
    playbook = "ansible-playbook --syntax-check --inventory x.yml site.yml"
    assert self_hosted_violations(_fake(_job(step=playbook))) == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_job().replace("contents: read", "contents: write"), "permissions"),
        (
            _job().replace("permissions:\n      contents: read", "permissions: write-all"),
            "permissions",
        ),
        (_job().replace("    permissions:\n      contents: read\n", ""), "permissions"),
        (
            _job().replace(
                "        runs-on:",
                "        permissions:\n          pull-requests: write\n        runs-on:",
            ),
            "permissions",
        ),
        (_job(step="echo ${{ secrets.DEPLOY_KEY }}"), "secret"),
        (_job(step="echo \"${{ secrets['DEPLOY_KEY'] }}\""), "secret"),
        (_job(step="echo '${{ toJSON(secrets) }}'"), "secret"),
        (
            _job().replace("    jobs:", "    env:\n      KEY: ${{ secrets.KEY }}\n    jobs:"),
            "secret",
        ),
        (_job(step="sudo apt-get install -y jq"), "sudo"),
        (_job(step="make deploy-site ENV=local"), "deploy-"),
        (_job(step="ansible-playbook --inventory hosts.yml site.yml"), "ansible-playbook"),
    ],
    ids=[
        "job-write",
        "workflow-write-all",
        "no-permissions",
        "job-overrides-with-write",
        "secrets-dot",
        "secrets-bracket",
        "tojson-secrets",
        "workflow-env-secret",
        "sudo",
        "deploy",
        "ansible-playbook",
    ],
)
def test_each_rule_catches_its_violation(text: str, reason: str) -> None:
    problems = self_hosted_violations(_fake(text))
    assert any(reason in p for p in problems), problems


def test_a_reusable_workflow_is_caught() -> None:
    text = """
        on: pull_request
        permissions: {contents: read}
        jobs:
          call:
            uses: some-owner/some-repo/.github/workflows/x.yml@main
    """
    assert any("reusable" in p for p in self_hosted_violations(_fake(text)))
    # This repo's workflows must not use it either: a reusable workflow's runs-on is in another file
    assert github_hosted_violations(_fake(text)) == ["fake.yml:call"]


@pytest.mark.parametrize(
    "extra",
    [
        "        defaults:\n          run:\n            shell: sudo bash {0}\n",
        "        steps:\n          - shell: sudo bash {0}\n            run: make shellcheck\n",
    ],
    ids=["job-defaults", "step-shell"],
)
def test_sudo_hidden_in_a_shell_is_caught(extra: str) -> None:
    text = _job().replace(
        "        steps:\n", extra if "steps" in extra else extra + "        steps:\n"
    )
    problems = self_hosted_violations(_fake(text))
    assert any("shell" in p for p in problems), problems


@pytest.mark.parametrize(
    "runs_on",
    [
        "${{ vars.CI_SELF_HOSTED == 'true' && 'self-hosted' || 'ubuntu-latest' }}",
        "${{ matrix.os }}",
        f"{EXAMPLE_REPO}-pr",
        "[ubuntu-latest]",
        "ubuntu-24.04",
    ],
)
def test_anything_but_the_literal_ubuntu_latest_counts_as_self_hosted(runs_on: str) -> None:
    fake = _fake(_job(runs_on=runs_on, step="sudo true"))
    assert any("sudo" in p for p in self_hosted_violations(fake))
    assert github_hosted_violations(fake) == ["fake.yml:lint"]


def test_the_literal_ubuntu_latest_is_not_checked() -> None:
    text = _job(runs_on="ubuntu-latest", step="sudo make deploy-site ${{ secrets.X }}")
    fake = _fake(text.replace("contents: read", "contents: write"))
    assert self_hosted_violations(fake) == []
    assert github_hosted_violations(fake) == []


@pytest.mark.parametrize(
    "on",
    [
        "pull_request_target",
        "[push, pull_request_target]",
        "{pull_request_target: {branches: [main]}}",
        "{workflow_run: {workflows: [CI], types: [completed]}}",
    ],
)
def test_forbidden_triggers_are_caught(on: str) -> None:
    text = _job(runs_on="ubuntu-latest").replace("on: pull_request", f"on: {on}")
    assert forbidden_trigger_violations(_fake(text)), on


# ---------------------------------------------------------------------------
# compatibility.yml: deploy k3s and the observability stack on a fresh GitHub-hosted runner
# (docs/spec/k3s-host.md#compatibility-workflow)
# ---------------------------------------------------------------------------

COMPAT_PATHS = [
    "roles/**",
    "group_vars/**",
    "inventories/**",
    "images/**",
    "ci-scheduler/**",
    "scripts/**",
    "*.yml",
    "Makefile",
    "ansible.cfg",
    ".github/workflows/compatibility.yml",
]


def load_compatibility() -> dict:
    return load_workflows()["compatibility.yml"]


def _compat_step_runs(job: str) -> str:
    return "\n".join(
        str(s.get("run", "")) for s in load_compatibility()["jobs"][job].get("steps") or []
    )


def test_compatibility_has_a_linux_and_a_macos_job_with_their_limits() -> None:
    jobs = load_compatibility()["jobs"]
    assert set(jobs) == {"linux", "macos"}
    assert jobs["linux"]["runs-on"] == "ubuntu-24.04"
    assert jobs["linux"]["timeout-minutes"] == 60
    assert jobs["macos"]["runs-on"] == "macos-latest"
    assert jobs["macos"]["timeout-minutes"] == 30


def test_compatibility_triggers_paths_and_concurrency() -> None:
    workflow = load_compatibility()
    on = _on(workflow)
    assert set(on) == {"pull_request", "push", "workflow_dispatch"}
    assert on["pull_request"]["types"] == ["opened", "synchronize", "reopened", "ready_for_review"]
    assert on["pull_request"]["paths"] == COMPAT_PATHS
    assert on["push"] == {"branches": ["main"], "paths": COMPAT_PATHS}
    assert workflow["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": True,
    }
    for name, job in workflow["jobs"].items():
        assert job["if"] == DRAFT_GUARD, name


def test_compatibility_uses_no_secret_and_reads_only() -> None:
    text = COMPATIBILITY_YML.read_text(encoding="utf-8")
    assert compatibility_violations(load_compatibility(), text) == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("run: make deploy-bundle", "secret"),
        ("contents: read", "write permission"),
    ],
)
def test_compatibility_rules_catch_a_secret_or_a_write_permission(change: str, reason: str) -> None:
    text = COMPATIBILITY_YML.read_text(encoding="utf-8")
    if reason == "secret":
        bad = text.replace(change, change + " TOKEN=${{ secrets.X }}", 1)
    else:
        bad = text.replace(change, "contents: write", 1)
    assert bad != text
    assert reason in compatibility_violations(yaml.safe_load(bad), bad)


@pytest.mark.parametrize(
    ("name", "runs_on"),
    [
        ("compatibility.yml", "${{ matrix.os }}"),
        ("compatibility.yml", f"{EXAMPLE_REPO}-push"),
        ("compatibility.yml", "self-hosted"),
        ("compatibility.yml", "windows-latest"),
        ("ci.yml", "ubuntu-24.04"),
        ("release.yml", "macos-latest"),
    ],
)
def test_only_the_listed_hosted_labels_are_allowed_per_workflow(name: str, runs_on: str) -> None:
    fake = {name: yaml.safe_load(textwrap.dedent(_job(runs_on=runs_on)))}
    assert github_hosted_violations(fake) == [f"{name}:lint"]


def test_the_linux_job_deploys_twice_checks_qos_and_dry_runs_the_pool() -> None:
    runs = _compat_step_runs("linux")
    order = [
        "rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /opt/hostedtoolcache/CodeQL",
        "GITHUB_STEP_SUMMARY",
        "cp inventories/ci/hosts.example.yml inventories/ci/hosts.yml",
        "make deploy-bundle",
        "make deploy-k3s ENV=ci",
        "make deploy-observability ENV=ci",
        "changed=0",
        "qosClass",
        "make deploy-runner-check ENV=ci",
    ]
    positions = [runs.find(s) for s in order]
    assert -1 not in positions, dict(zip(order, positions, strict=True))
    assert positions == sorted(positions)
    assert runs.count("make deploy-k3s ENV=ci") == 2
    assert runs.count("make deploy-observability ENV=ci") == 2
    assert "/sys/module/apparmor/parameters/enabled" in runs


def test_the_macos_job_runs_the_tests_like_a_mac_without_docker() -> None:
    steps = load_compatibility()["jobs"]["macos"]["steps"]
    (test,) = [s for s in steps if "make test" in str(s.get("run", ""))]
    assert test["env"] == {"CI": ""}
    assert test["run"] == "make test"
    # pyproject.toml's addopts has -ra, so pytest lists every skipped test and its reason
    import tomllib

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "-ra" in pyproject["tool"]["pytest"]["ini_options"]["addopts"]
    assert "make ansible-check" in _compat_step_runs("macos")
