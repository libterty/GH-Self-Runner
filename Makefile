# 開發與檢查的入口。需要：uv、git、bash、shellcheck、Node.js（rulesync 用 npx）。
# CI 不跑 pytest 與 ruff format 檢查，commit 前要在本機跑 make check。
SHELL := bash
# pipefail：recipe 裡 `指令 | 過濾` 的結束碼要是前面那個指令的，不然失敗會被吞掉。
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# rulesync 的版本要鎖住：不同版本產出的檔案不一樣，沒鎖時會在不同機器上互相改來改去。
# 要升版就改這裡，重跑 `make rulesync`，把產出一起 commit。
RULESYNC_VERSION := 16.21.0

.PHONY: help doctor install format format-check test hygiene-check shellcheck \
	rulesync rulesync-check check

help:
	@echo "設定"
	@echo "  make doctor          檢查需要的工具裝了沒，缺什麼就印出安裝指令（只檢查，不安裝）"
	@echo "  make install         安裝依賴（uv sync）"
	@echo ""
	@echo "日常"
	@echo "  make format          ruff 自動修正與排版"
	@echo "  make test            跑 pytest"
	@echo "  make rulesync        從 .rulesync/ 重產 CLAUDE.md、.claude/、.cursor/"
	@echo ""
	@echo "提交前"
	@echo "  make check           format-check test hygiene-check shellcheck rulesync-check"
	@echo "  make format-check    ruff lint 與排版檢查，不改檔"
	@echo "  make hygiene-check   掃 git 追蹤的檔案有沒有金鑰與憑證"
	@echo "  make shellcheck      檢查 scripts/ 與 .githooks/ 的 shell"
	@echo "  make rulesync-check  重產 AI 設定並確認跟暫存區一致"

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

rulesync:
	npx -y rulesync@$(RULESYNC_VERSION) generate

# 產出要跟 commit 的一致，而且不能有 .rulesync/ 沒有來源的檔案。
# 注意：rulesync 會刪掉 .claude/skills/ 裡沒有來源的 skill，個人 skill 請放 ~/.claude/skills/。
rulesync-check:
	npx -y rulesync@$(RULESYNC_VERSION) generate
	@if ! git diff --quiet -- CLAUDE.md .claude .cursor \
		|| [ -n "$$(git ls-files --others --exclude-standard -- CLAUDE.md .claude .cursor)" ]; then \
		git status --short -- CLAUDE.md .claude .cursor; \
		echo "rulesync-check：產出跟暫存區不一致。改 .rulesync/ 之後跑 make rulesync，把產出 git add 進來一起 commit；不要直接改 CLAUDE.md 或 .claude/ 底下的副本。"; \
		exit 1; \
	fi

check: format-check test hygiene-check shellcheck rulesync-check
