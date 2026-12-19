"""What the Loki, Grafana and Alloy charts render under the values in roles/observability_fs.

Storage is the filesystem (a local-path PVC), with no object storage and no S3 Secret at all.
Alloy only collects Pod logs and sends them to Loki: no OTLP, no metric scraping.
The tests helm pull the versions pinned in versions.yml into a temp directory (verifying sha256),
then helm template.
They need helm and the internet: when helm is missing or the pull fails locally they skip, and on CI
(CI=true) a missing helm or failed pull fails,
since a skipped render test cannot count as a pass. Alloy's config is also syntax-checked with
`alloy validate`, under the same rule (it needs docker
and the internet to pull the alloy image).
"""

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import GROUP_VARS, ROLES, group_vars, render_docs, render_template

if shutil.which("helm") is None:
    if os.environ.get("CI"):
        pytest.fail(
            "helm is not available on CI, so the render tests cannot count as passed.",
            pytrace=False,
        )
    pytest.skip(
        "helm is not available, skipping the render tests of the observability charts.",
        allow_module_level=True,
    )

Doc = dict[str, Any]
RELEASES = ["loki", "grafana", "alloy"]
NAMESPACE = "monitoring"


def _unavailable(reason: str) -> None:
    if os.environ.get("CI"):
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


def _variables() -> dict[str, Any]:
    return {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
    }


@pytest.fixture(scope="session")
def charts(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """helm pull a pinned version; a sha256 that differs from versions.yml always fails (locally or
    on CI)."""
    directory = tmp_path_factory.mktemp("lgtm-charts")
    pinned = group_vars("versions.yml")["lgtm_charts"]
    found: dict[str, Path] = {}
    for release in RELEASES:
        chart = pinned[release]
        pulled = subprocess.run(
            [
                "helm",
                "pull",
                chart["name"],
                "--repo",
                chart["repo"],
                "--version",
                chart["version"],
                "--destination",
                str(directory),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        if pulled.returncode != 0:
            _unavailable(f"helm pull {chart['name']} failed: {pulled.stderr.strip()}")
        path = directory / f"{chart['name']}-{chart['version']}.tgz"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == chart["sha256"], (
            f"the sha256 of {path.name} differs from versions.yml"
        )
        found[release] = path
    return found


class Rendered:
    def __init__(self, values: dict[str, Any], docs: list[Doc], text: str) -> None:
        self.values = values
        self.docs = docs
        self.text = text

    def kind(self, kind: str) -> list[Doc]:
        return [d for d in self.docs if d["kind"] == kind]

    def named(self, kind: str, name: str) -> Doc:
        (found,) = [d for d in self.kind(kind) if d["metadata"]["name"] == name]
        return found


@pytest.fixture(scope="session")
def rendered(
    charts: dict[str, Path], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, Rendered]:
    directory = tmp_path_factory.mktemp("lgtm-values")
    result: dict[str, Rendered] = {}
    for release in RELEASES:
        text = render_template("observability_fs", f"{release}.yaml.j2", **_variables())
        values = yaml.safe_load(text)
        values_file = directory / f"{release}.yaml"
        values_file.write_text(text, encoding="utf-8")
        run = subprocess.run(
            [
                "helm",
                "template",
                release,
                str(charts[release]),
                "--namespace",
                NAMESPACE,
                "--values",
                str(values_file),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert run.returncode == 0, f"{release}: {run.stderr}"
        docs = [d for d in yaml.safe_load_all(run.stdout) if d]
        result[release] = Rendered(values, docs, run.stdout)
    return result


def _pod_specs(docs: list[Doc]) -> Iterator[tuple[Doc, dict[str, Any]]]:
    for doc in docs:
        if doc["kind"] in {"Deployment", "StatefulSet", "DaemonSet"}:
            yield doc, doc["spec"]["template"]["spec"]
        elif doc["kind"] == "Pod":
            yield doc, doc["spec"]


def _containers(docs: list[Doc]) -> Iterator[dict[str, Any]]:
    for _, spec in _pod_specs(docs):
        yield from spec.get("containers", [])
        yield from spec.get("initContainers", [])


# ---------------------------------------------------------------------------
# No object storage
# ---------------------------------------------------------------------------

# Case-insensitive. \bs3\b catches the word s3 (not hashes like sha256, nor ss3x sandwiched between
# letters and digits)
FORBIDDEN = re.compile(
    r"\bs3\b|seaweed|s3_access_key|s3_secret|access_key_id|secret_access_key|aws_access|"
    r"s3forcepathstyle|bucket_lookup_type",
    re.IGNORECASE,
)


def test_forbidden_words_do_not_match_ordinary_text() -> None:
    for harmless in ("sha256:abc", "ss3x", "class3", "pods3-0", "access-mode", "s3cret-less"):
        assert not FORBIDDEN.search(harmless), harmless
    for hit in (
        "S3_ACCESS_KEY_ID",
        "backend: s3",
        "SeaweedFS",
        "endpoint: s3.local",
        "secret_access_key",
    ):
        assert FORBIDDEN.search(hit), hit


def _storage_hits(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.splitlines()
        if not line.lstrip().startswith("#") and FORBIDDEN.search(line)
    ]


@pytest.mark.parametrize("release", RELEASES)
def test_nothing_rendered_mentions_object_storage(
    rendered: dict[str, Rendered], release: str
) -> None:
    assert _storage_hits(rendered[release].text) == []


@pytest.mark.parametrize("release", RELEASES)
def test_no_secret_is_rendered_for_object_storage(
    rendered: dict[str, Rendered], release: str
) -> None:
    for secret in rendered[release].kind("Secret"):
        data = {**secret.get("data", {}), **secret.get("stringData", {})}
        assert not FORBIDDEN.search(secret["metadata"]["name"] + " " + " ".join(data)), secret[
            "metadata"
        ]["name"]


def test_the_role_templates_do_not_mention_object_storage_either() -> None:
    root = ROLES / "observability_fs"
    files = [p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    assert len(files) >= 6
    for path in files:
        text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        assert not FORBIDDEN.search(code), path.name


# ---------------------------------------------------------------------------
# Images: tag plus digest, matching images.yml
# ---------------------------------------------------------------------------

IMAGE = re.compile(r"^[a-z0-9.-]+(/[a-z0-9._-]+)+(:[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
# Images with only a digest and no tag: the chart puts the tag into a label, and tag plus digest
# would make the label invalid
DIGEST_ONLY = {"docker.io/grafana/alloy"}


def _expected_image(item: dict[str, str]) -> str:
    repo = item["ref"].rpartition(":")[0]
    return f"{repo}@{item['digest']}" if repo in DIGEST_ONLY else f"{item['ref']}@{item['digest']}"


def test_every_image_in_every_chart_is_a_tag_plus_digest(rendered: dict[str, Rendered]) -> None:
    images = [c["image"] for r in rendered.values() for c in _containers(r.docs)]
    assert len(images) >= 4, "no container found, the walk may be wrong"
    for image in images:
        assert IMAGE.match(image), image


# k8s label values: at most 63 characters, only alphanumerics, -, _, ., starting and ending with an
# alphanumeric (may be an empty string).
# helm template does not check this, only the API server rejects it: the Alloy chart uses image.tag
# as app.kubernetes.io/version,
# and when the tag field is written as tag@digest the whole install is rejected (seen in an earlier
# deploy)
LABEL_VALUE = re.compile(r"^(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?$")


def _labels(node: Any) -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"labels", "matchLabels"} and isinstance(value, dict):
                yield from ((k, str(v)) for k, v in value.items())
            else:
                yield from _labels(value)
    elif isinstance(node, list):
        for item in node:
            yield from _labels(item)


def test_every_rendered_label_value_is_valid(rendered: dict[str, Rendered]) -> None:
    labels = [(release, k, v) for release, r in rendered.items() for k, v in _labels(r.docs)]
    bad = [(release, k, v) for release, k, v in labels if len(v) > 63 or not LABEL_VALUE.match(v)]
    print(f"checked {len(labels)} labels, {len(bad)} invalid")
    assert len(labels) > 20, "no label found, the walk may be wrong"
    assert bad == []


def test_the_rendered_images_are_exactly_the_ones_images_yml_pins(
    rendered: dict[str, Rendered],
) -> None:
    pinned = {_expected_image(i) for i in group_vars("images.yml")["lgtm_images"]}
    used = {c["image"] for r in rendered.values() for c in _containers(r.docs)}
    # One too few: the Pod gets stuck at ErrImageNeverPull; one too many: an image that is never
    # used is packed
    assert used == pinned


def test_no_container_pulls_from_a_registry(rendered: dict[str, Rendered]) -> None:
    for release, result in rendered.items():
        for container in _containers(result.docs):
            assert container.get("imagePullPolicy") == "Never", (release, container["name"])


# ---------------------------------------------------------------------------
# Loki, Grafana
# ---------------------------------------------------------------------------


def _loki_config(rendered: dict[str, Rendered]) -> dict[str, Any]:
    docs = [*rendered["loki"].kind("ConfigMap"), *rendered["loki"].kind("Secret")]
    (config,) = [d for d in docs if d["metadata"]["name"] == "loki"]
    text = (
        config["data"]["config.yaml"] if "data" in config else config["stringData"]["config.yaml"]
    )
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


def test_loki_uses_the_filesystem_and_keeps_logs_for_720_hours(
    rendered: dict[str, Rendered],
) -> None:
    config = _loki_config(rendered)
    assert config["common"]["storage"].keys() == {"filesystem"}
    assert {c["object_store"] for c in config["schema_config"]["configs"]} == {"filesystem"}
    assert config["limits_config"]["retention_period"] == "720h"
    assert config["compactor"]["retention_enabled"] is True
    assert config["compactor"]["delete_request_store"] == "filesystem"
    assert config["auth_enabled"] is False


def test_loki_and_grafana_use_local_path_volumes_not_host_paths(
    rendered: dict[str, Rendered],
) -> None:
    for release in ("loki", "grafana"):
        classes = [
            t["spec"].get("storageClassName")
            for d in [*rendered[release].kind("StatefulSet"), *rendered[release].kind("Deployment")]
            for t in d["spec"].get("volumeClaimTemplates", [])
        ] + [
            d["spec"].get("storageClassName")
            for d in rendered[release].kind("PersistentVolumeClaim")
        ]
        assert classes, release
        assert set(classes) == {"local-path"}, release
        for _, spec in _pod_specs(rendered[release].docs):
            assert not [v for v in spec.get("volumes", []) if "hostPath" in v], release


def test_nothing_in_the_three_charts_opens_an_ingress(rendered: dict[str, Rendered]) -> None:
    for release, result in rendered.items():
        assert result.kind("Ingress") == [], release
        assert result.kind("IngressRoute") == [], release
    for service in (s for r in rendered.values() for s in r.kind("Service")):
        assert service["spec"].get("type", "ClusterIP") == "ClusterIP", service["metadata"]["name"]


def test_grafana_reads_its_admin_password_from_the_secret_not_from_values(
    rendered: dict[str, Rendered],
) -> None:
    grafana = rendered["grafana"]
    assert "adminPassword" not in grafana.values
    secret_name = _variables()["lgtm_grafana_secret"]
    (deployment,) = grafana.kind("Deployment")
    env = [
        e for c in deployment["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])
    ]
    refs = {
        e["name"]: e["valueFrom"]["secretKeyRef"]
        for e in env
        if "valueFrom" in e and "secretKeyRef" in e["valueFrom"]
    }
    assert refs["GF_SECURITY_ADMIN_PASSWORD"] == {"name": secret_name, "key": "admin-password"}
    # The chart does not produce the admin Secret itself (Ansible generates that Secret with a
    # random value)
    assert [d for d in grafana.kind("Secret") if d["metadata"]["name"] == secret_name] == []


def test_grafana_has_only_the_loki_datasource(rendered: dict[str, Rendered]) -> None:
    (config,) = [
        d for d in rendered["grafana"].kind("ConfigMap") if "datasources.yaml" in d.get("data", {})
    ]
    sources = {
        s["name"]: s["url"]
        for s in yaml.safe_load(config["data"]["datasources.yaml"])["datasources"]
    }
    assert sources == {"Loki": "http://loki.monitoring.svc.cluster.local:3100"}


# ---------------------------------------------------------------------------
# Alloy's RBAC and ports
# ---------------------------------------------------------------------------


def test_alloy_can_only_read_pods(rendered: dict[str, Rendered]) -> None:
    """A Pod's get, list, watch (discovery). No nodes, no secrets."""
    alloy = rendered["alloy"]
    (role,) = alloy.kind("ClusterRole")
    granted = {
        (group, resource, verb)
        for rule in role["rules"]
        for group in rule["apiGroups"]
        for resource in rule["resources"]
        for verb in rule["verbs"]
    }
    assert granted == {("", "pods", verb) for verb in ("get", "list", "watch")}
    assert alloy.kind("Role") == []


def test_alloy_opens_no_otlp_port(rendered: dict[str, Rendered]) -> None:
    ports = {
        p["port"] for s in rendered["alloy"].kind("Service") for p in s["spec"].get("ports", [])
    }
    assert not {4317, 4318} & ports


# ---------------------------------------------------------------------------
# Alloy's config
# ---------------------------------------------------------------------------


def _alloy_config(rendered: dict[str, Rendered]) -> str:
    config = rendered["alloy"].named("ConfigMap", "alloy")
    return str(config["data"]["config.alloy"])


def _block(config: str, header: str) -> str:
    """Extract a whole `header { ... }` block (matching braces)."""
    start = config.index(header)
    depth = 0
    for index in range(config.index("{", start), len(config)):
        depth += {"{": 1, "}": -1}.get(config[index], 0)
        if depth == 0:
            return config[start : index + 1]
    raise AssertionError(f"the braces of {header} do not match")


def test_alloy_only_ships_pod_logs_to_loki(rendered: dict[str, Rendered]) -> None:
    """The config has only the log path: no OTLP, no metric scrape or remote_write."""
    config = _alloy_config(rendered)
    code = "\n".join(line for line in config.splitlines() if not line.lstrip().startswith("//"))
    for absent in ("otelcol.", "prometheus.", "mimir", "tempo"):
        assert absent not in code, absent
    components = re.findall(r"^\s*([a-z_]+\.[a-z_.]+)\s+\"", code, re.MULTILINE)
    assert sorted(components) == sorted(
        [
            "discovery.kubernetes",
            "discovery.relabel",
            "local.file_match",
            "loki.source.file",
            "loki.process",
            "loki.write",
        ]
    )


def test_the_cri_stage_is_the_only_log_processing(rendered: dict[str, Rendered]) -> None:
    process = _block(_alloy_config(rendered), 'loki.process "pod_logs"')
    assert "stage.cri" in process
    assert re.findall(r"stage\.\w+", process) == ["stage.cri"]


def test_logs_are_read_from_var_log_pods_and_sent_to_loki(rendered: dict[str, Rendered]) -> None:
    config = _alloy_config(rendered)
    assert "/var/log/pods/" in config
    assert "loki.monitoring.svc.cluster.local:3100/loki/api/v1/push" in config
    (daemonset,) = rendered["alloy"].kind("DaemonSet")
    spec = daemonset["spec"]["template"]["spec"]
    # Logs mount only /var/log/pods, not the whole /var/log; plus Alloy's own storage path
    host_paths = [v["hostPath"]["path"] for v in spec["volumes"] if "hostPath" in v]
    assert sorted(host_paths) == sorted(["/var/log/pods", _variables()["lgtm_alloy_storage_dir"]])
    (agent,) = [c for c in spec["containers"] if c["name"] == "alloy"]
    mounts = {m["mountPath"]: m for m in agent["volumeMounts"]}
    assert mounts["/var/log/pods"]["readOnly"] is True
    assert "/var/log" not in mounts


def _alloy_validate(config: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    image = "docker.io/grafana/alloy:v1.22.0"
    pinned = next(i for i in group_vars("images.yml")["lgtm_images"] if "/alloy:" in i["ref"])
    assert pinned["ref"] == image
    path = tmp_path / "config.alloy"
    path.write_text(config, encoding="utf-8")
    return subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tmp_path}:/w:ro", image, "validate", "/w/config.alloy"],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )


@pytest.fixture(scope="module")
def alloy_validator(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Any]:
    if shutil.which("docker") is None:
        _unavailable(
            "docker is not available, so the config syntax cannot be checked with alloy validate."
        )
    probe = subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=60)
    if probe.returncode != 0:
        _unavailable(
            "the docker daemon is not running, "
            "so the config syntax cannot be checked with alloy validate."
        )
    directory = tmp_path_factory.mktemp("alloy")

    def run(config: str) -> subprocess.CompletedProcess[str]:
        return _alloy_validate(config, directory)

    return run


def test_alloy_accepts_the_config(
    rendered: dict[str, Rendered], alloy_validator: Callable[[str], Any]
) -> None:
    result = alloy_validator(_alloy_config(rendered))
    if "Unable to find image" in result.stderr and "failed" in result.stderr:
        _unavailable(f"cannot pull the alloy image: {result.stderr.strip()}")
    assert result.returncode == 0, result.stdout + result.stderr


def test_alloy_validate_rejects_a_broken_config(alloy_validator: Callable[[str], Any]) -> None:
    """Negative control: validate really rejects errors and does not always return 0."""
    result = alloy_validator('prometheus.scrape "x" {\n  not_a_field = 1\n}\n')
    if "Unable to find image" in result.stderr and "failed" in result.stderr:
        _unavailable(f"cannot pull the alloy image: {result.stderr.strip()}")
    assert result.returncode != 0


def test_the_replacements_only_use_the_dollar_digit_form(rendered: dict[str, Rendered]) -> None:
    config = _alloy_config(rendered)
    replacements = re.findall(r'replacement\s*=\s*"([^"]*)"', config)
    assert replacements
    for replacement in replacements:
        assert not re.search(r"\$\{", replacement), replacement


# ---------------------------------------------------------------------------
# Turn off usage statistics reporting
# ---------------------------------------------------------------------------


def test_alloy_reporting_is_disabled(rendered: dict[str, Rendered]) -> None:
    (daemonset,) = rendered["alloy"].kind("DaemonSet")
    (agent,) = [
        c for c in daemonset["spec"]["template"]["spec"]["containers"] if c["name"] == "alloy"
    ]
    assert "--disable-reporting" in agent["args"]


def test_loki_analytics_are_off(rendered: dict[str, Rendered]) -> None:
    assert _loki_config(rendered)["analytics"]["reporting_enabled"] is False


def test_grafana_reporting_and_update_checks_are_off(rendered: dict[str, Rendered]) -> None:
    (config,) = [
        d for d in rendered["grafana"].kind("ConfigMap") if "grafana.ini" in d.get("data", {})
    ]
    ini = config["data"]["grafana.ini"]
    for key in ("reporting_enabled", "check_for_updates", "check_for_plugin_updates"):
        assert re.search(rf"^{key}\s*=\s*false$", ini, re.MULTILINE), key


# ---------------------------------------------------------------------------
# Write limits (an estimate, kept in group_vars)
# ---------------------------------------------------------------------------


def test_loki_has_ingestion_limits(rendered: dict[str, Rendered]) -> None:
    limits = _loki_config(rendered)["limits_config"]
    expected = group_vars("lgtm.yml")["lgtm_limits"]["loki"]
    assert expected.keys() >= {
        "ingestion_rate_mb",
        "ingestion_burst_size_mb",
        "per_stream_rate_limit",
        "per_stream_rate_limit_burst",
    }
    for key, value in expected.items():
        assert limits[key] == value, key


def test_the_limits_are_marked_as_guesses_next_to_the_numbers() -> None:
    text = (GROUP_VARS / "lgtm.yml").read_text(encoding="utf-8")
    before = text[: text.index("lgtm_limits:")]
    assert "guess" in before.splitlines()[-1] or "guess" in "\n".join(before.splitlines()[-4:])


# ---------------------------------------------------------------------------
# Alloy's securityContext and mounts
# ---------------------------------------------------------------------------


def _agent(rendered: dict[str, Rendered]) -> dict[str, Any]:
    (daemonset,) = rendered["alloy"].kind("DaemonSet")
    (agent,) = [
        c for c in daemonset["spec"]["template"]["spec"]["containers"] if c["name"] == "alloy"
    ]
    return agent


def test_alloy_drops_everything_it_does_not_need(rendered: dict[str, Rendered]) -> None:
    context = _agent(rendered)["securityContext"]
    assert context["allowPrivilegeEscalation"] is False
    assert context["capabilities"] == {"drop": ["ALL"]}
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    assert context["readOnlyRootFilesystem"] is True
    assert not context.get("privileged")


# Where --storage.path is in the container (the chart's default). loki.source.file's positions are
# under it.
# It must not be under the image's /var/lib/alloy: that layer is only for the alloy user in the
# image, and Alloy runs as root with all
# capabilities dropped, so it cannot get in, mkdir fails at startup, and it ends in CrashLoopBackOff
# (seen in an earlier deploy). /tmp is 1777.
ALLOY_STORAGE = "/tmp/alloy"


def test_alloy_storage_path_sits_under_a_directory_root_can_enter_without_capabilities() -> None:
    assert ALLOY_STORAGE.startswith("/tmp/")
    assert not ALLOY_STORAGE.startswith("/var/lib/alloy")


def test_alloy_keeps_its_storage_path_on_the_host(rendered: dict[str, Rendered]) -> None:
    """loki.source.file's positions are under --storage.path; with an emptyDir they are cleared when
    the Pod is recreated,
    and Alloy rereads every Pod's logs from the start, with the old ones rejected by Loki as entry
    too far behind."""
    spec = _pod_spec(rendered)
    agent = _agent(rendered)
    assert f"--storage.path={ALLOY_STORAGE}" in agent["args"]
    mount = next(m for m in agent["volumeMounts"] if m["mountPath"] == ALLOY_STORAGE)
    assert not mount.get("readOnly")
    volume = next(v for v in spec["volumes"] if v["name"] == mount["name"])
    assert volume["hostPath"] == {
        "path": _variables()["lgtm_alloy_storage_dir"],
        "type": "Directory",
    }
    assert not [v for v in spec["volumes"] if "emptyDir" in v]


def test_alloy_writes_only_to_its_storage_path(rendered: dict[str, Rendered]) -> None:
    writable = [m["mountPath"] for m in _agent(rendered)["volumeMounts"] if not m.get("readOnly")]
    assert set(writable) <= {ALLOY_STORAGE, "/etc/alloy"}
    assert ALLOY_STORAGE in writable


def test_the_alloy_storage_directory_is_under_the_repo_prefix() -> None:
    lgtm = group_vars("lgtm.yml")
    assert lgtm["lgtm_alloy_storage_dir"] == "/var/lib/gh-self-runner-lgtm/alloy"


def _pod_spec(rendered: dict[str, Rendered]) -> dict[str, Any]:
    (daemonset,) = rendered["alloy"].kind("DaemonSet")
    return dict(daemonset["spec"]["template"]["spec"])


def test_every_host_path_but_the_storage_path_is_mounted_read_only(
    rendered: dict[str, Rendered],
) -> None:
    spec = _pod_spec(rendered)
    host_volumes = {v["name"]: v["hostPath"]["path"] for v in spec["volumes"] if "hostPath" in v}
    mounts = [
        m
        for container in spec["containers"] + spec.get("initContainers", [])
        for m in container.get("volumeMounts", [])
        if m["name"] in host_volumes
    ]
    writable = [m["mountPath"] for m in mounts if m.get("readOnly") is not True]
    print(f"host directory mounts: {len(mounts)}, writable: {len(writable)}: {writable}")
    assert len(mounts) == 2
    # The only writable host directory is Alloy's storage path (positions)
    assert writable == [ALLOY_STORAGE]
    propagations = {m.get("mountPropagation", "None") for m in mounts}
    assert "Bidirectional" not in propagations


def test_alloy_still_runs_in_its_own_network_and_pid_namespaces(
    rendered: dict[str, Rendered],
) -> None:
    spec = _pod_spec(rendered)
    for field in ("hostNetwork", "hostPID", "hostIPC"):
        assert not spec.get(field), field


# ---------------------------------------------------------------------------
# Grafana's sidecar: CI dashboards and alert rules are put into ConfigMaps by the github_runner
# role,
# and observability carries no CI content
# ---------------------------------------------------------------------------

SIDECARS = {"grafana-init-sc-dashboard": 8084, "grafana-init-sc-alerts": 8081}


def _grafana_pod(rendered: dict[str, Rendered]) -> dict[str, Any]:
    (deployment,) = rendered["grafana"].kind("Deployment")
    return dict(deployment["spec"]["template"]["spec"])


def _env(container: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e for e in container.get("env", [])}


def test_the_grafana_values_carry_no_ci_content(rendered: dict[str, Rendered]) -> None:
    """CI content is not in the values: no alerting, dashboardsConfigMaps or dashboardProviders."""
    values = rendered["grafana"].values
    for key in ("alerting", "dashboardsConfigMaps", "dashboardProviders"):
        assert key not in values, key
    for config in rendered["grafana"].kind("ConfigMap"):
        assert "ci-runner" not in " ".join(config.get("data", {})), config["metadata"]["name"]


def test_both_sidecars_are_native_sidecars_and_there_is_no_second_copy(
    rendered: dict[str, Rendered],
) -> None:
    """initDashboards and initAlerts plus restartPolicy: Always: finish syncing before Grafana
    starts.

    In init mode the chart no longer renders the ordinary sidecar container, so each sidecar appears
    only once.
    """
    spec = _grafana_pod(rendered)
    init = {c["name"]: c for c in spec["initContainers"]}
    assert set(init) == set(SIDECARS)
    for name in SIDECARS:
        assert init[name]["restartPolicy"] == "Always", name
    assert [c["name"] for c in spec["containers"]] == ["grafana"]
    all_names = [c["name"] for c in [*spec["initContainers"], *spec["containers"]]]
    assert len(all_names) == len(set(all_names))
    assert not [n for n in all_names if "-sc-" in n and "-init-sc-" not in n]


@pytest.mark.parametrize(("name", "port"), sorted(SIDECARS.items()))
def test_each_native_sidecar_has_a_startup_probe_on_its_own_health_port(
    rendered: dict[str, Rendered], name: str, port: int
) -> None:
    init = {c["name"]: c for c in _grafana_pod(rendered)["initContainers"]}[name]
    probe = init["startupProbe"]["httpGet"]
    assert probe["path"] == "/healthz"
    assert int(probe["port"]) == port
    # The probe's port is the same as the health port the sidecar opens itself (the chart takes the
    # value from startupProbe to set HEALTH_PORT)
    assert int(_env(init)["HEALTH_PORT"]["value"]) == port


@pytest.mark.parametrize("name", sorted(SIDECARS))
def test_each_native_sidecar_gets_five_minutes_to_start(
    rendered: dict[str, Rendered], name: str
) -> None:
    """local's sidecar image is amd64 and runs under Rosetta, and the Python cold start
    measured over 2 minutes (2026-12-18).

    Native sidecars start one after another, and with too short a grace period the kubelet kills it
    before the sync finishes,
    and Grafana's release gets stuck with it.
    """
    init = {c["name"]: c for c in _grafana_pod(rendered)["initContainers"]}[name]
    probe = init["startupProbe"]
    assert probe["periodSeconds"] * probe["failureThreshold"] >= 300


def test_the_sidecars_have_the_names_github_runner_checks_for(
    rendered: dict[str, Rendered],
) -> None:
    runner = group_vars("github_runner.yml")
    (deployment,) = rendered["grafana"].kind("Deployment")
    assert deployment["metadata"]["name"] == runner["github_runner_grafana_deployment"]
    assert {c["name"] for c in _grafana_pod(rendered)["initContainers"]} == {
        runner["github_runner_grafana_dashboard_sidecar"],
        runner["github_runner_grafana_alerts_sidecar"],
    }


def test_the_sidecars_only_collect_the_labelled_configmaps_of_the_monitoring_namespace(
    rendered: dict[str, Rendered],
) -> None:
    lgtm = group_vars("lgtm.yml")
    labels = {
        "grafana-init-sc-dashboard": lgtm["lgtm_grafana_dashboard_label"],
        "grafana-init-sc-alerts": lgtm["lgtm_grafana_alert_label"],
    }
    assert labels["grafana-init-sc-dashboard"] != labels["grafana-init-sc-alerts"]
    for container in _grafana_pod(rendered)["initContainers"]:
        env = _env(container)
        assert env["RESOURCE"]["value"] == "configmap", container["name"]
        assert env["LABEL"]["value"] == labels[container["name"]], container["name"]
        assert env["LABEL_VALUE"]["value"] == "true", container["name"]
        assert env["NAMESPACE"]["value"] == NAMESPACE, container["name"]


def test_the_alerts_sidecar_can_reload_grafana_with_the_admin_secret(
    rendered: dict[str, Rendered],
) -> None:
    """The chart's init-style alerts sidecar has no REQ_URL or credentials (only the ordinary
    one has them); without adding them, new rules and
    deleteRules take effect only after Grafana restarts. The added credentials are likewise read
    from the admin Secret and not written into values."""
    secret = group_vars("lgtm.yml")["lgtm_grafana_secret"]
    init = {c["name"]: c for c in _grafana_pod(rendered)["initContainers"]}
    for name in SIDECARS:
        env = _env(init[name])
        assert env["REQ_URL"]["value"].startswith("http://localhost:3000/api/admin/provisioning/")
        assert env["REQ_METHOD"]["value"] == "POST"
        refs = {
            key: env[key]["valueFrom"]["secretKeyRef"] for key in ("REQ_USERNAME", "REQ_PASSWORD")
        }
        assert refs == {
            "REQ_USERNAME": {"name": secret, "key": "admin-user"},
            "REQ_PASSWORD": {"name": secret, "key": "admin-password"},
        }, name
        assert "value" not in env["REQ_PASSWORD"], name
    assert "dashboards/reload" in _env(init["grafana-init-sc-dashboard"])["REQ_URL"]["value"]
    assert "alerting/reload" in _env(init["grafana-init-sc-alerts"])["REQ_URL"]["value"]


def test_the_sidecars_run_as_guaranteed_containers_that_never_pull(
    rendered: dict[str, Rendered],
) -> None:
    expected = group_vars("lgtm.yml")["lgtm_resources"]["grafana_sidecar"]
    for container in _grafana_pod(rendered)["initContainers"]:
        assert container["resources"] == expected, container["name"]
        assert container["imagePullPolicy"] == "Never", container["name"]
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["readOnlyRootFilesystem"] is True


def _grants(rules: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    return {
        (group, resource, verb)
        for rule in rules
        for group in rule.get("apiGroups", [""])
        for resource in rule.get("resources", [])
        for verb in rule.get("verbs", [])
    }


def _sidecar_role() -> dict[str, Any]:
    (role,) = render_docs("observability_fs", "grafana-sidecar-rbac.yaml.j2", **_variables())
    return role


def test_the_sidecar_role_only_reads_configmaps_in_the_monitoring_namespace() -> None:
    role = _sidecar_role()
    assert role["kind"] == "Role"
    assert role["metadata"]["namespace"] == NAMESPACE
    assert role["metadata"]["name"] == group_vars("lgtm.yml")["lgtm_grafana_sidecar_role"]
    assert _grants(role["rules"]) == {("", "configmaps", verb) for verb in ("get", "list", "watch")}


def test_grafana_service_account_is_granted_no_access_to_secrets_anywhere(
    rendered: dict[str, Rendered],
) -> None:
    """The ClusterRole and Role the chart creates itself both carry configmaps plus secrets: use our
    own Role instead.

    What is to be blocked is the whole rendered RBAC: no ClusterRole or ClusterRoleBinding, the only
    binding points to the Role that reads
    configmaps only, and no rule has secrets (including wildcards).
    """
    docs = rendered["grafana"].docs
    role = _sidecar_role()
    service_account = rendered["grafana"].named("ServiceAccount", "grafana")["metadata"]["name"]

    assert rendered["grafana"].kind("ClusterRole") == []
    assert rendered["grafana"].kind("ClusterRoleBinding") == []
    assert rendered["grafana"].kind("Role") == []
    (binding,) = rendered["grafana"].kind("RoleBinding")
    assert [(s["kind"], s["name"]) for s in binding["subjects"]] == [
        ("ServiceAccount", service_account)
    ]
    assert binding["roleRef"]["kind"] == "Role"
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["metadata"]["namespace"] == NAMESPACE

    # Bindings and roles together: the permissions Grafana's ServiceAccount gets are exactly these
    granted = _grants(role["rules"])
    print(f"Grafana's ServiceAccount gets {len(granted)} permissions: {sorted(granted)}")
    assert granted
    assert not [g for g in granted if g[1] in {"secrets", "*"} or g[2] == "*"]
    # Scan the whole render: no RBAC object may mention secrets
    rbac = [d for d in docs if d["kind"] in {"Role", "ClusterRole"}]
    assert "secrets" not in str(rbac)


def test_the_secret_rbac_check_catches_a_chart_that_creates_its_own_roles(
    charts: dict[str, Path], tmp_path: Path
) -> None:
    """Negative control: without namespaced and useExistingRole, the chart's ClusterRole carries
    secrets."""
    text = render_template("observability_fs", "grafana.yaml.j2", **_variables())
    values = yaml.safe_load(text)
    values["rbac"] = {"create": True}
    path = tmp_path / "grafana-default-rbac.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    run = subprocess.run(
        [
            *("helm", "template", "grafana", str(charts["grafana"])),
            *("--namespace", NAMESPACE, "--values", str(path)),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert run.returncode == 0, run.stderr
    roles = [
        d for d in yaml.safe_load_all(run.stdout) if d and d["kind"] in {"Role", "ClusterRole"}
    ]
    assert "secrets" in str(roles)
