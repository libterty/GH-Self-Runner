"""ci-runner-admission.yaml.j2 的 ci-listener-secrets：listener 只能寫 jit-* 的 Opaque Secret。

listener 的 Role 有 secrets 的 create 與 delete，Secret 名稱是動態的（jit-<Pod 名稱>），
沒辦法用 resourceNames 限制。沒有這條 policy 時，listener 能刪掉 ci-listener-pat、ci-probe-pat
再用自己的內容重建，或建一個 kubernetes.io/service-account-token 的 Secret，
讓叢集替它簽別的 ServiceAccount 的 token。

用 cel-python 實際求值（寫法同 test_runner_admission.py）。cel-python 不是 kube-apiserver 的 CEL：
驗的是允許與拒絕兩邊的邏輯，不驗型別檢查與成本限制，那些只能在真的叢集上看。
listener 實際送出的 Secret 照 ci-scheduler/internal/kube/pod.go 的 RunnerPod 與 BindSecretOwner。
"""

import copy
import json
from typing import Any

import celpy
import pytest
from helpers import ROOT, group_vars, render_docs

Doc = dict[str, Any]
LISTENER = "system:serviceaccount:ci-runners:ci-listener"
POLICY = "ci-listener-secrets"
POD_NAME = "runner-abc12"


def _docs(**overrides: Any) -> list[Doc]:
    values = {
        **group_vars("main.yml"),
        **group_vars("github_runner.yml"),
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
    """listener 建的 Secret：名稱 jit-<Pod 名稱>、Opaque、owner 是那個 Pod。"""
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
    """回傳被拒絕的原因（沒被比對到、或全部通過就是空的）。

    DELETE 時 object 是 null，送出的是 oldObject。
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
        assert isinstance(result, celpy.celtypes.BoolType), f"{validation['message']}：{result!r}"
        if not result:
            failed.append(validation["message"])
    return failed


# ---------------------------------------------------------------------------
# 結構
# ---------------------------------------------------------------------------


def test_the_template_holds_two_policies_each_with_its_binding() -> None:
    docs = _docs()
    print(f"模板裡 {len(docs)} 份文件：{[(d['kind'], d['metadata']['name']) for d in docs]}")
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
    """Role 以後多給 update 或 patch 時，policy 也要管得到。"""
    values = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("github_runner.yml"),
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
# listener 平常的流程要通過
# ---------------------------------------------------------------------------


def test_the_listener_creates_the_jit_secret_owned_by_its_pod() -> None:
    assert _failed("CREATE", _jit_secret()) == []


def test_the_listener_deletes_a_jit_secret() -> None:
    assert _failed("DELETE", _jit_secret()) == []


def test_other_identities_are_not_matched() -> None:
    """管理者的 playbook 建 PAT 的 Secret、garbage collector 刪 jit Secret，都不經過這條 policy。"""
    admin = "system:admin"
    gc = "system:serviceaccount:kube-system:generic-garbage-collector"
    assert _failed("CREATE", _secret("ci-listener-pat"), username=admin) == []
    assert (
        _failed("UPDATE", _secret("ci-probe-pat"), username=admin, old=_secret("ci-probe-pat"))
        == []
    )
    assert _failed("DELETE", _jit_secret(), username=gc) == []


# ---------------------------------------------------------------------------
# 拒絕
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["ci-listener-pat", "ci-probe-pat", "runner-abc12", "xjit-a"])
@pytest.mark.parametrize("operation", ["CREATE", "DELETE"])
def test_the_listener_cannot_touch_secrets_outside_jit(operation: str, name: str) -> None:
    assert _failed(operation, _secret(name)) != []


@pytest.mark.parametrize("name", ["ci-listener-pat", "ci-probe-pat"])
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
    """generateName 的 Secret 在 admission 時可能還沒有名稱：拒絕，listener 一定給完整名稱。"""
    secret = _jit_secret()
    del secret["metadata"]["name"]
    secret["metadata"]["generateName"] = "jit-"
    assert _failed("CREATE", secret) != []


def test_a_missing_type_is_denied_rather_than_read_blindly() -> None:
    secret = _jit_secret()
    del secret["type"]
    assert _failed("CREATE", secret) != []


# ---------------------------------------------------------------------------
# 跟 ci-scheduler 的合約：listener 真的建出來的 Secret（pod.go 的 golden 檔）要放行
# ---------------------------------------------------------------------------

GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"


def test_the_secret_the_listener_really_builds_is_allowed() -> None:
    """golden 檔由 pod_test.go 從 pod.go 產生並鎖住；改了 pod.go 的 Secret，這裡會跟著驗。"""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["secret"]
    golden["metadata"]["namespace"] = "ci-runners"
    assert golden["metadata"]["name"].startswith("jit-")
    assert _failed("CREATE", golden) == []
    assert _failed("DELETE", golden) == []
    # 這份測試自己的基準跟 golden 的名稱、型別與 label 一致
    legal = _jit_secret()
    assert legal["type"] == golden["type"]
    assert legal["metadata"]["labels"] == golden["metadata"]["labels"]
