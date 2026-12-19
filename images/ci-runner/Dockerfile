# Image gh-self-runner-runner for the self-hosted CI runner (used by the StatefulSet in roles/github_runner). Built and packaged by bundle.yml;
# the host does not pull it from a registry. See docs/spec/ci-runner.zh-TW.md for the spec and docs/adr/0002-ci-runner-as-resident-pods-in-k3s.md for the decision.
#
# The base is the official actions-runner image, pinned by the digest of the linux/amd64 manifest (not the multi-platform index).
# The tag must match github_runner_version in group_vars/all/versions.yml (locked by tests/test_ci_runner_image.py).
# How to look it up (2026-12-10, the ghcr.io registry API, anonymously readable, no docker pull needed):
#   GET https://ghcr.io/v2/actions/actions-runner/manifests/2.338.2 (with an OCI index Accept header) returns an index
#   sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300,
#   take the entry whose platform is linux/amd64, fetch that manifest again, and confirm the sha256 of its content equals it.
# To upgrade: change the tag and digest together with github_runner_version in versions.yml, rerun make deploy-bundle, then deploy.
FROM ghcr.io/actions/actions-runner:2.338.2@sha256:4037925f16bd0626196684aff1853dabd242675c82efe08f0a2d376694738d19

USER root

# shellcheck does not use the apt version: the base is Ubuntu 24.04, where apt has 0.9.0, while GitHub-hosted ubuntu-latest (26.04) has 0.11.0.
# The rules differ between the two versions, so the same script passes on one and fails on the other (SC2015, measured on 2026-12-10). Download from the official release instead, with the sha256 taken from
# the digest of the GitHub release asset. When ubuntu-latest upgrades shellcheck, change it here too
ADD --checksum=sha256:b7af85e41cc99489dcc21d66c6d5f3685138f06d34651e6d34b42ec6d54fe6f6 \
    https://github.com/koalaman/shellcheck/releases/download/v0.11.0/shellcheck-v0.11.0.linux.x86_64.tar.gz \
    /tmp/shellcheck.tar.gz
RUN tar -xzf /tmp/shellcheck.tar.gz -C /tmp \
    && install -m 0755 /tmp/shellcheck-v0.11.0/shellcheck /usr/local/bin/shellcheck \
    && rm -rf /tmp/shellcheck.tar.gz /tmp/shellcheck-v0.11.0

# Other tools CI jobs need: git, make, python3, perl (docs scripts), libxml2-utils (xmllint), jq (to validate the repo's lint).
# Remove sudo, and take the runner out of the sudo and docker groups: the official image gives runner passwordless sudo, and although the Pod does not allow privilege escalation
# (allowPrivilegeEscalation: false), the image itself should not leave that path either. SUDO_FORCE_REMOVE: without a root password
# the Ubuntu sudo package refuses to be removed, so it must be said explicitly
RUN apt-get update \
    && apt-get install -y --no-install-recommends git make python3 perl libxml2-utils jq \
    && gpasswd -d runner sudo \
    && gpasswd -d runner docker \
    && SUDO_FORCE_REMOVE=yes apt-get purge -y sudo \
    && rm -rf /var/lib/apt/lists/*

COPY --chown=root:root --chmod=0755 entrypoint.sh /usr/local/bin/ci-runner-entrypoint.sh

USER 1001:1001
WORKDIR /home/runner
ENTRYPOINT ["/usr/local/bin/ci-runner-entrypoint.sh"]
CMD ["run"]
