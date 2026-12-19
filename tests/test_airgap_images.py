"""airgap_images role: import tarballs into containerd after sha256 verification, and check the
digest of every image.

airgap_images_list is required, and the files live in infra_deploy_dir.
Tests for the bundle itself (skopeo, buildx, SHA256SUMS generation) are in test_bundle.py.
"""

from __future__ import annotations

import re
from typing import Any

from helpers import (
    ROLES,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    load_yaml,
    module_of,
    render_string,
    tasks_in,
    when_holds,
)

AIRGAP = ROLES / "airgap_images"
MAIN = AIRGAP / "tasks" / "main.yml"
Task = dict[str, Any]


def _named(tasks: list[Task], prefix: str) -> Task:
    matches = [t for t in tasks if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} matched {len(matches)} times"
    return matches[0]


def _names(tasks: list[Task]) -> list[str]:
    return [t["name"] for t in tasks]


# ---------------------------------------------------------------------------
# Variables: the list is required
# ---------------------------------------------------------------------------


def test_airgap_images_list_is_required() -> None:
    defaults = load_yaml(AIRGAP / "defaults" / "main.yml")
    assert "airgap_images_list" not in defaults
    assert set(defaults) == {"airgap_images_built_records"}


def test_a_missing_or_empty_list_stops_before_anything_is_read() -> None:
    tasks = tasks_in(MAIN)
    check = tasks[0]
    assert module_of(check) == "ansible.builtin.assert"
    that = check["ansible.builtin.assert"]["that"]
    env = jinja_env()

    def passes(**variables: Any) -> bool:
        return all(env.compile_expression(expr)(**variables) for expr in that)

    assert passes(airgap_images_list=[{"ref": "x", "digest": "y"}])
    assert not passes()
    assert not passes(airgap_images_list=[])
    assert not passes(airgap_images_list=[], airgap_images_built_records=[])
    # When only images built by bundle.yml (the CI runner) are imported, the third-party list may be
    # empty
    assert passes(airgap_images_list=[], airgap_images_built_records=["ci-runner-image"])
    assert "airgap_images_list" in check["ansible.builtin.assert"]["fail_msg"]


def test_the_import_loop_is_the_third_party_list_then_the_built_images() -> None:
    importing = next(t for t in tasks_in(MAIN) if "import.yml" in dump(t))
    expression = importing["loop"]
    third_party = [{"ref": "a.io/x:1", "digest": "sha256:aaaa"}]

    def refs(built: list[dict[str, str]] | None = None) -> list[str]:
        variables: dict[str, Any] = {
            "airgap_images_list": third_party,
            "airgap_images_built_refs": built or [],
        }
        value = jinja_env().compile_expression(expression.strip().strip("{} "))(**variables)
        return [i["ref"] for i in value]

    assert refs() == ["a.io/x:1"]
    runner = [{"ref": "docker.io/library/gh-self-runner-runner:2.338.2-0123456789ab"}]
    assert refs(runner) == ["a.io/x:1", runner[0]["ref"]]


def test_the_built_images_come_from_their_record_files_and_are_off_by_default() -> None:
    """The record file holds "name:tag" lines written by bundle.yml; by default none are read, so
    callers passing only the third-party list are unaffected."""
    defaults = load_yaml(AIRGAP / "defaults" / "main.yml")
    assert defaults["airgap_images_built_records"] == []
    tasks = tasks_in(MAIN)
    names = _names(tasks)
    start = _named(tasks, "Start the list of images that bundle.yml built")
    assert start["ansible.builtin.set_fact"]["airgap_images_built_refs"] == []
    read = _named(tasks, "Read the images that bundle.yml built")
    assert read["loop"] == "{{ airgap_images_built_records }}"
    assert names.index(start["name"]) < names.index(read["name"])
    expression = read["ansible.builtin.set_fact"]["airgap_images_built_refs"]
    rendered = jinja_env().compile_expression(expression.strip().strip("{} "))(
        airgap_images_built_refs=[],
        bundle_dir="/b",
        item="ci-runner-image",
        lookup=lambda kind, path: "gh-self-runner-runner:2.338.2-0123456789ab\n",
    )
    assert rendered == [{"ref": "docker.io/library/gh-self-runner-runner:2.338.2-0123456789ab"}]
    # These images have no digest: check_digest only looks at airgap_images_list
    check = next(t for t in tasks if "check_digest.yml" in dump(t))
    assert check["loop"] == "{{ airgap_images_list }}"


# ---------------------------------------------------------------------------
# Files live in infra_deploy_dir
# ---------------------------------------------------------------------------


def test_airgap_files_live_under_infra_deploy_dir() -> None:
    texts = {p.name: p.read_text(encoding="utf-8") for p in AIRGAP.rglob("*.yml")}
    assert set(texts) == {"main.yml", "import.yml", "check_digest.yml"}
    imports = tasks_in(AIRGAP / "tasks" / "import.yml")
    dests = [
        t[module_of(t)]["dest"]
        for t in imports
        if module_of(t) == "ansible.builtin.copy" and "dest" in t["ansible.builtin.copy"]
    ]
    assert len(dests) == 2
    assert all(d.startswith("{{ infra_deploy_dir }}/airgap/") for d in dests)
    verify = _named(imports, "Verify the sha256")
    assert verify["ansible.builtin.command"]["chdir"] == "{{ infra_deploy_dir }}/airgap"
    importing = _named(imports, "Import the image")
    assert importing["ansible.builtin.command"]["argv"][-1].startswith(
        "{{ infra_deploy_dir }}/airgap/"
    )


# ---------------------------------------------------------------------------
# Import and digest check
# ---------------------------------------------------------------------------


def test_import_verifies_sha256_before_importing_and_removes_the_tarball_last() -> None:
    tasks = tasks_in(AIRGAP / "tasks" / "import.yml")
    texts = [argv_text(t) + " " + dump(t) for t in tasks]

    def first(pattern: str) -> int:
        return next(i for i, text in enumerate(texts) if re.search(pattern, text))

    check = first(r"sha256sum.*(--check|-c)\b")
    importing = first(r"images import")
    removing = first(r'"state": "absent"')
    assert check < importing < removing
    assert "-n k8s.io" in texts[importing] or "--namespace k8s.io" in texts[importing]
    # The digest check is not here: images that were not imported must be checked too, see
    # check_digest.yml
    assert not any(re.search(r"images (ls|list)", t) for t in texts)


def test_import_fails_when_the_checksum_line_is_missing() -> None:
    text = (AIRGAP / "tasks" / "import.yml").read_text(encoding="utf-8")
    assert "ansible.builtin.assert" in text
    assert "SHA256SUMS" in text


def test_the_digest_is_checked_for_every_image_whether_or_not_it_was_imported() -> None:
    tasks = tasks_in(MAIN)
    importing = next(t for t in tasks if "import.yml" in dump(t))
    checking = next(t for t in tasks if "check_digest.yml" in dump(t))
    listing = _named(tasks, "List the images in containerd after")
    names = _names(tasks)
    assert (
        names.index(importing["name"])
        < names.index(listing["name"])
        < names.index(checking["name"])
    )
    assert listing["check_mode"] is False
    # The import's when only runs if the ref is not there yet; the digest check must not inherit
    # that condition: on a real run every image is checked
    present = {"stdout_lines": ["docker.io/library/other:1"]}
    for ref in ("docker.io/library/other:1", "docker.io/library/new:1"):
        assert when_holds(
            checking,
            kube_cluster_reachable=True,
            ansible_check_mode=False,
            airgap_images_present=present,
            airgap_image={"ref": ref},
        ), ref
    # Only third-party images are checked (each has a digest); locally built images have none
    assert checking["loop"] == "{{ airgap_images_list }}"


SAMPLE_LS = (
    "REF TYPE DIGEST SIZE PLATFORMS LABELS\n"
    "docker.io/grafana/loki:3.6.0 application/vnd.oci.image.index.v1+json "
    "sha256:aaaa 50.0 MiB linux/amd64 -\n"
    "docker.io/library/other:1 application/vnd.docker.distribution.manifest.v2+json "
    "sha256:bbbb 1.0 MiB linux/amd64 -\n"
    "docker.io/grafana/loki@sha256:cccc application/vnd.oci.image.index.v1+json "
    "sha256:cccc 50.0 MiB linux/amd64 -\n"
)


def _actual_digest(ref: str, listing: str = SAMPLE_LS) -> str:
    task = _named(tasks_in(AIRGAP / "tasks" / "check_digest.yml"), "Read the digest")
    return render_string(
        task["ansible.builtin.set_fact"]["airgap_images_actual_digest"],
        airgap_images_after={"stdout_lines": listing.splitlines()},
        airgap_image={"ref": ref},
    ).strip()


def test_the_digest_comes_from_the_row_of_that_ref_not_from_a_substring() -> None:
    assert _actual_digest("docker.io/grafana/loki:3.6.0") == "sha256:aaaa"
    assert _actual_digest("docker.io/library/other:1") == "sha256:bbbb"
    assert _actual_digest("docker.io/library/missing:1") == ""
    # Another row's digest column happens to equal the digest we want: the old form (the whole
    # output contains the string) would wrongly pass
    assert _actual_digest("docker.io/library/other:1") != "sha256:aaaa"


def test_a_digest_mismatch_removes_the_ref_and_then_fails() -> None:
    tasks = tasks_in(AIRGAP / "tasks" / "check_digest.yml")
    remove = next(t for t in tasks if "images rm" in argv_text(t))
    stop = next(t for t in tasks if module_of(t) == "ansible.builtin.fail")
    assert _names(tasks).index(remove["name"]) < _names(tasks).index(stop["name"])
    cases = [("sha256:aaaa", True), ("sha256:zzzz", False), ("", False)]
    for actual, expected_ok in cases:
        for task in (remove, stop):
            assert when_holds(
                task,
                airgap_images_actual_digest=actual,
                airgap_image={"digest": "sha256:aaaa"},
            ) is (not expected_ok), (actual, task["name"])
    # The ref exists but the digest differs: delete it by ref so the next run re-imports it
    assert "{{ airgap_image.ref }}" in remove["ansible.builtin.command"]["argv"]


def test_the_bundle_directory_must_not_be_writable_by_others() -> None:
    tasks = tasks_in(MAIN)
    check = next(
        t
        for t in tasks
        if module_of(t) == "ansible.builtin.assert" and "wgrp" in dump(t) and "woth" in dump(t)
    )
    env = jinja_env()

    def ok(dir_stat: dict[str, Any], sums_stat: dict[str, Any]) -> bool:
        return all(
            env.compile_expression(expr)(
                airgap_images_bundle_dir={"stat": dir_stat},
                airgap_images_sums_stat={"stat": sums_stat},
            )
            for expr in check["ansible.builtin.assert"]["that"]
        )

    safe = {"exists": True, "wgrp": False, "woth": False}
    assert ok(safe, safe)
    assert not ok({**safe, "wgrp": True}, safe)
    assert not ok({**safe, "woth": True}, safe)
    assert not ok(safe, {**safe, "wgrp": True})
    assert not ok(safe, {**safe, "woth": True})
    names = _names(tasks)
    assert names.index(check["name"]) < names.index(
        next(t["name"] for t in tasks if "import.yml" in dump(t))
    )


def test_bundle_dir_is_a_group_var() -> None:
    assert group_vars("main.yml")["bundle_dir"] == "{{ playbook_dir }}/bundle"


# ---------------------------------------------------------------------------
# Digest name: ctr images import only creates name:tag, and when a Pod writes name:tag@sha256 the
# CRI finds the image only through
# the name@sha256 entry, otherwise ErrImageNeverPull (seen in practice)
# ---------------------------------------------------------------------------


def _digest_tasks() -> list[dict]:
    return tasks_in(AIRGAP / "tasks" / "check_digest.yml")


def test_each_image_gets_its_digest_name_after_the_digest_check() -> None:
    tasks = _digest_tasks()
    tag = _named(tasks, "Give the digest name to")
    stop = next(t for t in tasks if module_of(t) == "ansible.builtin.fail")
    # Add the name only after the digest is right: never attach the pinned digest to an image with
    # the wrong content
    assert _names(tasks).index(stop["name"]) < _names(tasks).index(tag["name"])
    argv = tag["ansible.builtin.command"]["argv"]
    assert argv[:6] == ["k3s", "ctr", "--namespace", "k8s.io", "images", "tag"]
    assert argv[6] == "{{ airgap_image.ref }}"
    assert argv[7] == "{{ airgap_images_digest_ref }}"


def _digest_name(ref: str, digest: str, listing: str) -> tuple[str, bool]:
    task = _named(_digest_tasks(), "Work out the digest name of")
    facts = task["ansible.builtin.set_fact"]
    variables = {
        "airgap_images_after": {"stdout_lines": listing.splitlines()},
        "airgap_image": {"ref": ref, "digest": digest},
    }
    name = render_string(facts["airgap_images_digest_ref"], **variables).strip()
    present = render_string(facts["airgap_images_has_digest_ref"], **variables).strip()
    return name, present == "True"


def test_the_digest_name_is_repo_at_digest_and_found_by_exact_row() -> None:
    name, present = _digest_name("docker.io/grafana/loki:3.6.0", "sha256:cccc", SAMPLE_LS)
    assert name == "docker.io/grafana/loki@sha256:cccc"
    assert present
    name, present = _digest_name("docker.io/library/other:1", "sha256:bbbb", SAMPLE_LS)
    assert name == "docker.io/library/other@sha256:bbbb"
    assert not present
    # When the registry has a port, split only on the last colon
    name, _ = _digest_name("registry.local:5000/x/y:v1", "sha256:dddd", SAMPLE_LS)
    assert name == "registry.local:5000/x/y@sha256:dddd"


def test_the_digest_name_is_added_only_when_missing() -> None:
    tag = _named(_digest_tasks(), "Give the digest name to")
    assert when_holds(tag, airgap_images_has_digest_ref=False)
    assert not when_holds(tag, airgap_images_has_digest_ref=True)
    assert tag["changed_when"] is True


# ---------------------------------------------------------------------------
# --check: when the cluster cannot be read, skip reading containerd; images that will only be
# imported this run get no digest check
# ---------------------------------------------------------------------------


def test_containerd_is_read_only_when_the_cluster_can_be_read() -> None:
    tasks = tasks_in(MAIN)
    for prefix in ("List the images already in containerd", "List the images in containerd after"):
        listing = _named(tasks, prefix)
        assert when_holds(listing, kube_cluster_reachable=True) is True, prefix
        assert when_holds(listing, kube_cluster_reachable=False) is False, prefix
    warn = _named(tasks, "Warn that containerd cannot be read")
    assert module_of(warn) == "ansible.builtin.debug"
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False) is True
    assert when_holds(warn, kube_cluster_reachable=True) is False


def test_a_dry_run_without_a_cluster_treats_every_image_as_missing() -> None:
    """--check on a clean host: the list is not read, every image goes through import.yml, and no
    digest is checked.

    Copying the tarball shows changed in a dry run, so you can see which images a real run would
    import.
    """
    tasks = tasks_in(MAIN)
    importing = next(t for t in tasks if "import.yml" in dump(t))
    checking = next(t for t in tasks if "check_digest.yml" in dump(t))
    skipped = {"skipped": True}
    image = {"ref": "docker.io/library/other:1"}
    assert when_holds(importing, airgap_images_present=skipped, airgap_image=image) is True
    assert (
        when_holds(
            checking,
            kube_cluster_reachable=False,
            ansible_check_mode=True,
            airgap_images_present=skipped,
            airgap_image=image,
        )
        is False
    )


def test_a_dry_run_skips_the_digest_only_of_images_it_would_import() -> None:
    """--check with the cluster present: the import does not really run, so a new image's digest
    check must mismatch; images already there are still checked."""
    checking = next(t for t in tasks_in(MAIN) if "check_digest.yml" in dump(t))
    present = {"stdout_lines": ["docker.io/library/other:1"]}

    def checked(ref: str) -> bool:
        return when_holds(
            checking,
            kube_cluster_reachable=True,
            ansible_check_mode=True,
            airgap_images_present=present,
            airgap_image={"ref": ref},
        )

    assert checked("docker.io/library/other:1") is True
    assert checked("docker.io/library/new:1") is False


def test_the_import_names_the_image_platform() -> None:
    """ctr imports only the host architecture's images by default; an amd64 single-platform tarball
    on an arm64 host is filtered out."""
    task = next(
        t
        for t in tasks_in(ROLES / "airgap_images" / "tasks" / "import.yml")
        if str(t.get("name", "")).startswith("Import the image")
    )
    argv = task["ansible.builtin.command"]["argv"]
    assert argv[argv.index("--platform") + 1] == "linux/{{ image_arch }}"
    assert argv.index("--platform") < len(argv) - 1
