#!/usr/bin/env bash
# Check that the tools needed for development and deployment are installed, and print the install command for anything missing. Checks only; installs nothing.
# Usage: make doctor (or bash scripts/doctor.sh). Exits 1 when a required tool is missing.
set -euo pipefail

os="$(uname -s)"
missing=0

hint() {
    # $1/$2: the brew/apt install command, copy-pasteable as is ("" when there is none)
    # $3/$4: an optional note for macOS/Linux, printed on its own line so it never ends up in the command
    local cmd="$2" note="${4:-}"
    if [ "$os" = "Darwin" ]; then
        cmd="$1" note="${3:-}"
    fi
    if [ -n "$cmd" ]; then
        echo "    Install: $cmd"
    fi
    if [ -n "$note" ]; then
        echo "    Note: $note"
    fi
}

check() {
    # $1: level (required / deploy), $2: command, $3: command that prints the version, $4: brew, $5: apt,
    # $6/$7: optional macOS/Linux note (see hint)
    local level="$1" cmd="$2" version_cmd="$3" brew="$4" apt="$5" brew_note="${6:-}" apt_note="${7:-}"
    if command -v "$cmd" >/dev/null 2>&1; then
        printf '[ok] %-10s %s\n' "$cmd" "$(eval "$version_cmd" 2>/dev/null | head -1)"
    else
        printf '[missing] %-10s (%s)\n' "$cmd" "$level"
        hint "$brew" "$apt" "$brew_note" "$apt_note"
        if [ "$level" = "required" ]; then
            missing=1
        fi
    fi
}

echo "Development (needed by make check)"
check required git "git --version" "brew install git" "sudo apt install git"
check required uv "uv --version" "brew install uv" "curl -LsSf https://astral.sh/uv/install.sh | sh"
check required helm "helm version --short" "brew install helm" "" "" "See https://helm.sh/docs/intro/install/"
check required shellcheck "shellcheck --version | sed -n 2p" "brew install shellcheck" "sudo apt install shellcheck"
check required go "go version" "brew install go" "" "" "See https://go.dev/doc/install"
check required node "node --version" "brew install node" "sudo apt install nodejs npm"
check required docker "docker --version" "brew install --cask docker" "" \
    "Open Docker Desktop once after installing." "See https://docs.docker.com/engine/install/ubuntu/"

if command -v docker >/dev/null 2>&1; then
    if docker buildx version >/dev/null 2>&1; then
        printf '[ok] %-10s %s\n' "buildx" "$(docker buildx version | head -1)"
    else
        printf '[missing] %-10s (required)\n' "buildx"
        hint "" "sudo apt install docker-buildx-plugin" "Bundled with Docker Desktop; update Docker Desktop."
        missing=1
    fi
    if ! docker info >/dev/null 2>&1; then
        echo "[warn] docker is installed but the daemon is not running (on macOS, open Docker Desktop first); the alloy validate tests will fail."
    fi
fi

echo ""
echo "Deployment (needed to bundle on the Mac and deploy over SSH; Ansible runs a pinned version through uvx, so do not install it yourself)"
check deploy skopeo "skopeo --version" "brew install skopeo" "sudo apt install skopeo"
check deploy python3 "python3 --version" "brew install python" "sudo apt install python3"
check deploy orb "orb version" "brew install orbstack" "" \
    "OrbStack runs the machine for the local environment." "macOS only; the local environment is not used on Linux."

echo ""
if [ "$missing" -ne 0 ]; then
    echo "A required tool is missing. Install it and run make doctor again."
    exit 1
fi
echo "All required tools are installed."
