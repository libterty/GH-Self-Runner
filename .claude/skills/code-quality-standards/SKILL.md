---
name: code-quality-standards
description: >-
  Apply when writing or reviewing Python code and tests: type annotations and
  `Any`, error handling, comments and docstrings, side effects that must not
  happen at import, how dependencies are declared in `pyproject.toml`, whether a
  test should be written, how timestamps are formatted and generated, which
  layer to mock, how test doubles simulate errors, where tests that need a real
  database go, how to use ruff, whether to add a coverage threshold, and how to
  investigate a red `make check` or CI run. Always use it when the user says
  "should I write this test", "clean up useless tests", "coverage is too low",
  "green locally but red in CI", "quality gate", "add a dependency", "importing
  it connects to the database", "time format" or "the timezone is off by a few
  hours". Not for how to write logs.
---
# Code quality and tests

This skill covers types, error handling, comments, and whether a test should be written.

The rule values that actually apply (line length, which ruff rules are on, pytest options) are always read directly from `[tool.ruff]` and `[tool.pytest.ini_options]` in `pyproject.toml`. There is no mypy or coverage configuration today, so there is no type checking and no coverage threshold; if they are added later, their configuration also goes only into `pyproject.toml`. Do not copy the configuration into a doc or skill: the copy drifts, and readers think they know the rules until CI goes red.

## Quality gate

Run every command at the repository root.

| Command | What it does |
|---|---|
| `make format` | ruff fixes formatting and the lint issues it can fix by itself |
| `make test` | Runs pytest, without measuring coverage |
| `make check` | The full gate before merging; the `check` target in the `Makefile` lists what it runs |

What each item really runs is in the `Makefile`. Run `make check` before you push.

These habits make it green locally and red in CI:

- **Formatting only the files you changed.** format-check checks the whole set of directories listed in the `Makefile`, not only your files. When `would be reformatted` lists a file you think is not yours, first check with `git log --oneline origin/main..HEAD -- <file>` whether this branch brought it in; do not skip it as a pre-existing problem.
- **Running only `make test`.** `make check` also runs lint, shell and docs checks, so a green `make test` does not mean `make check` passes.
- **Piping a check and then chaining `&&`.** The exit code becomes that of the last command in the pipe, so a failed check carries on; see `.rulesync/rules/working-agreements.md#running-commands`. The `Makefile` already sets `pipefail`; this rule is about commands typed directly in a shell.

**CI is red on a test you did not touch but green locally**: first compare the package versions installed in the CI log with `uv.lock`. When CI does not install from the lock file (for example `uv pip install -e .` instead of `uv sync --locked`), `pyproject.toml` only sets lower bounds, CI gets whatever is newest on PyPI, and every pull request goes red together when upstream releases a new version. Reproduce it in a separate venv with the CI version; do not touch the project's `.venv`. If a test hard-codes the behavior of an old package version (common with fake or mock packages), fix the test instead of rushing to pin the version.

## Coverage threshold

**There is no coverage threshold today.** `pyproject.toml` has no `[tool.coverage.*]` settings, pytest-cov is not a dependency, and neither `make test` nor `make check` measures coverage. Whether a test is written is decided item by item in [Tests: whether to write one](#tests-whether-to-write-one), not by a coverage number.

If a threshold is added later, follow these rules:

- The threshold goes in `[tool.coverage.report] fail_under` in `pyproject.toml`; generated code is excluded with `omit` in `[tool.coverage.run]`.
- Put the run with `--cov` in its own make target, then decide whether it goes into `make check`. Do not put it in pytest's `addopts`: then running a single test file is judged against the full threshold and fails for reasons unrelated to what is being tested.
- Decide first whether to measure branches or statements (`[tool.coverage.run] branch`). The two numbers are not comparable; switching means deriving the threshold again.
- The first threshold is the measured value, not the hoped-for value. A threshold above reality turns every pull request red on day one, and then someone deletes it.
- **After that it only goes up.** It goes up by testing untested code, not by moving the line. Lowering the threshold to make tests pass violates this rule, even if the new value is still above some earlier value.
- If everything still uncovered is code with no callers, that is the ceiling. Going higher is a decision about keeping that code, not a matter of writing tests.

When you add deployable code (a new service, a new worker entry point), add its tests in the same change.

## Type annotations

- Annotate every function's parameters and return value. Use Python 3.12 syntax: `list[str]`, `dict[str, int]`, `X | None`, not `typing.List` or `Optional`.
- Every `# type: ignore` carries an error code and a reason: `# type: ignore[attr-defined]  # the package has no type stubs`.
- **A subclass must not weaken a field type of its parent.** If it needs to be wider, widen it in the parent. A `# type: ignore[assignment]` on a subclass override admits breaking this rule.

### `Any`

`Any` turns type checking off for that value. Aim for zero `Any`; every one needs a comment next to it saying why no concrete type is possible.

Acceptable:

```python
# JSONB column: every record has different contents, so there is no fixed schema
payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
```

When a third-party package has no types, use `cast()` or a `# type: ignore` with an error code, and give the reason.

Otherwise find the real type:

| Situation | Use instead |
|---|---|
| The parameter is really an ORM model | That model class; put it under `if TYPE_CHECKING:` if it would be a circular import |
| The return value has a fixed shape | `TypedDict`, `dataclass` or a Pydantic model |
| It can be one of a few types | `A \| B`, or a `Protocol` describing the shared interface |
| Generic container | `TypeVar`, or Python 3.12's `class Repo[T]:` syntax |
| Arbitrary JSON | `dict[str, Any]`, with a comment |

```python
# Bad: the function reads .status, so the parameter is not "anything"; the return shape is fixed too
def handle_existing(order: Any) -> dict[str, Any]: ...
```

```python
# Good
from __future__ import annotations
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from <package>.models.order import Order

class HandleResult(TypedDict):
    status: str
    order_id: str

def handle_existing(order: Order) -> HandleResult: ...
```

Self-check before committing: `grep -rn ": Any" src/ | grep -v "dict\[str, Any\]"`.

## Error handling

- Catch only the exception types you expect and will handle. No bare `except:`, and no `except Exception: pass`.
- When converting an exception, use `raise NewError(...) from e` to keep the original traceback.
- Add a custom exception class only when someone will branch on its type. Do not build a "raise and translate" layer just to make the structure look complete; the threshold is in [Build only what the current requirement needs (YAGNI)](../software-engineering-principles/SKILL.md#build-only-what-the-current-requirement-needs-yagni).
- Errors returned to clients carry no stack trace, SQL or internal path; the details stay in internal logs (see `security-hints`).

```python
# Route layer: map domain exceptions to HTTP status codes
try:
    order = await service.get_order(order_id)
except OrderNotFoundError:
    raise HTTPException(status_code=404) from None
except DatabaseError:
    logger.exception("order_lookup_failed", order_id=order_id)
    raise HTTPException(status_code=500) from None
```

## Comments and docstrings

- Comments say why, not what the code already says.
- Public functions and classes have a docstring: what it does, parameters, return value and which exceptions it raises. When the signature changes, change the docstring with it, and keep parameter names matching.
- Do not leave commented-out code; git has the history.

```python
def apply_discount(price: Decimal, rate: Decimal) -> Decimal:
    """Return the price after the discount.

    Args:
        price: The original price; must not be negative.
        rate: The discount rate; 0.1 means 10% off.

    Raises:
        ValueError: price is negative, or rate is not between 0 and 1.
    """
```

## No side effects at import

Module-level code (code that runs at import) must not:

- call external APIs or cloud services, or read secrets
- create a database engine or connection pool
- read or write `os.environ`
- configure loggers
- start threads or background jobs

All of these go into an explicit initialization function called from the entry point: `main()` of a CLI or worker, the app factory of a web service, or the first line of a serverless handler (with a flag so it runs only once).

Side effects at import tie "loading the code" to "starting the program": a test connects to the database as soon as it imports; configuration freezes at import, so a test that changes environment variables is too late; import order becomes an unwritten dependency.

The test: in an environment with no network, no database and no credentials, `python -c "import <package>.<entry module>"` succeeds without sending any request, connecting to a database or printing logs. This only holds once the project is made installable as described in the comment in `[tool.uv]` of `pyproject.toml`; the template has `package = false`, and until then you only get `ModuleNotFoundError`.

## Timestamps

Applies to every timestamp written into an API response, export file, report or human-read log field.

- **Use RFC 3339 (a subset of ISO 8601) and always include the zone offset**: `2025-12-19T18:00:06+08:00` or `2025-12-19T10:00:06Z`. Not `2025-12-19T18:00:06` (no zone, the reader has to guess) and not `+0800` (ISO 8601 basic format allows it, RFC 3339 does not, and some parsers reject it).
- **Pick one convention per project**: all UTC (`Z`), or all one local zone offset. Record the choice in `docs/spec/` and do not mix them in one API; mixed fields show the same instant hours apart and break frontend comparison and sorting.
- Use the same fractional-second precision everywhere (for example, always whole seconds); do not let some fields carry milliseconds and others not.
- In Python, always create timezone-aware datetimes: `datetime.now(UTC)`, or `datetime.now(ZoneInfo("Asia/Taipei"))` for the business timezone, and serialize with `.isoformat(timespec="seconds")`. UTC prints as `+00:00`, not `Z`; they mean the same, but if the project chose `Z`, convert in the serialization layer so the two spellings never coexist. In Go, format with `time.RFC3339`.
- Do not use `datetime.now()` (naive) or `datetime.utcnow()` (deprecated since Python 3.12, also naive). Comparing a naive datetime with an aware one raises `TypeError`, and `isoformat()` prints no offset.
- **Convert to the business timezone before grouping by date.** Do not use `created_at::date`: it cuts days in the connection's timezone (usually UTC), so rows from before 08:00 Taiwan time land on the previous day. For a PostgreSQL `timestamptz` column, write `(created_at AT TIME ZONE 'Asia/Taipei')::date`. The same applies when a date is shown next to a time of day.

## Declaring dependencies

- The only place dependencies are declared is `pyproject.toml`. Do not add a `requirements.txt` or any second list.
- What is needed at runtime goes into `[project] dependencies`; what only one deployable unit needs at runtime goes into its extra under `[project.optional-dependencies]`; development tools such as pytest and ruff go into the `dev` group of `[dependency-groups]`. The test is whether it is needed at runtime, not whether tests use it.
- After changing `pyproject.toml`, run `uv lock` and commit `uv.lock` with it. With `uv sync --locked`, CI fails when the lock file is out of date; with `--frozen` it does not check and installs from the old lock file.

## Tests: whether to write one

Ask first: **if I delete this test, would a bug in my code go unnoticed?** If not, the test is noise.

Tests verify how your code behaves at its boundaries: transformations, branches, error handling and the contracts you define. They do not verify that the language or a third-party package works as documented.

### Decision tree

```
Is this behavior implemented by your code?
├─ No (framework, package, re-export) → do not write it
└─ Yes → does it contain a transformation, branch or error handling?
    ├─ No (plain assignment, pass-through) → do not write it
    └─ Yes → write it
        ├─ Transformation → assert the shape and values of the output
        ├─ Branch → one test per branch
        ├─ Error handling → assert the exception type and the information it carries
        └─ Contract boundary → assert invalid values are rejected
```

Pydantic models:

```
Does this model have logic of its own?
├─ No → do not write it (delete existing hollow tests)
└─ Yes
    ├─ @field_validator → test the validation rule
    ├─ @model_validator → test the cross-field validation
    ├─ @field_serializer → test the output format
    ├─ @computed_field → test the computation
    └─ Complex default → test the default logic
```

### Do not write

- Pydantic built-in behavior: a missing required field raises `ValidationError`, type coercion, `model_dump()` works.
- Data classes and exception classes with no custom logic: `str(err) == "msg"`, `isinstance(err, Exception)`, a field equals the value passed in.
- Re-exports: the shared module's tests are written once, next to the shared module, and not repeated where it is used. When the user adds logic on top (for example one more validator), test only the added part.
- Framework defaults: FastAPI returning 422 for an invalid body, SQLAlchemy columns storing and reading back.

### Do write

```python
# Custom validator: duplicate values are removed
def test_dedupes_tags() -> None:
    req = CreateOrderRequest(sku="A1", tags=["gift", "gift", "rush"])
    assert req.tags == ["gift", "rush"]

# A custom business rule
def test_wildcard_must_be_the_only_item() -> None:
    with pytest.raises(ValidationError, match="wildcard_must_be_the_only_item"):
        AccessPolicyRequest(allowed_actions=["*", "read"])

# Error wrapping: a downstream timeout becomes the service's own error type
async def test_gateway_timeout_becomes_payment_error() -> None:
    service = PaymentService(gateway=TimingOutGateway())
    with pytest.raises(PaymentError) as exc_info:
        await service.charge(ORDER)
    assert exc_info.value.reason == "gateway_timeout"

# Branch: without a coupon, the receipt has no discount field
def test_receipt_omits_discount_without_coupon() -> None:
    assert "discount" not in to_receipt(ORDER_WITHOUT_COUPON)

# Contract boundary: a Literal discriminator accepts only the listed values
def test_order_event_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError, match="status"):
        OrderEvent(order_id="o1", status="unknown")
```

### Mock the next layer down

| Under test | Mock | Verify |
|---|---|---|
| Route | Service | The HTTP contract: status code, headers, response format |
| Service | Repository, external API client | Transformation, error handling, orchestration |
| External API client | HTTP transport (for example `httpx.MockTransport`) | How the request is built, how the response is parsed, how errors map |

- Collaborators are injected through the constructor, and tests pass in fakes. If the only way to replace a collaborator is to monkeypatch a module attribute, the collaborator is built at module level and there is no seam: change the design first, so the entry point builds it and passes it into the constructor (see [No side effects at import](#no-side-effects-at-import)).
- A service's unit tests do not use the real repository or real downstream services; otherwise a failure does not tell you which layer broke.
- **A test double raises the same error types as the real SDK and behaves the same way.** For example, when the caller lacks permission to list objects, reading a missing object from cloud object storage returns "access denied", not "not found". If the fake always returns "not found", the branch handling "not found" passes every unit test, and after deployment the real SDK raises access denied and that branch is never reached. Fakes raise the real SDK's exception classes, for example botocore's `ClientError` with the matching error code, not exceptions like `KeyError` that the real SDK never raises.

### Tests that need a real database

They always go into `tests/live/`. When CI runs the tests without a database and the tests with a database as two separate paths, the split is by folder. A test in the wrong place is skipped on the path without a database and is not in the folder the database path runs, so neither side runs it and CI stays green.

The template's CI has no job with a database. The pull request that adds the first live test must also add a job with a database to `.github/workflows/ci.yml` and add it to the `needs` of `ci-ok`; otherwise live tests are always skipped in CI.

- At file level use `pytestmark = pytest.mark.skipif(not DB_URL, reason="...")` with a fixed skip reason string. The path without a database can then print skip reasons with `pytest -rs` and fail when it sees that string, catching misplaced tests.
- Connect only to a local or test-only database. Each test first checks the connection target and refuses to run if it does not match.
- Wrap writes in a transaction that is rolled back at the end; use identifiers that are obviously test data.
- Tests that only check how SQL is built and need no connection do not go here.

### Rule-checking tests

When you turn a documented rule into a test (an AST scan, comparing two sets):

- **First assert that something was scanned.** With a wrong path or swapped names, the scan returns an empty set and "no violations" passes anyway. Add an assertion that the number of scanned files or items is above zero. Checks that compare sets print the sample count and the failure count; the reason is in `CLAUDE.md#levels-of-verification-confidence`.
- **Record existing violations in an allowlist that can only shrink.** Add one more test that fails when a listed item is already fixed but still listed, so it cannot later hide a new violation at the same place.
- **When you add or change an assertion about order or existence, prove with a mutation that it catches the problem.** Break the source, run the test, then restore it. Green does not mean the check runs.
  - Run the mutating subprocess with `PYTHONDONTWRITEBYTECODE=1`. Python decides whether a `.pyc` is stale by mtime and file size; when a mutation script rewrites the same file within one second and the size differs by only a few bytes, the old bytecode is reused, the mutation never takes effect, and it is recorded as "not caught". Another symptom is that tests stay red after restoring.
  - This error only goes one way: a test failure cannot be caused by the cache, so "caught" is trustworthy and "not caught" is suspect. When in doubt, run `find . -name __pycache__ -type d -prune -exec rm -rf {} +` first and run again.

### Organizing test files

- One test file per module under test, named after that module: the tests of `order_service.py` are `tests/test_order_service.py`. Do not name it after a domain concept (`test_order.py`), or nobody can tell from the name which module it tests.
- The file's docstring says what it tests, and what it deliberately does not test and why.
- Repeated setup becomes a small helper (`_make_service()`) or a fixture. Fixtures shared by several test files go into `conftest.py`; a helper used by one file stays in that file with a leading underscore.

### Cleaning up existing tests

Delete these:

- Tests that only assert field values equal the input (Pydantic models or data classes)
- Tests that only assert `isinstance` of standard inheritance
- Tests that only assert the message of an exception without a custom `__str__`
- Tests of Pydantic built-in behavior: required fields, types, `model_dump()`
- Tests that repeat what the shared module already tests
- Tests of framework defaults

If some code is left with no test touching it after the deletions, only hollow tests were touching it before. Add one test of its real behavior, or confirm it has no callers and delete the code.

### How far unit tests prove things

A green unit test suite proves only that the logic is right. How to verify permissions, SDK internals and cold start, and why a CLI check with a personal account can pass falsely, is in `CLAUDE.md#levels-of-verification-confidence` (its source is `.rulesync/rules/overview.md`).

## Finishing checklist

- [ ] `make check` passes at the repository root, and the exit code was not swallowed by a pipe
- [ ] New code has tests
- [ ] No new `Any`, or every one has a comment
- [ ] Every `# type: ignore` has an error code and a reason
- [ ] Importing new modules has no side effects
- [ ] New dependencies are in `pyproject.toml` and `uv.lock` is updated
- [ ] No tests that only exercise the framework or Pydantic built-ins
- [ ] Test doubles raise the real SDK's exception types
- [ ] Every test that reads a database URL is in `tests/live/`
- [ ] Rule-checking tests assert that something was scanned
