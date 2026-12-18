"""images.yml：airgap 匯入的映像都是 tag 加 digest，digest 釘 linux/amd64 的單一平台 manifest。

目前只有 lgtm_images（Loki、Grafana、Alloy、Alloy chart 的 config reloader 與 Grafana chart 的
k8s-sidecar，共五個映像）。
runner 與工具映像不在這裡：它們由 bundle 從 Dockerfile 建，沒有 digest。
"""

from __future__ import annotations

import re

from helpers import group_vars

# 2026-12-06 查到的多平台 index digest（images.yml 的註解有前 8 碼）：清單裡的不能是這些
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
    print(f"共 {len(images)} 個第三方映像")
    assert len(images) == 5
    for image in images:
        ref = image["ref"]
        name, _, tag = ref.rpartition(":")
        assert "/" in name and "." in name.split("/")[0], f"{ref}：要寫完整的 registry"
        assert tag and tag.lower() not in {"latest", "local"}, ref
        assert "@" not in ref, f"{ref}：digest 放 digest 欄位"
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"]), ref
        assert set(image) == {"ref", "digest"}, ref


def test_the_digests_are_the_amd64_manifests_not_the_indexes() -> None:
    for image in _images():
        assert not image["digest"].startswith(LGTM_INDEX_PREFIXES), image["ref"]


def test_no_image_is_listed_twice() -> None:
    images = _images()
    refs = [i["ref"] for i in images]
    assert len(refs) == len(set(refs)) == 5
    assert len({i["digest"] for i in images}) == 5, "不同的映像不會有同一個 digest"


def test_the_locally_built_images_are_not_in_the_list() -> None:
    assert not any("gh-self-runner" in i["ref"] for i in _images())
