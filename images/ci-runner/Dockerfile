# self-hosted CI runner 的映像 gh-self-runner-runner（roles/github_runner 的 StatefulSet 用）。由 bundle.yml 建置並打包，
# 主機不從 registry 拉。規格見 docs/spec/ci-runner.md，決策見 docs/adr/0002-ci-runner-as-resident-pods-in-k3s.md。
#
# 底層是官方的 actions-runner 映像，依 linux/amd64 manifest 的 digest 釘住（不是多平台 index）。
# tag 要跟 group_vars/all/versions.yml 的 github_runner_version 一致（tests/test_ci_runner_image.py 鎖住）。
# 查法（2026-12-10，ghcr.io 的 registry API，匿名可讀，不用 docker pull）：
#   GET https://ghcr.io/v2/actions/actions-runner/manifests/2.338.2（Accept 帶 OCI index）回的是 index
#   sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300，
#   取 platform 是 linux/amd64 的那一筆，再抓一次那個 manifest、確認內容的 sha256 等於它。
# 升版：換 tag 與 digest，versions.yml 的 github_runner_version 一起改，重跑 make deploy-bundle 再部署。
FROM ghcr.io/actions/actions-runner:2.338.2@sha256:4037925f16bd0626196684aff1853dabd242675c82efe08f0a2d376694738d19

USER root

# shellcheck 不用 apt 的版本：底層是 Ubuntu 24.04，apt 是 0.9.0，GitHub-hosted 的 ubuntu-latest（26.04）是 0.11.0，
# 兩版的規則不同，同一支腳本一邊過一邊不過（2026-12-10 實測的 SC2015）。改從官方 release 下載，sha256 取自
# GitHub release asset 的 digest。ubuntu-latest 升級 shellcheck 時一起改這裡
ADD --checksum=sha256:b7af85e41cc99489dcc21d66c6d5f3685138f06d34651e6d34b42ec6d54fe6f6 \
    https://github.com/koalaman/shellcheck/releases/download/v0.11.0/shellcheck-v0.11.0.linux.x86_64.tar.gz \
    /tmp/shellcheck.tar.gz
RUN tar -xzf /tmp/shellcheck.tar.gz -C /tmp \
    && install -m 0755 /tmp/shellcheck-v0.11.0/shellcheck /usr/local/bin/shellcheck \
    && rm -rf /tmp/shellcheck.tar.gz /tmp/shellcheck-v0.11.0

# CI job 需要的其他工具：git、make、python3、perl（docs 腳本）、libxml2-utils（xmllint）、jq（驗證 repo 的 lint）。
# 拿掉 sudo，runner 也退出 sudo 與 docker 群組：官方映像讓 runner 免密碼 sudo，Pod 雖然不准提權
# （allowPrivilegeEscalation: false），映像本身也不留這條路。SUDO_FORCE_REMOVE：沒有 root 密碼時
# Ubuntu 的 sudo 套件拒絕移除，要明講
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
