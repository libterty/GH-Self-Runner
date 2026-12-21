"""bundle role and bundle.yml: package everything airgap needs on the Mac (localhost).

Tasks are walked one by one, and when and templates are evaluated with jinja2; no docker, skopeo or
helm runs and nothing touches the internet.
Assertions on the runner image tag, tarball and record file are in test_ci_runner_image.py.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    argv_text,
    group_vars,
    jinja_env,
    load_yaml,
    module_of,
    playbook_plays,
    render_string,
    tasks_in,
)

BUNDLE_TASKS = ROLES / "bundle" / "tasks" / "main.yml"
BUNDLE_DEFAULTS = ROLES / "bundle" / "defaults" / "main.yml"
BUNDLE_YML = ROOT / "bundle.yml"
Task = dict[str, Any]

# Third-party images that are packed: the name of each list. If images.yml gains a list that is not
# listed here, test_packs_exactly catches it
IMAGE_LISTS = ["lgtm_images"]


def _tasks() -> list[Task]:
    return tasks_in(BUNDLE_TASKS)


def _named(prefix: str) -> Task:
    matches = [t for t in _tasks() if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} matched {len(matches)} times"
    return matches[0]


def _index(prefix: str) -> int:
    names = [t["name"] for t in _tasks()]
    return names.index(_named(prefix)["name"])


def _defaults() -> dict[str, Any]:
    loaded = load_yaml(BUNDLE_DEFAULTS)
    assert isinstance(loaded, dict)
    return loaded


def _variables() -> dict[str, Any]:
    """Variables after merging group_vars and the bundle defaults, with playbook_dir as the repo
    root."""
    merged: dict[str, Any] = {"playbook_dir": str(ROOT)}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        merged.update(load_yaml(path))
    merged.update(_defaults())
    return merged


def _render(template: str, **extra: Any) -> str:
    """Render a value repeatedly until it no longer contains {{ (variables that reference each other
    need several passes)."""
    variables = {**_variables(), **extra}
    text = template
    for _ in range(6):
        if "{{" not in text and "{%" not in text:
            break
        text = render_string(text, **variables)
    return text


# ---------------------------------------------------------------------------
# bundle.yml
# ---------------------------------------------------------------------------


def test_bundle_yml_runs_only_the_bundle_role_on_localhost() -> None:
    (play,) = playbook_plays(BUNDLE_YML)
    assert play["hosts"] == "localhost"
    assert play["connection"] == "local"
    assert play.get("become") is not True, (
        "packaging does not need root, and docker build must not run as root"
    )
    assert play["roles"] == [{"role": "bundle"}]


def test_bundle_uses_skopeo_oci_archive_and_buildx_and_writes_to_tmp_first() -> None:
    tasks = _tasks()
    texts = [argv_text(t) for t in tasks]
    skopeo = [t for t in texts if t.startswith("skopeo copy")]
    assert len(skopeo) == 1
    assert "docker://" in skopeo[0] and "oci-archive:" in skopeo[0] and "@" in skopeo[0]
    assert ".tar.tmp" in skopeo[0]
    builds = [t for t in texts if "docker buildx build" in t]
    assert len(builds) == 2  # the runner image and the tool image
    for build in builds:
        assert "dest=" in build and ".tmp" in build
    # Rename to the final name only after writing: a mid-way failure does not leave a tarball that
    # looks complete
    renames = [t for t in texts if t.startswith("mv ") and ".tmp" in t]
    assert len(renames) == 3
    for task in tasks:
        if argv_text(task).startswith(("skopeo copy", "docker buildx build")):
            assert (
                "creates" in task[module_of(task)]
            )  # the final file already exists, so do not redo it


# ---------------------------------------------------------------------------
# Third-party images that are packed: the union of every list in images.yml
# ---------------------------------------------------------------------------

THIRD_PARTY_TASKS = (
    "Remove a half-written OCI archive",
    "Save each third-party image as an OCI archive by digest",
    "Move each finished OCI archive into place",
)


def test_bundle_packs_exactly_the_union_of_image_lists() -> None:
    images = group_vars("images.yml")
    # One: the lists in images.yml are exactly IMAGE_LISTS, none missing
    assert sorted(images) == sorted(IMAGE_LISTS)
    # Two: all three tasks loop over the same variable, and that variable is the union of every list
    variable = _defaults()["bundle_third_party_images"]
    for name in IMAGE_LISTS:
        assert re.search(rf"\b{name}\b", variable), name
    assert len(re.findall(r"\b\w+_images\b", variable)) == len(IMAGE_LISTS), variable
    for prefix in THIRD_PARTY_TASKS:
        assert _named(prefix)["loop"] == "{{ bundle_third_party_images }}", prefix
    # Three: after evaluation, no packed ref is missing or duplicated, and none is a locally built
    # image (those two are built separately)
    packed = jinja_env().compile_expression(variable.strip().removeprefix("{{").removesuffix("}}"))(
        **{name: images[name] for name in IMAGE_LISTS}
    )
    refs = [image["ref"] for image in packed]
    expected = sorted(image["ref"] for name in IMAGE_LISTS for image in images[name])
    print(f"packed {len(refs)} third-party images, images.yml has {len(expected)} in total")
    assert len(expected) == 5
    assert sorted(refs) == expected
    assert len(set(refs)) == len(refs)
    assert not any("gh-self-runner" in ref for ref in refs)


# ---------------------------------------------------------------------------
# helm, k3s, charts: download and verify sha256
# ---------------------------------------------------------------------------


HOST_ARCHS = ["amd64", "arm64"]


def _versions() -> dict[str, Any]:
    return yaml.safe_load((GROUP_VARS / "versions.yml").read_text(encoding="utf-8"))


def _helm_role_copies() -> list[str]:
    return [
        t["ansible.builtin.copy"]["src"]
        for t in tasks_in(ROLES / "helm" / "tasks" / "main.yml")
        if module_of(t) == "ansible.builtin.copy" and "helm" in str(t)
    ]


def _k3s_role_copy(name: str) -> dict[str, str]:
    (task,) = [t for t in tasks_in(ROLES / "k3s" / "tasks" / "main.yml") if t["name"] == name]
    copy = task["ansible.builtin.copy"]
    assert isinstance(copy, dict)
    return copy


def _render_arch(source: str, arch: str) -> str:
    """The bundle paths use item and the role paths use host_arch: the same architecture must
    produce the same path."""
    versions = _versions()
    return render_string(
        source,
        item=arch,
        host_arch=arch,
        bundle_dir="/b",
        helm_version="v9",
        k3s_binary_names=versions["k3s_binary_names"],
        k3s_binary_name=versions["k3s_binary_names"][arch],
    )


def test_the_bundle_downloads_k3s_and_helm_for_every_host_architecture() -> None:
    """bundle.yml does not read the inventory, so it downloads every architecture; a deploy picks
    one by host_arch."""
    versions = _versions()
    assert versions["bundle_host_archs"] == HOST_ARCHS
    assert set(versions["k3s_binary_names"]) == set(HOST_ARCHS)
    for name in (
        "Download the k3s binary of each host architecture",
        "Download the k3s airgap images of each host architecture",
        "Download helm for each host architecture",
        "Unpack helm for each host architecture",
    ):
        assert _named(name)["loop"] == "{{ bundle_host_archs }}", name


def test_each_architecture_has_its_own_bundle_paths() -> None:
    """One bundle directory holds both architectures: every download and extraction path must
    include the architecture so they do not overwrite each other."""
    paths: dict[str, list[str]] = {}
    for arch in HOST_ARCHS:
        paths[arch] = [
            _render_arch(
                _named("Download the k3s binary of each host architecture")[
                    "ansible.builtin.get_url"
                ]["dest"],
                arch,
            ),
            _render_arch(
                _named("Download the k3s airgap images of each host architecture")[
                    "ansible.builtin.get_url"
                ]["dest"],
                arch,
            ),
            _render_arch(
                _named("Download helm for each host architecture")["ansible.builtin.get_url"][
                    "dest"
                ],
                arch,
            ),
            _render_arch(
                _named("Unpack helm for each host architecture")["ansible.builtin.command"][
                    "creates"
                ],
                arch,
            ),
        ]
    print(paths)
    assert not set(paths["amd64"]) & set(paths["arm64"])
    assert all(f"/k3s/{a}/" in p for a in HOST_ARCHS for p in paths[a][:2])


@pytest.mark.parametrize("arch", HOST_ARCHS)
def test_the_roles_copy_the_files_the_bundle_wrote_for_the_host_architecture(arch: str) -> None:
    binary = _render_arch(
        _named("Download the k3s binary of each host architecture")["ansible.builtin.get_url"][
            "dest"
        ],
        arch,
    )
    images = _render_arch(
        _named("Download the k3s airgap images of each host architecture")[
            "ansible.builtin.get_url"
        ]["dest"],
        arch,
    )
    helm = _render_arch(
        _named("Unpack helm for each host architecture")["ansible.builtin.command"]["creates"], arch
    )
    assert _render_arch(_k3s_role_copy("Copy the k3s binary")["src"], arch) == binary
    airgap = _k3s_role_copy("Copy the k3s airgap images")
    assert _render_arch(airgap["src"], arch) == images
    assert _render_arch(airgap["dest"], arch).endswith(f"k3s-airgap-images-{arch}.tar.zst")
    assert [_render_arch(src, arch) for src in _helm_role_copies()] == [helm]
    assert helm == f"/b/helm/v9/linux-{arch}/helm"


def test_the_k3s_downloads_are_checked_against_the_checksum_file_of_their_architecture() -> None:
    for name in (
        "Download the k3s binary of each host architecture",
        "Download the k3s airgap images of each host architecture",
    ):
        checksum = _named(name)["ansible.builtin.get_url"]["checksum"]
        assert checksum == "sha256:{{ bundle_k3s_url }}/sha256sum-{{ item }}.txt", name
    download = _named("Download helm for each host architecture")["ansible.builtin.get_url"]
    assert download["checksum"].startswith("sha256:https://get.helm.sh/")
    assert download["checksum"].endswith("-linux-{{ item }}.tar.gz.sha256sum")


def test_the_k3s_binary_name_follows_the_host_architecture() -> None:
    versions = _versions()
    assert versions["k3s_binary_names"] == {"amd64": "k3s", "arm64": "k3s-arm64"}
    assert versions["k3s_binary_name"] == "{{ k3s_binary_names[host_arch] }}"
    assert versions["host_arch"] == "amd64"
    # Images stay amd64: the digests in images.yml and the Dockerfile base images are all
    # linux/amd64
    assert versions["image_arch"] == "amd64"
    assert "target_arch" not in versions


def test_both_built_images_use_the_image_architecture() -> None:
    for name in (
        "Build the CI runner image and save it as a tarball",
        "Build the CI tools image and save it as a tarball",
    ):
        argv = _named(name)["ansible.builtin.command"]["argv"]
        assert argv[argv.index("--platform") + 1] == "linux/{{ image_arch }}", name


def test_the_helm_directory_for_the_version_is_created_before_unpacking() -> None:
    unpack = _named("Unpack helm for each host architecture")["ansible.builtin.command"]
    assert unpack["argv"][-2:] == ["-C", "{{ bundle_dir }}/helm/{{ helm_version }}"]
    made = _named("Create the directory for this helm version")["ansible.builtin.file"]
    assert made["path"] == "{{ bundle_dir }}/helm/{{ helm_version }}"
    assert _index("Create the directory for this helm version") < _index(
        "Unpack helm for each host architecture"
    )


def test_a_new_helm_version_is_unpacked_again_and_installed() -> None:
    """Both creates and the helm role's src must contain helm_version.

    Otherwise after an upgrade the old helm is still there, is not extracted again, and the host
    keeps installing the old version.
    """
    unpack = _named("Unpack helm for each host architecture")["ansible.builtin.command"]
    assert "{{ helm_version }}" in unpack["creates"]
    copies = _helm_role_copies()
    assert copies
    assert all("{{ helm_version }}" in src for src in copies), copies


def test_bundle_pulls_the_pinned_lgtm_charts_and_checks_each_sha256() -> None:
    pull = _named("Download each LGTM chart")
    argv = pull["ansible.builtin.command"]["argv"]
    assert argv[:2] == ["helm", "pull"]
    for flag in ("--repo", "--version", "--destination"):
        assert flag in argv
    assert pull["loop"] == "{{ lgtm_releases }}"
    assert "creates" in pull["ansible.builtin.command"]
    verify = _named("Verify the sha256 of each LGTM chart")
    assert verify["changed_when"] is False
    assert verify["check_mode"] is False
    assert "lgtm_charts[item].sha256" in verify["ansible.builtin.command"]["stdin"]
    # Download comes before verification, and SHA256SUMS is written last (it covers charts/)
    assert _index("Download each LGTM chart") < _index("Verify the sha256 of each LGTM chart")
    assert _index("Verify the sha256 of each LGTM chart") < _index("Write SHA256SUMS")
    # The packed chart list is the same one the observability components install
    assert group_vars("lgtm.yml")["lgtm_releases"] == list(
        group_vars("versions.yml")["lgtm_charts"]
    )


def test_bundle_saves_the_lgtm_images_like_the_other_third_party_images() -> None:
    images = group_vars("images.yml")
    packed = {image["ref"] for name in IMAGE_LISTS for image in images[name]}
    assert {i["ref"] for i in images["lgtm_images"]} <= packed
    skopeo = _named("Save each third-party image as an OCI archive by digest")
    assert "item.digest" in argv_text(skopeo)


# ---------------------------------------------------------------------------
# SHA256SUMS: odd file names, report changed only when something really changed, covers charts and
# images
# ---------------------------------------------------------------------------


def _sums_command() -> str:
    return str(_named("Write SHA256SUMS")["ansible.builtin.shell"]["cmd"])


def _run_sums(directory: Path) -> str:
    result = subprocess.run(
        ["bash", "-c", _sums_command()],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout


def test_sha256sums_handles_odd_file_names_and_only_reports_a_real_change(tmp_path: Path) -> None:
    task = _named("Write SHA256SUMS")
    assert "-print0" in _sums_command() and "xargs -0" in _sums_command()
    assert "changed" in str(task["changed_when"])

    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "a b.tar").write_text("one")
    (tmp_path / "images" / "c.tar").write_text("two")
    (tmp_path / "ci-runner-image").write_text("gh-self-runner-runner:2.338.2-0123456789ab\n")
    (tmp_path / "images" / "half.tar.tmp").write_text("not finished")

    first = _run_sums(tmp_path)
    assert "changed" in first
    sums = (tmp_path / "SHA256SUMS").read_text().splitlines()
    assert [line.split(maxsplit=1)[1].lstrip("*") for line in sums] == [
        "ci-runner-image",
        "images/a b.tar",
        "images/c.tar",
    ]  # excludes .tmp and SHA256SUMS itself, paths relative to bundle_dir
    before = (tmp_path / "SHA256SUMS").stat().st_mtime_ns
    second = _run_sums(tmp_path)
    assert (
        "changed" not in second
    )  # content unchanged: the file is not replaced and changed is not reported
    assert (tmp_path / "SHA256SUMS").stat().st_mtime_ns == before
    (tmp_path / "images" / "c.tar").write_text("three")
    assert "changed" in _run_sums(tmp_path)
    assert not (tmp_path / "SHA256SUMS.new").exists()


def test_the_chart_tarballs_land_in_sha256sums(tmp_path: Path) -> None:
    (tmp_path / "charts").mkdir()
    (tmp_path / "images").mkdir()
    chart_files = ["grafana-14.7.1.tgz", "loki-7.7.0.tgz"]
    for name in chart_files:
        (tmp_path / "charts" / name).write_text("chart")
    (tmp_path / "images" / "docker.io_grafana_loki_3.6.11.tar").write_text("i")
    _run_sums(tmp_path)
    paths = [
        line.split(maxsplit=1)[1].lstrip("*")
        for line in (tmp_path / "SHA256SUMS").read_text().splitlines()
    ]
    print(f"SHA256SUMS has {len(paths)} lines: {paths}")
    assert len(paths) == 3
    for name in chart_files:
        assert f"charts/{name}" in paths
    assert "images/docker.io_grafana_loki_3.6.11.tar" in paths
    # airgap_images and observability_fs find that line through the "charts/<file name>" path format
    chart_task = tasks_in(ROLES / "observability_fs" / "tasks" / "chart.yml")[1]
    assert "'  charts/'" in str(chart_task["ansible.builtin.assert"]["that"])


def test_the_bundle_tools_are_checked_before_downloading_anything() -> None:
    tools = _named("Check that the tools the bundle needs are installed")
    assert [item[0] for item in tools["loop"]] == ["skopeo", "docker", "helm"]
    assert tools["check_mode"] is False
    assert _index("Check that the tools the bundle needs are installed") < _index(
        "Download the k3s binary of each host architecture"
    )


# ---------------------------------------------------------------------------
# Permissions: when umask is 002, files written by skopeo and docker are group-writable,
# and the check before the airgap_images import rejects them (seen in an earlier deploy)
# ---------------------------------------------------------------------------


def _private_command() -> str:
    return str(
        _named("Take group and other access off every bundle file")["ansible.builtin.shell"]["cmd"]
    )


def test_bundle_files_are_made_private_before_sha256sums() -> None:
    assert _index("Take group and other access off every bundle file") < _index("Write SHA256SUMS")
    assert _index("Move the finished CI tools tarball into place") < _index(
        "Take group and other access off every bundle file"
    )
    # SHA256SUMS itself must not be group-writable either
    assert "umask 077" in _sums_command()


def test_the_private_step_fixes_umask_002_files_and_only_reports_a_real_change(
    tmp_path: Path,
) -> None:
    (tmp_path / "images").mkdir()
    loose = tmp_path / "images" / "a.tar"
    loose.write_text("one")
    loose.chmod(0o664)
    tight = tmp_path / "ci-runner-image"
    tight.write_text("x")
    tight.chmod(0o600)

    def run() -> str:
        return subprocess.run(
            ["bash", "-c", _private_command()],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout

    first = run()
    assert "images/a.tar" in first
    assert loose.stat().st_mode & 0o777 == 0o600
    assert tight.stat().st_mode & 0o777 == 0o600
    assert run().strip() == ""  # nothing to change the second time: changed is not reported
    task = _named("Take group and other access off every bundle file")
    assert "stdout" in str(task["changed_when"])


def test_sha256sums_is_written_without_group_write_under_umask_002(tmp_path: Path) -> None:
    (tmp_path / "c.tar").write_text("two")
    subprocess.run(
        ["bash", "-c", "umask 002; " + _sums_command()],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert (tmp_path / "SHA256SUMS").stat().st_mode & 0o077 == 0


def test_skopeo_keeps_the_registry_manifest_so_the_pinned_digest_still_matches() -> None:
    # For an image whose manifest on the registry is Docker v2 (for example Loki, Grafana),
    # skopeo converts it to an OCI manifest by default when saving as oci-archive, so the digest
    # differs from the one pinned in images.yml,
    # and the airgap_images digest check rejects it (seen in an earlier deploy)
    argv = _named("Save each third-party image as an OCI archive")["ansible.builtin.command"][
        "argv"
    ]
    assert argv[:2] == ["skopeo", "copy"]
    assert "--preserve-digests" in argv
    assert argv.index("--preserve-digests") < next(
        i for i, a in enumerate(argv) if a.startswith("docker://")
    )


# ---------------------------------------------------------------------------
# Tool images (images/ci-tools/, ci-scheduler/): build, record file, tag
# ---------------------------------------------------------------------------

TOOLS_DOCKERFILE = ROOT / "images" / "ci-tools" / "Dockerfile"
TOOLS_BUILD = "Build the CI tools image and save it as a tarball"
TOOLS_HASH = "Hash the sources of the CI tools image"


def _tools_tag(dockerfile: str, sources_hash: str) -> str:
    expression = _defaults()["bundle_ci_tools_tag"]
    return (
        jinja_env()
        .from_string(expression)
        .render(
            bundle_ci_tools_image_dir="/i",
            bundle_ci_tools_source_hash=sources_hash,
            lookup=lambda kind, path: {"/i/Dockerfile": dockerfile}[path],
        )
    )


def test_the_tools_tag_is_a_12_char_hash_of_the_dockerfile_and_the_sources() -> None:
    tag = _tools_tag("FROM x", "aaaa")
    assert re.fullmatch(r"[0-9a-f]{12}", tag), tag
    assert _tools_tag("FROM y", "aaaa") != tag  # the Dockerfile changed
    assert _tools_tag("FROM x", "bbbb") != tag  # ci-scheduler/ changed
    assert _tools_tag("FROM x", "aaaa") == tag


def test_the_sources_hash_covers_ci_scheduler_deterministically_without_test_files() -> None:
    command = _named(TOOLS_HASH)["ansible.builtin.shell"]
    text = command["cmd"] if isinstance(command, dict) else command
    assert "ci-scheduler" in text or "bundle_ci_tools_src_dir" in text
    assert "find" in text and "sort" in text and "LC_ALL=C" in text
    assert "_test.go" in text
    assert "pipefail" in text
    assert _named(TOOLS_HASH)["check_mode"] is False
    assert _named(TOOLS_HASH)["changed_when"] is False
    assert _index(TOOLS_HASH) < _index(TOOLS_BUILD)


def test_the_tools_sources_hash_changes_with_the_file_contents(tmp_path: Path) -> None:
    src = tmp_path / "ci-scheduler"
    (src / "cmd" / "reconcile").mkdir(parents=True)
    (src / "cmd" / "reconcile" / "main.go").write_text("package main\n")
    (src / "cmd" / "reconcile" / "main_test.go").write_text("package main\n")
    command = _named(TOOLS_HASH)["ansible.builtin.shell"]
    cmd = command["cmd"] if isinstance(command, dict) else command
    cmd = render_string(cmd, **{**_variables(), "bundle_ci_tools_src_dir": str(src)})

    def run() -> str:
        return subprocess.run(
            ["bash", "-c", cmd], capture_output=True, text=True, check=True, timeout=30
        ).stdout.strip()

    first = run()
    assert re.fullmatch(r"[0-9a-f]{64}", first), first
    (src / "cmd" / "reconcile" / "main_test.go").write_text("package main // edited\n")
    assert run() == first  # test files do not affect the image
    (src / "cmd" / "reconcile" / "main.go").write_text("package main // edited\n")
    assert run() != first
    (src / "go.mod").write_text("module x\n")
    assert run() != first  # adding a file counts too


def test_bundle_builds_the_tools_image_from_the_scheduler_dir_and_writes_the_record() -> None:
    build = _named(TOOLS_BUILD)["ansible.builtin.command"]
    argv = build["argv"]
    assert argv[:3] == ["docker", "buildx", "build"]
    assert argv[argv.index("--platform") + 1] == "linux/{{ image_arch }}"
    assert argv[argv.index("--tag") + 1] == (
        "{{ github_runner_tools_image_name }}:{{ bundle_ci_tools_tag }}"
    )
    assert argv[argv.index("--output") + 1] == (
        "type=docker,dest={{ bundle_dir }}/{{ bundle_ci_tools_tarball }}.tmp"
    )
    assert argv[argv.index("--file") + 1] == "{{ bundle_ci_tools_image_dir }}/Dockerfile"
    assert argv[-1] == "{{ bundle_ci_tools_src_dir }}"
    assert build["creates"] == "{{ bundle_dir }}/{{ bundle_ci_tools_tarball }}"
    defaults = _variables()
    assert Path(_render("{{ bundle_ci_tools_src_dir }}")) == ROOT / "ci-scheduler"
    assert Path(defaults["bundle_ci_tools_image_dir"].replace("{{ playbook_dir }}", str(ROOT))) == (
        ROOT / "images" / "ci-tools"
    )
    record = _named("Write the CI tools image name for the runner role")["ansible.builtin.copy"]
    assert record["dest"] == "{{ bundle_dir }}/{{ github_runner_tools_image_record }}"
    assert record["content"] == "{{ github_runner_tools_image_name }}:{{ bundle_ci_tools_tag }}\n"
    assert record["mode"] == "0600"
    assert _render("{{ bundle_dir }}/{{ github_runner_tools_image_record }}") == str(
        ROOT / "bundle" / "ci-tools-image"
    )
    assert _render("{{ github_runner_tools_image_name }}") == "gh-self-runner-tools"


def test_the_tools_tarball_name_matches_what_airgap_images_imports() -> None:
    rendered = _render(_defaults()["bundle_ci_tools_tarball"], bundle_ci_tools_tag="0123456789ab")
    ref = "docker.io/library/gh-self-runner-tools:0123456789ab"
    assert rendered == "images/" + re.sub(r"[/:@]", "_", ref) + ".tar"


def test_the_tools_tarball_is_moved_into_place_before_the_files_are_made_private() -> None:
    names = [t["name"] for t in _tasks()]
    move = names.index("Move the finished CI tools tarball into place")
    assert names.index("Remove a half-written CI tools tarball") < names.index(TOOLS_BUILD) < move
    assert names.index("Write the CI tools image name for the runner role") > move
    assert names.index("Write the CI tools image name for the runner role") < names.index(
        "Take group and other access off every bundle file"
    )


def _from_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("FROM ")
    ]


def test_every_from_of_the_tools_dockerfile_is_pinned_by_digest() -> None:
    froms = _from_lines(TOOLS_DOCKERFILE)
    print(f"FROM has {len(froms)} lines: {froms}")
    assert len(froms) == 2
    for line in froms:
        assert re.search(r"@sha256:[0-9a-f]{64}( AS \w+)?$", line), line


def test_the_tools_dockerfile_builds_a_static_binary_into_a_nonroot_distroless_image() -> None:
    text = TOOLS_DOCKERFILE.read_text(encoding="utf-8")
    builder, final = _from_lines(TOOLS_DOCKERFILE)
    match = re.search(r"golang:(\d+)\.(\d+)", builder)
    assert match, builder
    assert (int(match[1]), int(match[2])) >= (1, 27)  # actions/scaleset needs go 1.27 or newer
    assert builder.endswith(" AS builder") or " AS builder" in builder
    assert "gcr.io/distroless/static-debian12:nonroot@sha256:" in final
    assert "CGO_ENABLED=0" in text
    assert "go build" in text and "./cmd/..." in text
    assert "/listener" in text and "/reconcile" in text
    assert re.search(r"^USER 65532:65532$", text, re.MULTILINE)
    assert "ENTRYPOINT" not in text  # the Pod's command specifies /listener or /reconcile
    assert "How to look it up" in text and re.search(r"20\d\d-\d\d-\d\d", text)


def test_the_tools_image_uses_the_name_the_runner_role_reads() -> None:
    values = group_vars("github_runner.yml")
    assert values["github_runner_tools_image_name"] == "gh-self-runner-tools"
    assert values["github_runner_tools_image_record"] == "ci-tools-image"
