"""ci-runner-admission.yaml.j2：只管 listener 建的 Pod 的 ValidatingAdmissionPolicy。

用 cel-python 實際求值。cel-python 不是 kube-apiserver 的 CEL：
驗的是允許與拒絕兩邊的邏輯，不驗型別檢查與成本限制，那些只能在真的叢集上看。
"""

import copy
import json
import re
from typing import Any

import celpy
import pytest
from helpers import ROOT, group_vars, render_docs

Doc = dict[str, Any]
RUNNER_IMAGE = "gh-self-runner-runner:2.338.2-0123456789ab"
LISTENER = "system:serviceaccount:ci-runners:ci-listener"
POD_NAME = "runner-abc12"


def _variables(**overrides: Any) -> dict[str, Any]:
    values = {
        **group_vars("main.yml"),
        **group_vars("github_runner.yml"),
        "github_runner_image": RUNNER_IMAGE,
    }
    values.update(overrides)
    return values


def _docs(**overrides: Any) -> list[Doc]:
    """只看鎖 Pod 的那一組。

    同一份模板裡限制 listener 寫 Secret 的那組在 test_listener_secret_admission.py。
    """
    docs = render_docs("github_runner", "ci-runner-admission.yaml.j2", **_variables(**overrides))
    return [d for d in docs if d["metadata"]["name"] == "ci-runner-pod-template"]


def _policy(**overrides: Any) -> Doc:
    (found,) = [d for d in _docs(**overrides) if d["kind"] == "ValidatingAdmissionPolicy"]
    return found


def _legal_pod() -> Doc:
    """listener 依範本建出來的 Pod：合法的基準，負向案例在它上面改一處。"""
    return {
        "metadata": {
            "name": POD_NAME,
            "labels": {
                "app.kubernetes.io/name": "ci-runner",
                "app.kubernetes.io/component": "runner",
                "gh-self-runner/scale-set": "example-ci",
            },
        },
        "spec": {
            "serviceAccountName": "ci-runner",
            "automountServiceAccountToken": False,
            "priorityClassName": "ci-runner-low",
            "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [
                {
                    "name": "runner",
                    "image": RUNNER_IMAGE,
                    "env": [
                        {"name": "LANG", "value": "C.UTF-8"},
                        {
                            "name": "ACTIONS_RUNNER_INPUT_JITCONFIG",
                            "valueFrom": {
                                "secretKeyRef": {"name": f"jit-{POD_NAME}", "key": "jitconfig"}
                            },
                        },
                    ],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "privileged": False,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "resources": {
                        "requests": {"cpu": "500m"},
                        "limits": {"cpu": "2", "memory": "2Gi"},
                    },
                }
            ],
            "volumes": [{"name": "work", "emptyDir": {}}],
        },
    }


def _mutated(change: Any) -> Doc:
    pod = copy.deepcopy(_legal_pod())
    change(pod)
    return pod


def _failed_messages(pod: Doc, username: str = LISTENER, **overrides: Any) -> list[str]:
    """回傳被拒絕的原因（沒被這條 policy 比對到、或全部通過就是空的）。"""
    spec = _policy(**overrides)["spec"]
    environment = celpy.Environment()
    activation: dict[str, Any] = {
        "object": celpy.json_to_cel(pod),
        "request": celpy.json_to_cel(
            {"namespace": "ci-runners", "userInfo": {"username": username}}
        ),
    }

    def run(expression: str, extra: dict[str, Any] | None = None) -> Any:
        program = environment.program(environment.compile(expression))
        return program.evaluate({**activation, **(extra or {})})

    for condition in spec["matchConditions"]:
        if not bool(run(condition["expression"])):
            return []
    computed = {v["name"]: run(v["expression"]) for v in spec["variables"]}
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


def test_the_policy_covers_pod_create_fails_closed_and_matches_only_the_listener() -> None:
    spec = _policy()["spec"]
    assert spec["failurePolicy"] == "Fail"
    (rule,) = spec["matchConstraints"]["resourceRules"]
    assert (rule["apiGroups"], rule["apiVersions"], rule["operations"], rule["resources"]) == (
        [""],
        ["v1"],
        ["CREATE"],
        ["pods"],
    )
    (condition,) = spec["matchConditions"]
    assert condition["expression"] == f"request.userInfo.username == '{LISTENER}'"


def test_the_binding_denies_and_both_objects_carry_the_managed_by_label() -> None:
    docs = _docs()
    assert [d["kind"] for d in docs] == [
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
    ]
    binding = docs[1]
    assert binding["spec"]["policyName"] == docs[0]["metadata"]["name"]
    assert binding["spec"]["validationActions"] == ["Deny"]
    assert "matchResources" not in binding["spec"]
    for doc in docs:
        assert doc["metadata"]["labels"] == {"gh-self-runner/managed-by": "gh-self-runner"}


def test_the_listener_identity_follows_the_namespace_variable() -> None:
    (condition,) = _policy(github_runner_namespace="other")["spec"]["matchConditions"]
    assert "system:serviceaccount:other:ci-listener" in condition["expression"]


# ---------------------------------------------------------------------------
# 求值
# ---------------------------------------------------------------------------


def test_a_legal_runner_pod_passes() -> None:
    assert _failed_messages(_legal_pod()) == []


def test_a_pod_without_optional_fields_still_evaluates_without_error() -> None:
    """沒有 volumes、env、resources、securityContext 的最小 Pod：不能因缺欄位出錯。"""

    def strip(pod: Doc) -> None:
        del pod["spec"]["volumes"]
        container = pod["spec"]["containers"][0]
        for key in ("env", "resources", "securityContext"):
            del container[key]

    assert _failed_messages(_mutated(strip)) == []


def test_pods_created_by_other_identities_are_not_governed() -> None:
    bad = _mutated(lambda p: p["spec"].update(hostNetwork=True, runtimeClassName="nvidia"))
    assert _failed_messages(bad) != []
    for username in (
        "kubernetes-admin",
        "system:serviceaccount:kube-system:statefulset-controller",
        "system:serviceaccount:ci-runners:ci-listener2",
        "system:serviceaccount:other:ci-listener",
    ):
        assert _failed_messages(bad, username=username) == [], username


def _set(path: str, value: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"][path] = value

    return change


def _container(key: str, value: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"]["containers"][0][key] = value

    return change


def _security(key: str, value: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"]["containers"][0]["securityContext"][key] = value

    return change


def _pod_seccomp(profile: dict[str, str] | None) -> Any:
    def change(pod: Doc) -> None:
        if profile is None:
            del pod["spec"]["securityContext"]["seccompProfile"]
        else:
            pod["spec"]["securityContext"]["seccompProfile"] = profile

    return change


LOCALHOST = {"type": "Localhost", "localhostProfile": "profiles/any.json"}


def _init_container(**extra: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"]["initContainers"] = [{"name": "i", "image": RUNNER_IMAGE, **extra}]

    return change


def _env(name: str | None, **value_from: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"]["containers"][0]["env"].append(
            {"name": "X", "valueFrom": value_from}
            if name is None
            else {"name": "X", "valueFrom": {"secretKeyRef": {"name": name, "key": "k"}}}
        )

    return change


def _label(value: str | None, key: str = "app.kubernetes.io/component") -> Any:
    def change(pod: Doc) -> None:
        labels = pod["metadata"]["labels"]
        if value is None:
            del labels[key]
        else:
            labels[key] = value

    return change


GPU = "nvidia.com/gpu"
NAME_LABEL = "app.kubernetes.io/name"
DENIED = [
    ("hostPath", _set("volumes", [{"name": "h", "hostPath": {"path": "/"}}]), "hostPath"),
    ("hostNetwork", _set("hostNetwork", True), "hostNetwork"),
    ("hostPID", _set("hostPID", True), "hostPID"),
    ("hostIPC", _set("hostIPC", True), "hostIPC"),
    ("ServiceAccount 不是 ci-runner", _set("serviceAccountName", "default"), "ServiceAccount"),
    ("沒有寫 serviceAccountName", lambda p: p["spec"].pop("serviceAccountName"), "ServiceAccount"),
    (
        "automount 為 true",
        _set("automountServiceAccountToken", True),
        "automountServiceAccountToken",
    ),
    (
        "沒有寫 automount（會預設掛 token）",
        lambda p: p["spec"].pop("automountServiceAccountToken"),
        "automountServiceAccountToken",
    ),
    ("image 不是 runner 映像", _container("image", "evil:latest"), "image"),
    ("image 只差 tag", _container("image", "gh-self-runner-runner:other"), "image"),
    (
        "第二個 container 的 image 不對",
        lambda p: p["spec"]["containers"].append({"name": "x", "image": "evil"}),
        "image",
    ),
    ("initContainer 的 image 不對", _init_container(image="evil"), "image"),
    (
        "要 GPU（limits）",
        lambda p: p["spec"]["containers"][0]["resources"]["limits"].update({GPU: "1"}),
        "gpu",
    ),
    (
        "要 GPU（requests）",
        lambda p: p["spec"]["containers"][0]["resources"]["requests"].update({GPU: "1"}),
        "gpu",
    ),
    ("initContainer 要 GPU", _init_container(resources={"limits": {GPU: "1"}}), "gpu"),
    ("Pod 層級 resources 要 GPU", _set("resources", {"limits": {GPU: "1"}}), "gpu"),
    ("runtimeClassName", _set("runtimeClassName", "nvidia"), "runtimeClassName"),
    (
        "priorityClassName 是能搶佔的 system 優先級",
        _set("priorityClassName", "system-cluster-critical"),
        "priorityClassName",
    ),
    (
        "沒有寫 priorityClassName",
        lambda p: p["spec"].pop("priorityClassName"),
        "priorityClassName",
    ),
    ("imagePullSecrets", _set("imagePullSecrets", [{"name": "x"}]), "imagePullSecrets"),
    ("privileged", _security("privileged", True), "privileged"),
    (
        "initContainer privileged",
        _init_container(securityContext={"privileged": True}),
        "privileged",
    ),
    (
        "allowPrivilegeEscalation",
        _security("allowPrivilegeEscalation", True),
        "allowPrivilegeEscalation",
    ),
    (
        "Secret volume",
        _set("volumes", [{"name": "s", "secret": {"secretName": "ci-listener-pat"}}]),
        "Secret volume",
    ),
    (
        "projected volume 帶 Secret",
        _set("volumes", [{"name": "s", "projected": {"sources": [{"secret": {"name": "x"}}]}}]),
        "Secret volume",
    ),
    (
        "envFrom secretRef",
        _container("envFrom", [{"secretRef": {"name": "ci-listener-pat"}}]),
        "envFrom",
    ),
    ("envFrom configMapRef", _container("envFrom", [{"configMapRef": {"name": "x"}}]), "envFrom"),
    ("secretKeyRef 指向別的 Secret", _env("ci-listener-pat"), "secretKeyRef"),
    ("secretKeyRef 指向別的 Pod 的 jit Secret", _env("jit-other-pod"), "secretKeyRef"),
    ("secretKeyRef 名稱只是 jit- 前綴", _env("jit-"), "secretKeyRef"),
    (
        "initContainer 的 secretKeyRef 不對",
        _init_container(
            env=[{"name": "X", "valueFrom": {"secretKeyRef": {"name": "pat", "key": "token"}}}]
        ),
        "secretKeyRef",
    ),
    ("Pod 沒有 seccompProfile", _pod_seccomp(None), "Pod-level seccompProfile"),
    (
        "Pod 沒有 securityContext",
        lambda p: p["spec"].pop("securityContext"),
        "Pod-level seccompProfile",
    ),
    (
        "Pod 的 seccomp 是 Unconfined",
        _pod_seccomp({"type": "Unconfined"}),
        "Pod-level seccompProfile",
    ),
    ("Pod 的 seccomp 是 Localhost", _pod_seccomp(LOCALHOST), "Pod-level seccompProfile"),
    (
        "容器的 seccomp 是 Unconfined",
        _security("seccompProfile", {"type": "Unconfined"}),
        "container",
    ),
    ("容器的 seccomp 是 Localhost", _security("seccompProfile", LOCALHOST), "container"),
    (
        "initContainer 的 seccomp 是 Unconfined",
        _init_container(securityContext={"seccompProfile": {"type": "Unconfined"}}),
        "container",
    ),
    ("label 少了 component", _label(None), "component: runner"),
    ("label component 不是 runner", _label("listener"), "component: runner"),
    ("沒有任何 label", lambda p: p["metadata"].pop("labels"), "component: runner"),
    ("label 少了 name", _label(None, NAME_LABEL), "name: ci-runner"),
    ("label name 不是 ci-runner", _label("other", NAME_LABEL), "name: ci-runner"),
]


@pytest.mark.parametrize(("label", "change", "expected"), DENIED, ids=[d[0] for d in DENIED])
def test_each_template_violation_is_denied_for_the_right_reason(
    label: str, change: Any, expected: str
) -> None:
    failed = _failed_messages(_mutated(change))
    assert failed, label
    assert any(expected.lower() in message.lower() for message in failed), (label, failed)


def _runner_network_policy_selector() -> dict[str, str]:
    docs = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_variables())
    (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy"]
    selector = policy["spec"]["podSelector"]["matchLabels"]
    assert isinstance(selector, dict)
    return selector


def test_a_pod_without_the_name_label_is_denied() -> None:
    """少了 app.kubernetes.io/name 的 Pod 不會被 runner 的 NetworkPolicy 選中，網路不受限。"""
    failed = _failed_messages(_mutated(_label(None, NAME_LABEL)))
    assert any("app.kubernetes.io/name: ci-runner" in m for m in failed), failed


def test_the_admission_locks_every_label_the_runner_network_policy_selects() -> None:
    """NetworkPolicy 的 podSelector 每一個鍵與值，少了或值不同都要被 admission 擋下。

    兩份模板都 render 出來比對，不寫死 label：
    以後 podSelector 多了一個鍵而 admission 沒跟上，這裡就會失敗。
    """
    selector = _runner_network_policy_selector()
    print(f"runner NetworkPolicy 的 podSelector 有 {len(selector)} 個 label")
    assert selector
    assert _failed_messages(_legal_pod()) == []
    assert {k: _legal_pod()["metadata"]["labels"].get(k) for k in selector} == selector
    unguarded = []
    for key, value in selector.items():
        if not _failed_messages(_mutated(_label(None, key))):
            unguarded.append(f"少了 {key}")
        if not _failed_messages(_mutated(_label(value + "-other", key))):
            unguarded.append(f"{key} 的值不是 {value}")
    assert unguarded == [], unguarded


def test_a_pod_without_a_name_cannot_reference_any_jit_secret() -> None:
    """generateName 的 Pod 在 CREATE 時沒有 metadata.name：jit- 加空字串對不上，一律拒絕。"""

    def nameless(pod: Doc) -> None:
        del pod["metadata"]["name"]

    assert any("secretKeyRef" in m for m in _failed_messages(_mutated(nameless)))


def test_a_container_without_its_own_seccomp_profile_inherits_the_pod_one() -> None:
    """容器沒寫 seccompProfile 時沿用 Pod 層級的 RuntimeDefault；容器明寫 RuntimeDefault 也放行。"""

    def drop(pod: Doc) -> None:
        del pod["spec"]["containers"][0]["securityContext"]["seccompProfile"]

    assert _failed_messages(_mutated(drop)) == []
    assert _failed_messages(_mutated(_init_container(securityContext={}))) == []


def test_the_golden_pod_pins_runtime_default_and_has_no_apparmor() -> None:
    """listener 真的建的 Pod：Pod 與容器都明寫 RuntimeDefault，沒有 AppArmor 的欄位。"""
    pod = _golden_pod()
    assert pod["spec"]["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    (container,) = pod["spec"]["containers"]
    assert container["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert "apparmor" not in json.dumps(pod).lower()


def test_a_configmap_env_and_field_refs_are_allowed() -> None:
    def add(pod: Doc) -> None:
        pod["spec"]["containers"][0]["env"] += [
            {"name": "N", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}},
            {"name": "C", "valueFrom": {"configMapKeyRef": {"name": "x", "key": "y"}}},
        ]

    assert _failed_messages(_mutated(add)) == []


def test_the_image_comes_from_the_variable() -> None:
    assert _failed_messages(_legal_pod(), github_runner_image="gh-self-runner-runner:new") != []
    assert _failed_messages(_legal_pod(), github_runner_image=RUNNER_IMAGE) == []


def test_every_guarded_field_uses_has_before_reading() -> None:
    """cel-python 讀不存在的欄位時比真的 CEL 寬鬆，所以逐項檢查可省略欄位前有 has()。"""
    text = " ".join(v["expression"] for v in _policy()["spec"]["validations"])
    for path in (
        "object.spec.volumes",
        "object.spec.initContainers",
        "object.spec.hostNetwork",
        "object.spec.runtimeClassName",
        "object.spec.securityContext",
        "object.spec.securityContext.seccompProfile",
        "c.securityContext.seccompProfile",
        "object.metadata.labels",
        "c.env",
        "c.envFrom",
        "c.resources",
        "c.securityContext",
    ):
        assert re.search(rf"has\({re.escape(path)}\)", text), path


# ---------------------------------------------------------------------------
# 跟 ci-scheduler 的合約（D9）：admission 檢查的名稱跟 pod.go 一字不差
#
# pod.go 的常數決定 listener 建的 Pod 長什麼樣子，pod_test.go 把結果鎖成 golden 檔。
# admission 規則寫死了 label、ServiceAccount、PriorityClass、JIT Secret 的名稱；兩邊改名只改一邊時，
# listener 建的每個 Pod 都會被拒絕，部署後才看得到。這裡讀 pod.go 的常數與 golden 檔，兩邊對起來。
# ---------------------------------------------------------------------------

POD_GO = ROOT / "ci-scheduler" / "internal" / "kube" / "pod.go"
GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"


def _pod_go_consts() -> dict[str, str]:
    text = POD_GO.read_text(encoding="utf-8")
    return dict(re.findall(r'^\s*(\w+)\s*=\s*"([^"]*)"', text, re.MULTILINE))


def _golden_pod() -> Doc:
    loaded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    pod = loaded["pod"]
    assert isinstance(pod, dict)
    return pod


def test_the_pod_go_constants_are_read() -> None:
    consts = _pod_go_consts()
    print(f"pod.go 的字串常數 {len(consts)} 個")
    for name in (
        "labelComponent",
        "componentValue",
        "labelName",
        "nameValue",
        "labelManagedBy",
        "serviceAccount",
        "priorityClass",
        "jitEnvName",
        "runnerImageEnvName",
    ):
        assert consts.get(name), name


def test_the_pod_the_listener_really_builds_is_allowed() -> None:
    pod = _golden_pod()
    (container,) = pod["spec"]["containers"]
    assert _failed_messages(pod, github_runner_image=container["image"]) == []
    # 同一個 Pod 換成別的映像就被擋：上面的通過不是因為規則沒在看
    assert _failed_messages(pod) != []


def test_the_policy_names_are_the_ones_pod_go_uses() -> None:
    consts = _pod_go_consts()
    text = json.dumps(_policy())
    # runner 的 label：app.kubernetes.io/component == runner、app.kubernetes.io/name == ci-runner
    for key, value in (("labelComponent", "componentValue"), ("labelName", "nameValue")):
        assert f"'{consts[key]}' in object.metadata.labels" in text
        assert f"object.metadata.labels['{consts[key]}'] == '{consts[value]}'" in text
    assert f"object.spec.serviceAccountName == '{consts['serviceAccount']}'" in text
    assert f"object.spec.priorityClassName == '{consts['priorityClass']}'" in text
    assert "'jit-' + object.metadata.name" in text
    # group_vars 的 PriorityClass 也是同一個名稱（pod.go 的註解：先改 group_vars 再改那裡）
    assert (
        group_vars("github_runner.yml")["github_runner_priority_class"] == consts["priorityClass"]
    )


def test_the_baseline_pod_of_these_tests_uses_the_names_of_the_real_pod() -> None:
    golden = _golden_pod()
    legal = _legal_pod()
    golden_labels = golden["metadata"]["labels"]
    for key, value in legal["metadata"]["labels"].items():
        assert key in golden_labels, key
        if not key.endswith("/scale-set"):
            assert golden_labels[key] == value, key
    golden_env = {e["name"] for e in golden["spec"]["containers"][0]["env"]}
    legal_env = {e["name"] for e in legal["spec"]["containers"][0]["env"]}
    assert legal_env <= golden_env
    for field in ("serviceAccountName", "priorityClassName", "automountServiceAccountToken"):
        assert legal["spec"][field] == golden["spec"][field], field


def test_the_runner_pod_carries_the_prefixed_labels_and_env_names() -> None:
    """D9：label 前綴 gh-self-runner/，job 的環境變數 GH_SELF_RUNNER_*。舊名稱一個都不留。"""
    consts = _pod_go_consts()
    pod = _golden_pod()
    labels = pod["metadata"]["labels"]
    custom = [k for k in labels if not k.startswith("app.kubernetes.io/")]
    assert custom and all(k.startswith("gh-self-runner/") for k in custom), custom
    assert labels[consts["labelManagedBy"]] == group_vars("main.yml")["infra_managed_by"]
    env = [e["name"] for e in pod["spec"]["containers"][0]["env"]]
    assert consts["runnerImageEnvName"] == "GH_SELF_RUNNER_IMAGE"
    assert {
        "GH_SELF_RUNNER_IMAGE",
        "GH_SELF_RUNNER_JOB_REPO",
        "GH_SELF_RUNNER_JOB_REF",
        "GH_SELF_RUNNER_JOB_EVENT",
    } <= set(env)
    assert consts["jitEnvName"] in env
    # 映像的 USER、group_vars 與 Pod 的 runAsUser 是同一個 uid
    uid = group_vars("github_runner.yml")["github_runner_uid"]
    assert pod["spec"]["securityContext"]["runAsUser"] == uid


def test_the_runner_network_policy_selects_the_pod_the_listener_builds() -> None:
    """NetworkPolicy 選不到 runner Pod 的話，runner 就沒有任何網路限制，而且不會報錯。"""
    docs = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_variables())
    (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy"]
    selector = policy["spec"]["podSelector"]["matchLabels"]
    labels = _golden_pod()["metadata"]["labels"]
    assert selector
    assert {k: labels.get(k) for k in selector} == selector
