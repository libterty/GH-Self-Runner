"""images.yml: every image imported by airgap is tag plus digest, and the digest pins the
single-platform linux/amd64 manifest.

Only lgtm_images exists today (Loki, Grafana, Alloy, the Alloy chart's config reloader and the
Grafana chart's
k8s-sidecar, five images in all).
Runner and tool images are not here: bundle builds them from a Dockerfile and they have no digest.
"""

from __future__ import annotations

import re

from helpers import group_vars

# Multi-platform index digests looked up on 2026-12-06 (images.yml's comments have the first 8
# characters): the list must not contain these
LGTM_INDEX_PREFIXES = (
    "sha256:44148ad2",
    "sha256:d9425e70",
    "sha256:9acc2529",
    "sha256:a1897c67",
    "sha256:52d311dc",
)


def _images() -> list[dict[str, str]]:
    lists = group_vars("images.yml")
    return [image for name in sorted(lists) for image in lists[name]]


def test_there_is_only_the_lgtm_image_list() -> None:
    images = group_vars("images.yml")
    assert set(images) == {"lgtm_images"}
    refs = [i["ref"].rpartition(":")[0] for i in images["lgtm_images"]]
    assert refs == [
        "docker.io/grafana/loki",
        "docker.io/grafana/grafana",
        "docker.io/grafana/alloy",
        "quay.io/prometheus-operator/prometheus-config-reloader",
        "quay.io/kiwigrid/k8s-sidecar",
    ]


def test_every_third_party_image_is_a_tag_plus_digest() -> None:
    images = _images()
    print(f"{len(images)} third-party images in total")
    assert len(images) == 5
    for image in images:
        ref = image["ref"]
        name, _, tag = ref.rpartition(":")
        assert "/" in name and "." in name.split("/")[0], f"{ref}: write the full registry"
        assert tag and tag.lower() not in {"latest", "local"}, ref
        assert "@" not in ref, f"{ref}: put the digest in the digest field"
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"]), ref
        assert set(image) == {"ref", "digest"}, ref


def test_the_digests_are_the_amd64_manifests_not_the_indexes() -> None:
    for image in _images():
        assert not image["digest"].startswith(LGTM_INDEX_PREFIXES), image["ref"]


def test_no_image_is_listed_twice() -> None:
    images = _images()
    refs = [i["ref"] for i in images]
    assert len(refs) == len(set(refs)) == 5
    assert len({i["digest"] for i in images}) == 5, "different images do not share a digest"


def test_the_locally_built_images_are_not_in_the_list() -> None:
    assert not any("gh-self-runner" in i["ref"] for i in _images())
