# 開發與檢查的入口。需要：uv、git、bash、shellcheck。
# CI 不跑 pytest 與 ruff format 檢查，commit 前要在本機跑 make check。
SHELL := bash
# pipefail：recipe 裡 `指令 | 過濾` 的結束碼要是前面那個指令的，不然失敗會被吞掉。
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

.PHONY: help doctor install format format-check test hygiene-check shellcheck check

help:
	@echo "設定"
	@echo "  make doctor          檢查需要的工具裝了沒，缺什麼就印出安裝指令（只檢查，不安裝）"
	@echo "  make install         安裝依賴（uv sync）"
	@echo ""
	@echo "日常"
	@echo "  make format          ruff 自動修正與排版"
	@echo "  make test            跑 pytest"
	@echo ""
	@echo "提交前"
	@echo "  make check           format-check test hygiene-check shellcheck"
	@echo "  make format-check    ruff lint 與排版檢查，不改檔"
	@echo "  make hygiene-check   掃 git 追蹤的檔案有沒有金鑰與憑證"
	@echo "  make shellcheck      檢查 scripts/ 與 .githooks/ 的 shell"

doctor:
	@bash scripts/doctor.sh

install:
	uv sync --locked

format:
	uv run --locked ruff check --fix .
	uv run --locked ruff format .

format-check:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

test:
	uv run --locked pytest

hygiene-check:
	bash scripts/hygiene-check.sh

shellcheck:
	@command -v shellcheck >/dev/null || { echo "shellcheck：沒有安裝。macOS 用 brew install shellcheck。"; exit 1; }
	git ls-files -z 'scripts/*.sh' '.githooks/*' | xargs -0 shellcheck

check: format-check test hygiene-check shellcheck
