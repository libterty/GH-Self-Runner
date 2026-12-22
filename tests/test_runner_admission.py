"""ci-runner-admission.yaml.j2: the ValidatingAdmissionPolicy that governs only Pods built by the
listener.

Evaluated for real with cel-python. cel-python is not kube-apiserver's CEL:
it verifies the logic on both the allow and the deny side, not type checking or cost limits, which
can only be seen on a real cluster.
"""

import copy
import json
import re
from typing import Any

import celpy
import pytest
from helpers import ROOT, group_vars, pool_vars, render_docs

Doc = dict[str, Any]
RUNNER_IMAGE = "gh-self-runner-runner:2.338.2-0123456789ab"
LISTENER = "system:serviceaccount:ci-runners:ci-listener"
POD_NAME = "runner-abc12"


def _variables(**overrides: Any) -> dict[str, Any]:
    values = {
        **group_vars("main.yml"),
        **pool_vars(),
        "github_runner_image": RUNNER_IMAGE,
    }
    values.update(overrides)
    return values


def _docs(**overrides: Any) -> list[Doc]:
    """Looks only at the set that locks Pods.

    The set in the same template that restricts the listener's Secret writes is in
    test_listener_secret_admission.py.
    """
    docs = render_docs("github_runner", "ci-runner-admission.yaml.j2", **_variables(**overrides))
    return [d for d in docs if d["metadata"]["name"] == "ci-runner-pod-template"]


def _policy(**overrides: Any) -> Doc:
    (found,) = [d for d in _docs(**overrides) if d["kind"] == "ValidatingAdmissionPolicy"]
    return found


def _legal_pod() -> Doc:
    """A Pod the listener builds from the template: a valid baseline, and each negative case changes
    one thing on it."""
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


PROFILE = "gh-self-runner-runner"
WITH_PROFILE = {"github_runner_apparmor_profile": PROFILE}
APPARMOR_ANNOTATION = "container.apparmor.security.beta.kubernetes.io/runner"
LOCALHOST_PROFILE = {"type": "Localhost", "localhostProfile": PROFILE}


def _legal_pod_with_profile() -> Doc:
    """The baseline Pod of a host with the AppArmor profile: Pod-level Localhost profile."""
    pod = copy.deepcopy(_legal_pod())
    pod["spec"]["securityContext"]["appArmorProfile"] = dict(LOCALHOST_PROFILE)
    return pod


def _mutated(change: Any) -> Doc:
    pod = copy.deepcopy(_legal_pod())
    change(pod)
    return pod


def _failed_messages(pod: Doc, username: str = LISTENER, **overrides: Any) -> list[str]:
    """Return the reasons for rejection (empty if this policy did not match, or if all passed)."""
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
        assert isinstance(result, celpy.celtypes.BoolType), f"{validation['message']}: {result!r}"
        if not result:
            failed.append(validation["message"])
    return failed


# ---------------------------------------------------------------------------
# Structure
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
# Evaluation
# ---------------------------------------------------------------------------


def test_a_legal_runner_pod_passes() -> None:
    assert _failed_messages(_legal_pod()) == []


def test_a_pod_without_optional_fields_still_evaluates_without_error() -> None:
    """A minimal Pod with no volumes, env, resources or securityContext: a missing field must not
    cause an error."""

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
    ("ServiceAccount is not ci-runner", _set("serviceAccountName", "default"), "ServiceAccount"),
    ("serviceAccountName not set", lambda p: p["spec"].pop("serviceAccountName"), "ServiceAccount"),
    (
        "automount is true",
        _set("automountServiceAccountToken", True),
        "automountServiceAccountToken",
    ),
    (
        "automount not set (the token is mounted by default)",
        lambda p: p["spec"].pop("automountServiceAccountToken"),
        "automountServiceAccountToken",
    ),
    ("image is not the runner image", _container("image", "evil:latest"), "image"),
    ("image differs only in tag", _container("image", "gh-self-runner-runner:other"), "image"),
    (
        "the second container's image is wrong",
        lambda p: p["spec"]["containers"].append({"name": "x", "image": "evil"}),
        "image",
    ),
    ("an initContainer's image is wrong", _init_container(image="evil"), "image"),
    (
        "requests a GPU (limits)",
        lambda p: p["spec"]["containers"][0]["resources"]["limits"].update({GPU: "1"}),
        "gpu",
    ),
    (
        "requests a GPU (requests)",
        lambda p: p["spec"]["containers"][0]["resources"]["requests"].update({GPU: "1"}),
        "gpu",
    ),
    ("an initContainer requests a GPU", _init_container(resources={"limits": {GPU: "1"}}), "gpu"),
    ("Pod-level resources request a GPU", _set("resources", {"limits": {GPU: "1"}}), "gpu"),
    ("runtimeClassName", _set("runtimeClassName", "nvidia"), "runtimeClassName"),
    (
        "priorityClassName is a preempting system priority",
        _set("priorityClassName", "system-cluster-critical"),
        "priorityClassName",
    ),
    (
        "priorityClassName not set",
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
        "a projected volume carries a Secret",
        _set("volumes", [{"name": "s", "projected": {"sources": [{"secret": {"name": "x"}}]}}]),
        "Secret volume",
    ),
    (
        "envFrom secretRef",
        _container("envFrom", [{"secretRef": {"name": "ci-listener-pat"}}]),
        "envFrom",
    ),
    ("envFrom configMapRef", _container("envFrom", [{"configMapRef": {"name": "x"}}]), "envFrom"),
    ("secretKeyRef points to another Secret", _env("ci-listener-pat"), "secretKeyRef"),
    ("secretKeyRef points to another Pod's jit Secret", _env("jit-other-pod"), "secretKeyRef"),
    ("secretKeyRef name is only the jit- prefix", _env("jit-"), "secretKeyRef"),
    (
        "an initContainer's secretKeyRef is wrong",
        _init_container(
            env=[{"name": "X", "valueFrom": {"secretKeyRef": {"name": "pat", "key": "token"}}}]
        ),
        "secretKeyRef",
    ),
    ("the Pod has no seccompProfile", _pod_seccomp(None), "Pod-level seccompProfile"),
    (
        "the Pod has no securityContext",
        lambda p: p["spec"].pop("securityContext"),
        "Pod-level seccompProfile",
    ),
    (
        "the Pod's seccomp is Unconfined",
        _pod_seccomp({"type": "Unconfined"}),
        "Pod-level seccompProfile",
    ),
    ("the Pod's seccomp is Localhost", _pod_seccomp(LOCALHOST), "Pod-level seccompProfile"),
    (
        "the container's seccomp is Unconfined",
        _security("seccompProfile", {"type": "Unconfined"}),
        "container",
    ),
    ("the container's seccomp is Localhost", _security("seccompProfile", LOCALHOST), "container"),
    (
        "an initContainer's seccomp is Unconfined",
        _init_container(securityContext={"seccompProfile": {"type": "Unconfined"}}),
        "container",
    ),
    ("label component is missing", _label(None), "component: runner"),
    ("label component is not runner", _label("listener"), "component: runner"),
    ("no labels at all", lambda p: p["metadata"].pop("labels"), "component: runner"),
    ("label name is missing", _label(None, NAME_LABEL), "name: ci-runner"),
    ("label name is not ci-runner", _label("other", NAME_LABEL), "name: ci-runner"),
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
    """A Pod without app.kubernetes.io/name is not selected by the runner's NetworkPolicy, so its
    network is unrestricted."""
    failed = _failed_messages(_mutated(_label(None, NAME_LABEL)))
    assert any("app.kubernetes.io/name: ci-runner" in m for m in failed), failed


def test_the_admission_locks_every_label_the_runner_network_policy_selects() -> None:
    """Every key and value of the NetworkPolicy's podSelector must be enforced by admission when
    missing or different.

    Both templates are rendered and compared, with no hardcoded labels:
    if podSelector gains a key later and admission does not follow, this fails.
    """
    selector = _runner_network_policy_selector()
    print(f"the runner NetworkPolicy's podSelector has {len(selector)} labels")
    assert selector
    assert _failed_messages(_legal_pod()) == []
    assert {k: _legal_pod()["metadata"]["labels"].get(k) for k in selector} == selector
    unguarded = []
    for key, value in selector.items():
        if not _failed_messages(_mutated(_label(None, key))):
            unguarded.append(f"{key} is missing")
        if not _failed_messages(_mutated(_label(value + "-other", key))):
            unguarded.append(f"the value of {key} is not {value}")
    assert unguarded == [], unguarded


def test_a_pod_without_a_name_cannot_reference_any_jit_secret() -> None:
    """A generateName Pod has no metadata.name at CREATE: jit- plus an empty string does not match,
    so it is always rejected."""

    def nameless(pod: Doc) -> None:
        del pod["metadata"]["name"]

    assert any("secretKeyRef" in m for m in _failed_messages(_mutated(nameless)))


def test_a_container_without_its_own_seccomp_profile_inherits_the_pod_one() -> None:
    """When a container sets no seccompProfile it inherits the Pod-level RuntimeDefault; a container
    that explicitly sets RuntimeDefault is allowed too."""

    def drop(pod: Doc) -> None:
        del pod["spec"]["containers"][0]["securityContext"]["seccompProfile"]

    assert _failed_messages(_mutated(drop)) == []
    assert _failed_messages(_mutated(_init_container(securityContext={}))) == []


def test_the_golden_pod_pins_runtime_default_and_has_no_apparmor() -> None:
    """The Pod the listener really builds: both the Pod and the containers explicitly set
    RuntimeDefault, with no AppArmor field."""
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
    """cel-python is more lenient than real CEL when reading a missing field, so each check of an
    omittable field must be preceded by has()."""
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
# Contract with ci-scheduler (D9): the names admission checks match pod.go exactly
#
# The constants in pod.go decide what the Pod built by the listener looks like, and pod_test.go
# locks the result as a golden file.
# The admission rules hardcode the names of the label, ServiceAccount, PriorityClass and JIT Secret;
# if only one side is renamed,
# every Pod the listener builds is rejected, and that is visible only after deploying. This reads
# pod.go's constants and the golden file and lines the two sides up.
# ---------------------------------------------------------------------------

POD_GO = ROOT / "ci-scheduler" / "internal" / "kube" / "pod.go"
GOLDEN = ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod.golden.json"
GOLDEN_APPARMOR = (
    ROOT / "ci-scheduler" / "internal" / "kube" / "testdata" / "runner-pod-apparmor.golden.json"
)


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
    print(f"{len(consts)} string constants in pod.go")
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
    # Swapping the same Pod to another image gets it blocked: the pass above is not because the rule
    # is not looking
    assert _failed_messages(pod) != []


def test_the_policy_names_are_the_ones_pod_go_uses() -> None:
    consts = _pod_go_consts()
    text = json.dumps(_policy())
    # The runner's labels: app.kubernetes.io/component == runner, app.kubernetes.io/name ==
    # ci-runner
    for key, value in (("labelComponent", "componentValue"), ("labelName", "nameValue")):
        assert f"'{consts[key]}' in object.metadata.labels" in text
        assert f"object.metadata.labels['{consts[key]}'] == '{consts[value]}'" in text
    assert f"object.spec.serviceAccountName == '{consts['serviceAccount']}'" in text
    assert f"object.spec.priorityClassName == '{consts['priorityClass']}'" in text
    assert "'jit-' + object.metadata.name" in text
    # The PriorityClass in group_vars has the same name too (pod.go's comment: change group_vars
    # first, then that)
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
    """D9: the label prefix is gh-self-runner/, and the job environment variables are
    GH_SELF_RUNNER_*. Not one old name is left."""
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
    # The image's USER, group_vars and the Pod's runAsUser are the same uid
    uid = group_vars("github_runner.yml")["github_runner_uid"]
    assert pod["spec"]["securityContext"]["runAsUser"] == uid


def test_the_runner_network_policy_selects_the_pod_the_listener_builds() -> None:
    """If the NetworkPolicy cannot select the runner Pod, the runner has no network restriction at
    all, and nothing reports an error."""
    docs = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_variables())
    (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy"]
    selector = policy["spec"]["podSelector"]["matchLabels"]
    labels = _golden_pod()["metadata"]["labels"]
    assert selector
    assert {k: labels.get(k) for k in selector} == selector


# ---------------------------------------------------------------------------
# AppArmor (docs/prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md)
# ---------------------------------------------------------------------------


def _with_profile_pod(change: Any) -> Doc:
    pod = _legal_pod_with_profile()
    change(pod)
    return pod


def _pod_profile(value: Any) -> Any:
    def change(pod: Doc) -> None:
        if value is None:
            pod["spec"]["securityContext"].pop("appArmorProfile", None)
        else:
            pod["spec"]["securityContext"]["appArmorProfile"] = value

    return change


def _container_profile(value: Any) -> Any:
    def change(pod: Doc) -> None:
        pod["spec"]["containers"][0]["securityContext"]["appArmorProfile"] = value

    return change


def _init_profile(value: Any) -> Any:
    return _init_container(securityContext={"appArmorProfile": value})


def _annotation(value: str) -> Any:
    def change(pod: Doc) -> None:
        pod["metadata"].setdefault("annotations", {})[APPARMOR_ANNOTATION] = value

    return change


WITH_PROFILE_DENIED = [
    ("no appArmorProfile", _pod_profile(None), "Pod-level securityContext.appArmorProfile"),
    (
        "no securityContext",
        lambda p: p["spec"].pop("securityContext"),
        "Pod-level securityContext.appArmorProfile",
    ),
    (
        "Unconfined",
        _pod_profile({"type": "Unconfined"}),
        "Pod-level securityContext.appArmorProfile",
    ),
    (
        "RuntimeDefault",
        _pod_profile({"type": "RuntimeDefault"}),
        "Pod-level securityContext.appArmorProfile",
    ),
    (
        "Localhost other",
        _pod_profile({"type": "Localhost", "localhostProfile": "other"}),
        "Pod-level securityContext.appArmorProfile",
    ),
    (
        "Localhost without localhostProfile",
        _pod_profile({"type": "Localhost"}),
        "Pod-level securityContext.appArmorProfile",
    ),
    (
        "Localhost with a longer name",
        _pod_profile({"type": "Localhost", "localhostProfile": PROFILE + "-x"}),
        "Pod-level securityContext.appArmorProfile",
    ),
    ("container sets Localhost", _container_profile(LOCALHOST_PROFILE), "container"),
    ("container sets RuntimeDefault", _container_profile({"type": "RuntimeDefault"}), "container"),
    ("initContainer sets Localhost", _init_profile(LOCALHOST_PROFILE), "container"),
    ("initContainer sets Unconfined", _init_profile({"type": "Unconfined"}), "container"),
]


@pytest.mark.parametrize(
    ("label", "change", "expected"), WITH_PROFILE_DENIED, ids=[d[0] for d in WITH_PROFILE_DENIED]
)
def test_with_a_profile_the_pod_must_use_exactly_that_profile(
    label: str, change: Any, expected: str
) -> None:
    failed = _failed_messages(_with_profile_pod(change), **WITH_PROFILE)
    assert any(expected in m and "appArmorProfile" in m for m in failed), (label, failed)


WITHOUT_PROFILE_DENIED = [
    ("Pod sets Localhost", _pod_profile(LOCALHOST_PROFILE)),
    ("Pod sets RuntimeDefault", _pod_profile({"type": "RuntimeDefault"})),
    ("Pod sets Unconfined", _pod_profile({"type": "Unconfined"})),
    ("container sets Localhost", _container_profile(LOCALHOST_PROFILE)),
    ("container sets Unconfined", _container_profile({"type": "Unconfined"})),
    ("initContainer sets Localhost", _init_profile(LOCALHOST_PROFILE)),
    ("initContainer sets RuntimeDefault", _init_profile({"type": "RuntimeDefault"})),
]


@pytest.mark.parametrize(
    ("label", "change"), WITHOUT_PROFILE_DENIED, ids=[d[0] for d in WITHOUT_PROFILE_DENIED]
)
def test_without_a_profile_no_apparmor_field_is_allowed(label: str, change: Any) -> None:
    failed = _failed_messages(_mutated(change))
    assert any("appArmorProfile" in m and "must not" in m for m in failed), (label, failed)


@pytest.mark.parametrize("overrides", [{}, WITH_PROFILE], ids=["no profile", "with profile"])
@pytest.mark.parametrize("value", ["localhost/x", "unconfined", "runtime/default"])
def test_the_beta_apparmor_annotation_is_always_denied(
    overrides: dict[str, Any], value: str
) -> None:
    base = _legal_pod_with_profile() if overrides else _legal_pod()
    _annotation(value)(base)
    failed = _failed_messages(base, **overrides)
    assert any("container.apparmor.security.beta.kubernetes.io/" in m for m in failed), failed


def test_other_annotations_are_still_allowed() -> None:
    pod = _legal_pod()
    pod["metadata"]["annotations"] = {
        "gh-self-runner/job-repo": "x/y",
        "apparmor.example/other": "1",
    }
    assert _failed_messages(pod) == []
    pod = _legal_pod_with_profile()
    pod["metadata"]["annotations"] = {"gh-self-runner/job-repo": "x/y"}
    assert _failed_messages(pod, **WITH_PROFILE) == []


def test_the_legal_pods_pass_with_their_own_render_only() -> None:
    assert _failed_messages(_legal_pod()) == []
    assert _failed_messages(_legal_pod_with_profile(), **WITH_PROFILE) == []
    assert _failed_messages(_legal_pod_with_profile()) != []
    assert _failed_messages(_legal_pod(), **WITH_PROFILE) != []


def test_the_go_goldens_pass_only_the_matching_admission_render() -> None:
    plain = _golden_pod()
    profiled = json.loads(GOLDEN_APPARMOR.read_text(encoding="utf-8"))["pod"]
    image = plain["spec"]["containers"][0]["image"]
    assert _failed_messages(plain, github_runner_image=image) == []
    assert _failed_messages(profiled, github_runner_image=image, **WITH_PROFILE) == []
    assert _failed_messages(profiled, github_runner_image=image) != []
    assert _failed_messages(plain, github_runner_image=image, **WITH_PROFILE) != []
    assert profiled["spec"]["securityContext"]["appArmorProfile"] == LOCALHOST_PROFILE


def test_the_apparmor_paths_use_has_before_reading() -> None:
    plain = " ".join(v["expression"] for v in _policy()["spec"]["validations"])
    profiled = " ".join(v["expression"] for v in _policy(**WITH_PROFILE)["spec"]["validations"])
    for text, paths in (
        (plain, ["object.metadata.annotations", "object.spec.securityContext.appArmorProfile"]),
        (
            profiled,
            [
                "object.metadata.annotations",
                "object.spec.securityContext.appArmorProfile",
                "object.spec.securityContext.appArmorProfile.localhostProfile",
            ],
        ),
        (plain + profiled, ["c.securityContext.appArmorProfile"]),
    ):
        for path in paths:
            assert re.search(rf"has\({re.escape(path)}\)", text), path
