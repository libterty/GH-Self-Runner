"""ci-listener-secrets in ci-runner-admission.yaml.j2: the listener may only write Opaque
Secrets named jit-*.

The listener's Role has create and delete on secrets, and the Secret name is dynamic (jit-<Pod
name>),
so it cannot be restricted with resourceNames. Without this policy the listener could delete
ci-listener-pat and ci-reconcile-pat
and recreate them with its own content, or create a kubernetes.io/service-account-token Secret
and have the cluster sign the token of another ServiceAccount for it.

Evaluated for real with cel-python (written the same way as test_runner_admission.py). cel-python is
not kube-apiserver's CEL:
it verifies the logic on both the allow and the deny side, not type checking or cost limits, which
can only be seen on a real cluster.
The Secrets the listener actually sends follow RunnerPod and BindSecretOwner in
ci-scheduler/internal/kube/pod.go.
"""

import copy
import json
from typing import Any

import celpy
import pytest
from helpers import ROOT, group_vars, pool_vars, render_docs

Doc = dict[str, Any]
LISTENER = "system:serviceaccount:ci-runners:ci-listener"
POLICY = "ci-listener-secrets"
POD_NAME = "runner-abc12"


def _docs(**overrides: Any) -> list[Doc]:
    values = {
        **group_vars("main.yml"),
        **pool_vars(),
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
    }
    values.update(overrides)
    return render_docs("github_runner", "ci-runner-admission.yaml.j2", **values)


def _named(kind: str, **overrides: Any) -> Doc:
    (found,) = [
        d for d in _docs(**overrides) if d["kind"] == kind and d["metadata"]["name"] == POLICY
    ]
    return found


def _jit_secret() -> Doc:
    """A Secret built by the listener: named jit-<Pod name>, Opaque, owned by that Pod."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"jit-{POD_NAME}",
            "namespace": "ci-runners",
            "labels": {
                "app.kubernetes.io/name": "ci-runner",
                "gh-self-runner/managed-by": "gh-self-runner",
            },
            "ownerReferences": [
                {"apiVersion": "v1", "kind": "Pod", "name": POD_NAME, "uid": "0000-1111"}
            ],
        },
        "type": "Opaque",
        "data": {"jitconfig": "ZmFrZQ=="},
    }


def _secret(name: str, secret_type: str = "Opaque") -> Doc:
    secret = copy.deepcopy(_jit_secret())
    secret["metadata"]["name"] = name
    secret["type"] = secret_type
    return secret


def _failed(
    operation: str, secret: Doc | None, username: str = LISTENER, old: Doc | None = None
) -> list[str]:
    """Return the reasons for rejection (empty if nothing matched, or if all passed).

    On DELETE, object is null and what is sent is oldObject.
    """
    spec = _named("ValidatingAdmissionPolicy")["spec"]
    if operation == "DELETE":
        obj, old_obj = None, secret
    else:
        obj, old_obj = secret, old
    name = (secret or {}).get("metadata", {}).get("name", "")
    environment = celpy.Environment()
    activation: dict[str, Any] = {
        "object": celpy.json_to_cel(obj),
        "oldObject": celpy.json_to_cel(old_obj),
        "request": celpy.json_to_cel(
            {
                "operation": operation,
                "name": name,
                "namespace": "ci-runners",
                "userInfo": {"username": username},
            }
        ),
    }

    def run(expression: str, extra: dict[str, Any] | None = None) -> Any:
        program = environment.program(environment.compile(expression))
        return program.evaluate({**activation, **(extra or {})})

    for condition in spec["matchConditions"]:
        if not bool(run(condition["expression"])):
            return []
    computed = {v["name"]: run(v["expression"]) for v in spec.get("variables", [])}
    variables = celpy.celtypes.MapType(computed)
    failed = []
    for validation in spec["validations"]:
        result = run(validation["expression"], {"variables": variables})
        assert isinstance(result, celpy.celtypes.BoolType), f"{validation['message']}: {result!r}"
        if not result:
            failed.append(validation["message"])
    return failed


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def test_the_template_holds_two_policies_each_with_its_binding() -> None:
    docs = _docs()
    print(
        f"{len(docs)} documents in the template: "
        f"{[(d['kind'], d['metadata']['name']) for d in docs]}"
    )
    assert [(d["kind"], d["metadata"]["name"]) for d in docs] == [
        ("ValidatingAdmissionPolicy", "ci-runner-pod-template"),
        ("ValidatingAdmissionPolicyBinding", "ci-runner-pod-template"),
        ("ValidatingAdmissionPolicy", POLICY),
        ("ValidatingAdmissionPolicyBinding", POLICY),
    ]
    for doc in docs:
        assert doc["metadata"]["labels"] == {"gh-self-runner/managed-by": "gh-self-runner"}


def test_the_policy_covers_secret_writes_fails_closed_and_matches_only_the_listener() -> None:
    spec = _named("ValidatingAdmissionPolicy")["spec"]
    assert spec["failurePolicy"] == "Fail"
    (rule,) = spec["matchConstraints"]["resourceRules"]
    assert (rule["apiGroups"], rule["apiVersions"], rule["resources"]) == (
        [""],
        ["v1"],
        ["secrets"],
    )
    assert sorted(rule["operations"]) == ["CREATE", "DELETE", "UPDATE"]
    (condition,) = spec["matchConditions"]
    assert condition["expression"] == f"request.userInfo.username == '{LISTENER}'"


def test_every_secret_write_the_listener_role_grants_is_covered_by_the_policy() -> None:
    """If the Role later gains update or patch, the policy must cover those too."""
    values = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "github_runner_tools_image": "gh-self-runner-tools:0123456789ab",
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_node_ip": "192.0.2.10",
        "github_runner_listener_pat_sha256": "0" * 64,
    }
    (role,) = [
        d
        for d in render_docs("github_runner", "ci-listener.yaml.j2", **values)
        if d["kind"] == "Role"
    ]
    verbs = {v for r in role["rules"] if "secrets" in r["resources"] for v in r["verbs"]}
    assert verbs == {"create", "delete"}
    operations = {
        "create": "CREATE",
        "update": "UPDATE",
        "patch": "UPDATE",
        "delete": "DELETE",
        "deletecollection": "DELETE",
    }
    (rule,) = _named("ValidatingAdmissionPolicy")["spec"]["matchConstraints"]["resourceRules"]
    assert {operations[v] for v in verbs} <= set(rule["operations"])


def test_the_binding_denies_without_narrowing_the_resources() -> None:
    binding = _named("ValidatingAdmissionPolicyBinding")
    assert binding["spec"]["policyName"] == POLICY
    assert binding["spec"]["validationActions"] == ["Deny"]
    assert "matchResources" not in binding["spec"]


def test_the_listener_username_follows_the_namespace() -> None:
    spec = _named("ValidatingAdmissionPolicy", github_runner_namespace="other")["spec"]
    (condition,) = spec["matchConditions"]
    assert "system:serviceaccount:other:ci-listener" in condition["expression"]


# ---------------------------------------------------------------------------
# The listener's normal flow must pass
# ---------------------------------------------------------------------------


def test_the_listener_creates_the_jit_secret_owned_by_its_pod() -> None:
    assert _failed("CREATE", _jit_secret()) == []


def test_the_listener_deletes_a_jit_secret() -> None:
    assert _failed("DELETE", _jit_secret()) == []


def test_other_identities_are_not_matched() -> None:
    """The administrator's playbook creating the PAT Secrets and the garbage collector deleting jit
    Secrets do not go through this policy."""
    admin = "system:admin"
    gc = "system:serviceaccount:kube-system:generic-garbage-collector"
    assert _failed("CREATE", _secret("ci-listener-pat"), username=admin) == []
    assert (
        _failed(
            "UPDATE", _secret("ci-reconcile-pat"), username=admin, old=_secret("ci-reconcile-pat")
        )
        == []
    )
    assert _failed("DELETE", _jit_secret(), username=gc) == []


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["ci-listener-pat", "ci-reconcile-pat", "runner-abc12", "xjit-a"])
@pytest.mark.parametrize("operation", ["CREATE", "DELETE"])
def test_the_listener_cannot_touch_secrets_outside_jit(operation: str, name: str) -> None:
    assert _failed(operation, _secret(name)) != []


@pytest.mark.parametrize("name", ["ci-listener-pat", "ci-reconcile-pat"])
def test_the_listener_cannot_overwrite_the_pat_secrets(name: str) -> None:
    assert _failed("UPDATE", _secret(name), old=_secret(name)) != []


@pytest.mark.parametrize(
    "secret_type",
    [
        "kubernetes.io/service-account-token",
        "kubernetes.io/dockerconfigjson",
        "kubernetes.io/tls",
        "bootstrap.kubernetes.io/token",
    ],
)
def test_the_listener_cannot_create_a_non_opaque_secret_even_named_jit(secret_type: str) -> None:
    secret = _secret(f"jit-{POD_NAME}", secret_type)
    if secret_type == "kubernetes.io/service-account-token":
        secret["metadata"]["annotations"] = {"kubernetes.io/service-account.name": "ci-listener"}
    assert _failed("CREATE", secret) != []


def test_the_listener_cannot_create_a_secret_without_a_name() -> None:
    """A generateName Secret may have no name yet at admission time: reject it, and the listener
    always gives a full name."""
    secret = _jit_secret()
    del secret["metadata"]["name"]
    secret["metadata"]["generateName"] = "jit-"
    assert _failed("CREATE", secret) != []


def test_a_missing_type_is_denied_rather_than_read_blindly() -> None:
    secret = _jit_secret()
    del secret["type"]
    assert _failed("CREATE", secret) != []


# ---------------------------------------------------------------------------
# Contract with ci-scheduler: the Secret the listener really builds (the golden file of pod.go) must
# be allowed
# ---------------------------------------------------------------------------

GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"


def test_the_secret_the_listener_really_builds_is_allowed() -> None:
    """The golden file is generated from pod.go by pod_test.go and locked; if pod.go's Secret
    changes, this verifies along with it."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["secret"]
    golden["metadata"]["namespace"] = "ci-runners"
    assert golden["metadata"]["name"].startswith("jit-")
    assert _failed("CREATE", golden) == []
    assert _failed("DELETE", golden) == []
    # This test's own baseline matches the golden's name, type and labels
    legal = _jit_secret()
    assert legal["type"] == golden["type"]
    assert legal["metadata"]["labels"] == golden["metadata"]["labels"]
