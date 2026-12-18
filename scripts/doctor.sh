#!/usr/bin/env bash
# 檢查開發與部署需要的工具有沒有裝好，缺什麼就印出安裝指令。只檢查，不安裝任何東西。
# 用法：make doctor（或 bash scripts/doctor.sh）。有缺「必要」工具時以 1 結束。
set -euo pipefail

os="$(uname -s)"
missing=0

hint() {
    # $1: brew 的安裝指令，$2: apt 的安裝指令
    if [ "$os" = "Darwin" ]; then
        echo "    安裝：$1"
    else
        echo "    安裝：$2"
    fi
}

check() {
    # $1: 層級（必要／部署用），$2: 指令，$3: 印版本的指令，$4: brew，$5: apt
    local level="$1" cmd="$2" version_cmd="$3" brew="$4" apt="$5"
    if command -v "$cmd" >/dev/null 2>&1; then
        printf '[通過] %-10s %s\n' "$cmd" "$(eval "$version_cmd" 2>/dev/null | head -1)"
    else
        printf '[缺少] %-10s（%s）\n' "$cmd" "$level"
        hint "$brew" "$apt"
        if [ "$level" = "必要" ]; then
            missing=1
        fi
    fi
}

echo "開發（make check 需要）"
check 必要 git "git --version" "brew install git" "sudo apt install git"
check 必要 uv "uv --version" "brew install uv" "curl -LsSf https://astral.sh/uv/install.sh | sh"
check 必要 helm "helm version --short" "brew install helm" "見 https://helm.sh/docs/intro/install/"
check 必要 shellcheck "shellcheck --version | sed -n 2p" "brew install shellcheck" "sudo apt install shellcheck"
check 必要 go "go version" "brew install go" "見 https://go.dev/doc/install"
check 必要 node "node --version" "brew install node" "sudo apt install nodejs npm"
check 必要 docker "docker --version" "brew install --cask docker（裝完開一次 Docker Desktop）" "見 https://docs.docker.com/engine/install/ubuntu/"

if command -v docker >/dev/null 2>&1; then
    if docker buildx version >/dev/null 2>&1; then
        printf '[通過] %-10s %s\n' "buildx" "$(docker buildx version | head -1)"
    else
        printf '[缺少] %-10s（必要）\n' "buildx"
        hint "Docker Desktop 內建；更新 Docker Desktop" "sudo apt install docker-buildx-plugin"
        missing=1
    fi
    if ! docker info >/dev/null 2>&1; then
        echo "[注意] docker 已安裝但 daemon 沒在跑（macOS 要先開 Docker Desktop）；alloy validate 的測試會失敗。"
    fi
fi

echo ""
echo "部署（在 Mac 上打包與經 SSH 部署時需要；Ansible 由 uvx 跑固定版本，不用自己裝）"
check 部署用 skopeo "skopeo --version" "brew install skopeo" "sudo apt install skopeo"
check 部署用 python3 "python3 --version" "brew install python" "sudo apt install python3"
check 部署用 orb "orb version" "brew install orbstack（本機環境 local 用的 OrbStack 機器）" "只有 macOS 有；Linux 上不用本機環境"

echo ""
if [ "$missing" -ne 0 ]; then
    echo "有必要的工具沒裝，裝好再跑一次 make doctor。"
    exit 1
fi
echo "必要的工具都在。"
