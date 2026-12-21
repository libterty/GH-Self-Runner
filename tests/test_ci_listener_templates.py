"""ci-listener and netpol templates: the listener's permissions, the Deployment, the quota sum,
and the NetworkPolicy.

Static checks only (parse after rendering). Whether kube-router really blocks, and whether the
listener can actually reach the kubelet's 10250,
can only be seen on the host (last point of docs/spec/ci-runner.md#separated-permissions).
"""

import ipaddress
import re
from typing import Any

from helpers import group_vars, pool_vars, render_docs

Doc = dict[str, Any]
TOOLS_IMAGE = "gh-self-runner-tools:0123456789ab"
NODE_IP = "192.0.2.10"
PAT_SHA256 = "0" * 64
# Reconcile Pod limits budget: what remains of the quota after 20 runners and the listener
RECONCILE_CPU_MILLICORES = 300
RECONCILE_MEMORY_MIB = 256


def _vars(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **pool_vars(),
        "github_runner_tools_image": TOOLS_IMAGE,
        "github_runner_image": "gh-self-runner-runner:2.338.2-0123456789ab",
        "github_runner_node_ip": NODE_IP,
        "github_runner_listener_pat_sha256": PAT_SHA256,
    }
    values.update(overrides)
    return values


def _listener(**overrides: Any) -> dict[str, Doc]:
    docs = render_docs("github_runner", "ci-listener.yaml.j2", **_vars(**overrides))
    kinds = [d["kind"] for d in docs]
    assert len(kinds) == len(set(kinds)), kinds
    return {d["kind"]: d for d in docs}


def _netpols(**overrides: Any) -> dict[str, Doc]:
    docs = render_docs("github_runner", "ci-runner-netpol.yaml.j2", **_vars(**overrides))
    return {d["metadata"]["name"]: d for d in docs}


def _verbs(role: Doc) -> dict[tuple[str, str], set[str]]:
    """(apiGroup, resource) -> verbs."""
    result: dict[tuple[str, str], set[str]] = {}
    for rule in role["rules"]:
        for group in rule["apiGroups"]:
            for resource in rule["resources"]:
                result.setdefault((group, resource), set()).update(rule["verbs"])
    return result


# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------


def test_the_new_variables_are_locked() -> None:
    values = group_vars("github_runner.yml")
    assert values["github_runner_tools_image_name"] == "gh-self-runner-tools"
    assert values["github_runner_tools_image_record"] == "ci-tools-image"
    assert values["github_runner_listener_uid"] == 65532
    assert values["github_runner_max_runners"] == 20
    assert values["github_runner_listener_resources"] == {
        "requests": {"cpu_millicores": 100, "memory_mib": 128, "ephemeral_storage_mib": 64},
        "limits": {"cpu_millicores": 200, "memory_mib": 256, "ephemeral_storage_mib": 128},
    }


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------


def test_every_object_is_in_the_runner_namespace_with_the_managed_by_label() -> None:
    for kind, doc in _listener().items():
        assert doc["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner", kind
        if kind in {"ClusterRole", "ClusterRoleBinding"}:
            assert "namespace" not in doc["metadata"]
        else:
            assert doc["metadata"]["namespace"] == "ci-runners", kind


def test_the_role_grants_exactly_the_expected_verbs() -> None:
    assert _verbs(_listener()["Role"]) == {
        ("", "pods"): {"get", "list", "watch", "create", "delete"},
        ("", "secrets"): {"create", "delete"},
        ("", "events"): {"create"},
    }


def test_the_role_has_no_subresources_wildcards_or_secret_reads() -> None:
    verbs = _verbs(_listener()["Role"])
    for (_group, resource), granted in verbs.items():
        assert "/" not in resource, (
            resource
        )  # no pods/exec, pods/attach, pods/log, pods/ephemeralcontainers
        assert "*" not in resource
        assert "*" not in granted
        assert not granted & {
            "update",
            "patch",
            "deletecollection",
            "impersonate",
            "escalate",
            "bind",
        }
    assert not verbs[("", "secrets")] & {"get", "list", "watch"}
    for rule in _listener()["Role"]["rules"]:
        assert (
            "resourceNames" not in rule
        )  # the JIT Secret's name differs each time, so the name cannot be locked


def test_the_cluster_role_only_reads_node_stats_and_never_nodes_proxy() -> None:
    verbs = _verbs(_listener()["ClusterRole"])
    assert verbs == {("", "nodes"): {"get"}, ("", "nodes/stats"): {"get"}}
    assert ("", "nodes/proxy") not in verbs


def test_both_bindings_bind_only_the_listener_service_account() -> None:
    docs = _listener()
    for kind, role_kind in (("RoleBinding", "Role"), ("ClusterRoleBinding", "ClusterRole")):
        binding = docs[kind]
        assert binding["roleRef"]["kind"] == role_kind
        assert binding["roleRef"]["name"] == docs[role_kind]["metadata"]["name"]
        assert binding["subjects"] == [
            {"kind": "ServiceAccount", "name": "ci-listener", "namespace": "ci-runners"}
        ]
    assert docs["ServiceAccount"]["metadata"]["name"] == "ci-listener"


# ---------------------------------------------------------------------------
# Deployment
# ---------------------------------------------------------------------------


def _pod_spec(**overrides: Any) -> Doc:
    return _listener(**overrides)["Deployment"]["spec"]["template"]["spec"]


def test_the_deployment_is_a_single_recreate_replica_with_the_contract_labels() -> None:
    deployment = _listener()["Deployment"]
    assert deployment["metadata"]["name"] == "ci-listener"
    spec = deployment["spec"]
    assert spec["replicas"] == 1
    # A RollingUpdate surge Pod exceeds the quota's 7 Pods
    assert spec["strategy"] == {"type": "Recreate"}
    expected = {
        "app.kubernetes.io/name": "ci-runner",
        "app.kubernetes.io/component": "listener",
    }
    assert spec["selector"]["matchLabels"] == expected
    labels = spec["template"]["metadata"]["labels"]
    assert expected.items() <= labels.items()


def test_the_pod_runs_non_root_with_the_listener_service_account() -> None:
    pod = _pod_spec()
    assert pod["serviceAccountName"] == "ci-listener"
    assert pod["automountServiceAccountToken"] is True  # it must reach the kube API
    assert pod["priorityClassName"] == "ci-runner-low"
    context = pod["securityContext"]
    assert context["runAsNonRoot"] is True
    assert context["runAsUser"] == context["runAsGroup"] == context["fsGroup"] == 65532
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    for forbidden in ("hostNetwork", "hostPID", "hostIPC"):
        assert not pod.get(forbidden)
    assert not [v for v in pod["volumes"] if "hostPath" in v]


def test_the_container_is_locked_down_and_runs_the_listener_binary() -> None:
    (container,) = _pod_spec()["containers"]
    assert container["name"] == "listener"
    assert container["image"] == TOOLS_IMAGE
    assert container["imagePullPolicy"] == "Never"
    assert container["command"] == ["/listener"]
    context = container["securityContext"]
    assert context["runAsNonRoot"] is True
    assert context["readOnlyRootFilesystem"] is True
    assert context["allowPrivilegeEscalation"] is False
    assert context["capabilities"] == {"drop": ["ALL"]}
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    assert not context.get("privileged")


def test_the_image_comes_from_the_variable() -> None:
    (container,) = _pod_spec(github_runner_tools_image="gh-self-runner-tools:other")["containers"]
    assert container["image"] == "gh-self-runner-tools:other"


def test_the_container_has_requests_and_limits_for_cpu_memory_and_ephemeral_storage() -> None:
    (container,) = _pod_spec()["containers"]
    assert container["resources"] == {
        "requests": {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "64Mi"},
        "limits": {"cpu": "200m", "memory": "256Mi", "ephemeral-storage": "128Mi"},
    }


def test_the_pat_is_mounted_as_a_read_only_file_from_its_own_secret_and_never_an_env_var() -> None:
    pod = _pod_spec()
    (container,) = pod["containers"]
    secrets = [v for v in pod["volumes"] if "secret" in v]
    assert len(secrets) == 1  # only one Secret volume: the listener's own PAT
    assert secrets[0]["secret"]["secretName"] == "ci-listener-pat"
    assert secrets[0]["secret"]["defaultMode"] == 0o440
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == secrets[0]["name"]]
    assert mount["readOnly"] is True
    assert "envFrom" not in container
    assert not any("PAT" in e["name"] or "TOKEN" in e["name"] for e in container.get("env", []))
    assert "ci-reconcile-pat" not in str(pod)


def test_the_writable_paths_are_a_small_emptydir_since_the_root_is_read_only() -> None:
    pod = _pod_spec()
    (container,) = pod["containers"]
    (tmp,) = [v for v in pod["volumes"] if "emptyDir" in v]
    assert tmp["emptyDir"]["sizeLimit"]
    assert {"name": tmp["name"], "mountPath": "/tmp"} in container["volumeMounts"]


def test_dns_uses_the_public_nameservers_like_the_runner_pods() -> None:
    pod = _pod_spec()
    assert pod["dnsPolicy"] == "None"
    assert pod["dnsConfig"]["nameservers"] == ["1.1.1.1", "8.8.8.8"]


# ---------------------------------------------------------------------------
# quota
# ---------------------------------------------------------------------------


def test_twenty_runners_plus_the_listener_and_the_probe_fit_the_quota() -> None:
    values = group_vars("github_runner.yml")
    runners = values["github_runner_max_runners"]
    runner_limits = values["github_runner_pod_resources"]["limits"]
    listener = values["github_runner_listener_resources"]["limits"]
    cpu = (
        runners * runner_limits["cpu_millicores"]
        + listener["cpu_millicores"]
        + RECONCILE_CPU_MILLICORES
    )
    memory = runners * runner_limits["memory_mib"] + listener["memory_mib"] + RECONCILE_MEMORY_MIB
    assert cpu <= values["github_runner_quota_cpu_millicores"] == 40500
    assert memory <= values["github_runner_quota_memory_mib"] == 41472
    # Pod count: 20 runners, 1 listener, 1 reconcile
    assert runners + 1 + 1 <= values["github_runner_quota_pods"] == 22


def test_the_listener_limits_leave_room_for_the_reconcile_pod() -> None:
    values = group_vars("github_runner.yml")
    runners = values["github_runner_max_runners"]
    left_cpu = values["github_runner_quota_cpu_millicores"] - runners * 2000
    left_memory = values["github_runner_quota_memory_mib"] - runners * 2048
    listener = values["github_runner_listener_resources"]["limits"]
    assert (left_cpu, left_memory) == (500, 512)
    assert listener["cpu_millicores"] + RECONCILE_CPU_MILLICORES <= left_cpu
    assert listener["memory_mib"] + RECONCILE_MEMORY_MIB <= left_memory


def test_the_listener_requests_never_exceed_its_limits() -> None:
    resources = group_vars("github_runner.yml")["github_runner_listener_resources"]
    for key, value in resources["requests"].items():
        assert value <= resources["limits"][key], key


# ---------------------------------------------------------------------------
# NetworkPolicy
# ---------------------------------------------------------------------------

LISTENER_SELECTOR = {
    "app.kubernetes.io/name": "ci-runner",
    "app.kubernetes.io/component": "listener",
}
RECONCILE_SELECTOR = {
    "app.kubernetes.io/name": "ci-runner",
    "app.kubernetes.io/component": "reconcile",
}


def _ports(rule: Doc) -> set[tuple[str, int]]:
    return {(p["protocol"], p["port"]) for p in rule["ports"]}


def _is_public_443(rule: Doc) -> bool:
    return any(t["ipBlock"]["cidr"] == "0.0.0.0/0" for t in rule["to"])


def test_only_the_listener_and_probe_policies_are_added() -> None:
    policies = _netpols()
    assert set(policies) == {"ci-listener-egress", "ci-reconcile-egress"}
    namespace_docs = render_docs("github_runner", "ci-runner-namespace.yaml.j2", **_vars())
    existing = [d for d in namespace_docs if d["kind"] == "NetworkPolicy"]
    assert [d["metadata"]["name"] for d in existing] == ["ci-runner-public-egress-only"]
    # The runner's one selects only component: runner, so it does not select the listener or the
    # reconcile
    runner_selector = existing[0]["spec"]["podSelector"]["matchLabels"]
    assert runner_selector["app.kubernetes.io/component"] == "runner"


def test_both_policies_select_their_own_pods_and_deny_all_ingress() -> None:
    policies = _netpols()
    for name, selector in (
        ("ci-listener-egress", LISTENER_SELECTOR),
        ("ci-reconcile-egress", RECONCILE_SELECTOR),
    ):
        doc = policies[name]
        assert doc["metadata"]["namespace"] == "ci-runners"
        assert doc["metadata"]["labels"]["gh-self-runner/managed-by"] == "gh-self-runner"
        assert doc["spec"]["podSelector"]["matchLabels"] == selector
        assert doc["spec"]["policyTypes"] == ["Ingress", "Egress"]
        assert "ingress" not in doc["spec"]  # an Ingress type with no rules blocks everything


def test_the_listener_reaches_the_kube_api_and_kubelet_on_the_node_ip_only() -> None:
    rules = _netpols()["ci-listener-egress"]["spec"]["egress"]
    (node_rule,) = [r for r in rules if r["to"] == [{"ipBlock": {"cidr": f"{NODE_IP}/32"}}]]
    assert _ports(node_rule) == {("TCP", 6443), ("TCP", 10250)}
    assert len(rules) == 3  # node, DNS, public 443, nothing else


def test_the_node_ip_comes_from_the_variable() -> None:
    rules = _netpols(github_runner_node_ip="198.51.100.7")["ci-listener-egress"]["spec"]["egress"]
    assert {"ipBlock": {"cidr": "198.51.100.7/32"}} in rules[0]["to"]


def test_the_listener_and_probe_resolve_dns_only_through_the_public_nameservers() -> None:
    for name in ("ci-listener-egress", "ci-reconcile-egress"):
        rules = _netpols()[name]["spec"]["egress"]
        (dns,) = [r for r in rules if _ports(r) == {("UDP", 53), ("TCP", 53)}]
        assert [t["ipBlock"]["cidr"] for t in dns["to"]] == ["1.1.1.1/32", "8.8.8.8/32"], name


def test_the_public_rule_is_443_only_and_excludes_every_private_network() -> None:
    denied = group_vars("github_runner.yml")["github_runner_denied_networks"]
    for name in ("ci-listener-egress", "ci-reconcile-egress"):
        rules = _netpols()[name]["spec"]["egress"]
        (public,) = [r for r in rules if _is_public_443(r)]
        assert _ports(public) == {("TCP", 443)}, name
        (target,) = public["to"]
        assert target["ipBlock"]["except"] == denied
    # A typical host IP is inside the excluded ranges: only the explicit rule reaches it, the public
    # one does not
    assert any(ipaddress.ip_address("192.168.1.10") in ipaddress.ip_network(n) for n in denied)


def test_the_reconcile_reaches_only_dns_and_public_443() -> None:
    rules = _netpols()["ci-reconcile-egress"]["spec"]["egress"]
    assert len(rules) == 2
    blob = str(rules)
    assert NODE_IP not in blob
    assert not re.search(r"\b(6443|10250)\b", blob)


def test_the_netpol_template_refuses_to_render_without_the_node_ip() -> None:
    """A missing node IP must make rendering fail, not quietly produce a bad value like "/32"."""
    values = _vars()
    del values["github_runner_node_ip"]
    try:
        render_docs("github_runner", "ci-runner-netpol.yaml.j2", **values)
    except Exception as error:
        assert error
    else:
        raise AssertionError("rendering succeeded without github_runner_node_ip")
