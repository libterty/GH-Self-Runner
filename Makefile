# 開發與檢查的入口。需要：uv、git、bash、shellcheck、Go、Node.js（rulesync 用 npx）；ansible-check 用 uvx 跑 ansible-core 與 ansible-lint。
# CI（.github/workflows/ci.yml）跑的就是 make check 的全部項目；commit 前一樣要在本機跑 make check。
SHELL := bash
# pipefail：recipe 裡 `指令 | 過濾` 的結束碼要是前面那個指令的，不然失敗會被吞掉。
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# rulesync 的版本要鎖住：不同版本產出的檔案不一樣，沒鎖時會在不同機器上互相改來改去。
# 要升版就改這裡，重跑 `make rulesync`，把產出一起 commit。
RULESYNC_VERSION := 16.21.0
# CI 傳 PR 的 base（例如 origin/main），讓文件的檔名鎖比對整個 PR；本機留空。
DOCS_BASE ?=

# Ansible 的工具用 uvx 跑固定版本（不裝進專案環境）。升版時兩個一起確認 ansible-lint 支援該 ansible-core。
ANSIBLE_CORE_VERSION := 2.22.1
ANSIBLE_LINT_VERSION := 26.11.1
ANSIBLE_ARGS ?=
# 部署一律要 ENV=<環境>（inventories/ 底下的目錄名稱）；沒有預設值，避免打到錯的主機。
# INVENTORIES_DIR 只有測試會覆寫。
ENV ?=
INVENTORIES_DIR ?= inventories
INVENTORY = $(INVENTORIES_DIR)/$(ENV)/hosts.yml
ANSIBLE_PLAYBOOK ?= uvx --from ansible-core==$(ANSIBLE_CORE_VERSION) ansible-playbook
# ci-pat-store 的工具在 uv 的臨時環境裡跑 ansible-core 的 VaultLib（ansible-core 2.22 要 Python 3.13 以上）。
SECRETS_PYTHON := >=3.13
PYYAML_VERSION := 6.0.4
SECRETS_TOOL ?= uv run --no-project --python '$(SECRETS_PYTHON)' --with ansible-core==$(ANSIBLE_CORE_VERSION) --with pyyaml==$(PYYAML_VERSION) python scripts/secrets_vault.py
# ci-pat-store 存哪一把：listener、probe 或 both。
FOR ?=
# deploy-runner 與 deploy-site：這個環境有 PAT 的加密檔時才問 vault 密碼（沒有加密檔就退回環境變數與提示輸入）。
# remove-runner 不用它：移除不讀加密檔
CI_PAT_VAULT = $(INVENTORIES_DIR)/$(ENV)/ci-runner.vault
CI_PAT_VAULT_ARGS = $(if $(wildcard $(CI_PAT_VAULT)),--ask-vault-pass)
# 語法檢查時對每個存在的 playbook 跑；之後新增的 deploy_*.yml、bundle.yml、site.yml 會自動加進來。
PLAYBOOKS := $(wildcard site.yml deploy_*.yml bundle.yml)

.PHONY: help doctor install format format-check test hygiene-check shellcheck go-check \
	rulesync rulesync-check docs docs-check ansible-check deploy-inventory \
	deploy-bundle deploy-k3s deploy-k3s-check deploy-observability deploy-observability-check \
	deploy-runner deploy-runner-check remove-runner deploy-site deploy-site-check ci-pat-store check

help:
	@echo "設定"
	@echo "  make doctor          檢查需要的工具裝了沒，缺什麼就印出安裝指令（只檢查，不安裝）"
	@echo "  make install         安裝依賴（uv sync），並啟用 .githooks/ 的 pre-commit"
	@echo ""
	@echo "日常"
	@echo "  make format          ruff 自動修正與排版"
	@echo "  make test            跑 pytest"
	@echo "  make rulesync        從 .rulesync/ 重產 CLAUDE.md、AGENTS.md、.agents/、.claude/、.cursor/"
	@echo "  make docs            重產 PRD、spec、ADR 三個看板（會拔掉已實作 PRD 的施工標籤）"
	@echo ""
	@echo "提交前"
	@echo "  make check           format-check test hygiene-check shellcheck go-check rulesync-check docs-check ansible-check"
	@echo "  make ansible-check   用範例 inventory 對所有 playbook 跑 syntax-check，再跑 ansible-lint"
	@echo "  make format-check    ruff lint 與排版檢查，不改檔"
	@echo "  make hygiene-check   掃 git 追蹤的檔案有沒有金鑰與憑證"
	@echo "  make shellcheck      檢查 scripts/、.githooks/ 與 images/ 的 shell"
	@echo "  make go-check        ci-scheduler 的 gofmt、go vet、go test（有 cgo 時帶 -race）"
	@echo "  make rulesync-check  重產 AI 設定並確認跟暫存區一致"
	@echo "  make docs-check      PRD、spec、ADR 的格式與看板檢查，加上 Markdown 相對連結與 anchor 檢查"
	@echo ""
	@echo "部署（在 Mac 上跑，經 SSH 連主機；一律要 ENV=<環境>，不給就列出可用的環境；ANSIBLE_ARGS=-K 傳額外參數）"
	@echo "  make deploy-bundle                   bundle.yml：在 Mac 打包 airgap 要用的東西（不需要 ENV；k3s 與 helm 的 amd64、arm64 都打包；要 skopeo、docker buildx、helm）"
	@echo "  make deploy-site ENV=local           site.yml：preflight 之後依序跑 k3s、觀測元件、共用池（PAT 的讀法同 deploy-runner）"
	@echo "  make deploy-site-check ENV=local     site.yml --check --diff（不問 PAT、不建 Secret）"
	@echo "  make deploy-k3s ENV=local            deploy_k3s.yml：裝 k3s 與 helm"
	@echo "  make deploy-k3s-check ENV=local      deploy_k3s.yml --check --diff"
	@echo "  make deploy-observability ENV=local          deploy_observability.yml：裝 Loki、Grafana、Alloy"
	@echo "  make deploy-observability-check ENV=local    deploy_observability.yml --check --diff"
	@echo "  make deploy-runner ENV=local         deploy_runner.yml：部署共用池、升版（PAT 從 inventories/<環境>/ci-runner.vault 讀，會問 vault 密碼；沒有加密檔時讀 CI_LISTENER_PAT、CI_PROBE_PAT 或照提示輸入）"
	@echo "  make deploy-runner-check ENV=local   deploy_runner.yml --check --diff（不問 PAT、不建 Secret）"
	@echo "  make remove-runner ENV=local         deploy_runner.yml -e github_runner_state=absent：移除共用池（不要 PAT，不讀加密檔、不問 vault 密碼）"
	@echo "  make ci-pat-store FOR=<listener|probe|both> [ENV=local]  不回顯地讀一把 GitHub PAT，加密進 inventories/<環境>/ci-runner.vault（不進版控，要另外備份）"

doctor:
	@bash scripts/doctor.sh

install:
	uv sync --locked
	git config core.hooksPath .githooks
	@echo "已啟用 .githooks/pre-commit（文件治理）。"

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
	git ls-files -z 'scripts/*.sh' '.githooks/*' 'images/*.sh' | xargs -0 shellcheck

# CI runner 的 listener 與探測（ci-scheduler/）。gofmt -l 有輸出代表沒排版，直接失敗。
go-check:
	@command -v go >/dev/null || { echo "go：沒有安裝。macOS 用 brew install go。"; exit 1; }
	@cd ci-scheduler && unformatted="$$(gofmt -l .)" && if [ -n "$$unformatted" ]; then echo "沒排版：$$unformatted（跑 gofmt -w ci-scheduler）"; exit 1; fi
	cd ci-scheduler && go vet ./...
	@# -race 需要 cgo：self-hosted runner 的映像沒有 C 編譯器（CGO_ENABLED=0），那裡改跑不帶 -race 的測試
	@cd ci-scheduler && if [ "$$(go env CGO_ENABLED)" = 1 ]; then \
		echo 'go test -race ./...'; go test -race ./...; \
	else \
		echo 'go-check：沒有 C 編譯器（CGO_ENABLED=0），不帶 -race 跑 go test ./...'; go test ./...; \
	fi

rulesync:
	npx -y rulesync@$(RULESYNC_VERSION) generate

# 產出要跟 commit 的一致，而且不能有 .rulesync/ 沒有來源的檔案。
# 注意：rulesync 會刪掉 .claude/skills/ 裡沒有來源的 skill，個人 skill 請放 ~/.claude/skills/。
rulesync-check:
	npx -y rulesync@$(RULESYNC_VERSION) generate
	@if ! git diff --quiet -- CLAUDE.md AGENTS.md .agents .claude .cursor \
		|| [ -n "$$(git ls-files --others --exclude-standard -- CLAUDE.md AGENTS.md .agents .claude .cursor)" ]; then \
		git status --short -- CLAUDE.md AGENTS.md .agents .claude .cursor; \
		echo "rulesync-check：產出跟暫存區不一致。改 .rulesync/ 之後跑 make rulesync，把產出 git add 進來一起 commit；不要直接改 CLAUDE.md、AGENTS.md 或 .claude/、.agents/ 底下的副本。"; \
		exit 1; \
	fi

# spec 腳本在拔掉已實作 PRD 的標籤時回 3（被改到的檔案要自己 git add），不算失敗，繼續重產 ADR 看板。
docs:
	bash scripts/docs-governance-prd.sh dashboard
	rc=0; bash scripts/docs-governance-spec.sh || rc=$$?; [ $$rc -eq 0 ] || [ $$rc -eq 3 ]
	bash scripts/docs-governance-adr.sh dashboard

docs-check:
	bash scripts/docs-governance-prd.sh check $(DOCS_BASE)
	bash scripts/docs-governance-spec.sh check
	bash scripts/docs-governance-adr.sh check $(DOCS_BASE)
	python3 scripts/docs_i18n.py links

# 只做語法與 lint，不連任何主機。每個環境的範例 inventory 都要過：每個 playbook 對每份範例各跑一次。
ansible-check:
	@test -n "$(PLAYBOOKS)" || { echo "ansible-check：找不到任何 playbook。"; exit 1; }
	@for inventory in $(INVENTORIES_DIR)/*/hosts.example.yml; do \
		for playbook in $(PLAYBOOKS); do \
			echo "syntax-check $$playbook ($$inventory)"; \
			uvx --from ansible-core==$(ANSIBLE_CORE_VERSION) ansible-playbook \
				--syntax-check --inventory "$$inventory" "$$playbook" || exit 1; \
		done; \
	done
	uvx --from ansible-lint==$(ANSIBLE_LINT_VERSION) --with ansible-core==$(ANSIBLE_CORE_VERSION) \
		ansible-lint --profile production

# 部署前的共同檢查：環境名稱、hosts.yml、host_vars。實際的檔案不進 git，要從範例複製。
deploy-inventory:
	@envs=$$(ls -1 $(INVENTORIES_DIR) | tr '\n' ' '); \
	if [ -z "$(ENV)" ]; then \
		echo "要指定環境：make $(MAKECMDGOALS) ENV=<環境>。可用的環境：$$envs"; exit 1; \
	fi; \
	if [ ! -d "$(INVENTORIES_DIR)/$(ENV)" ]; then \
		echo "找不到環境 $(ENV)。可用的環境：$$envs"; exit 1; \
	fi; \
	if [ ! -f "$(INVENTORY)" ]; then \
		echo "找不到 $(INVENTORY)：先把 $(INVENTORIES_DIR)/$(ENV)/hosts.example.yml 複製成 hosts.yml，再把 host_vars/<主機>.example.yml 複製成 host_vars/<主機>.yml 並填好。"; exit 1; \
	fi; \
	if ! ls $(INVENTORIES_DIR)/$(ENV)/host_vars/*.yml 2>/dev/null | grep -qv '\.example\.yml$$'; then \
		echo "$(INVENTORIES_DIR)/$(ENV)/host_vars/ 底下沒有填好的 <主機>.yml：把 host_vars/<主機>.example.yml 複製成 host_vars/<主機>.yml 並填好（不進 git）。"; exit 1; \
	fi

# 打包在 Mac 本機跑（localhost），不需要 ENV 與 inventory。不能用 --check：--check 會跳過所有 command，打包等於沒做。
# 不讀 inventory 就不知道主機的架構，所以不用指定：k3s 與 helm 的每個主機架構（bundle_host_archs）都打包，
# 部署時依 inventory 的 host_arch 取用；映像一律是 image_arch（amd64）。
deploy-bundle:
	$(ANSIBLE_PLAYBOOK) --inventory localhost, bundle.yml $(ANSIBLE_ARGS)

# 真的部署。先 make deploy-bundle，再用對應的 -check 目標 dry-run，確認沒問題才跑。
deploy-k3s: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_k3s.yml $(ANSIBLE_ARGS)

deploy-k3s-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_k3s.yml --check --diff $(ANSIBLE_ARGS)

deploy-observability: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_observability.yml $(ANSIBLE_ARGS)

deploy-observability-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_observability.yml --check --diff $(ANSIBLE_ARGS)

# 全部：site.yml 依序 import 三支 deploy playbook，最後一支是 deploy_runner.yml，所以 vault 的參數跟 deploy-runner 一樣。
# --ask-vault-pass 在 playbook 一開始就問密碼，不會等到裝完 k3s 與觀測元件才問。
deploy-site: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) site.yml $(CI_PAT_VAULT_ARGS) $(ANSIBLE_ARGS)

deploy-site-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) site.yml --check --diff $(ANSIBLE_ARGS)

# 共用池：PAT 由 deploy_runner.yml 在 Mac 上從 inventories/<環境>/ci-runner.vault 讀（有這個檔就加 --ask-vault-pass），
# 沒有加密檔時從環境變數 CI_LISTENER_PAT、CI_PROBE_PAT 讀或提示輸入（playbook 自己讀，不進指令列）。
# --check 一律不讀加密檔、不問、不建 Secret。
deploy-runner: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml $(CI_PAT_VAULT_ARGS) $(ANSIBLE_ARGS)

deploy-runner-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml --check --diff $(ANSIBLE_ARGS)

# 移除共用池：不要 PAT，所以不帶 --ask-vault-pass（deploy_runner.yml 在 absent 時也不讀加密檔）
remove-runner: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml -e github_runner_state=absent $(ANSIBLE_ARGS)

# 值不當程式碼代進 shell：每個值先用 shq 包成單引號字串（內含的 ' 換成 '\'' ），指派給 shell 變數，之後只引用 "$$VAR"。
shq = '$(subst ','\'',$(1))'

# 在 Mac 上跑。PAT 與 vault 密碼由工具用不回顯的提示問，不經環境變數或參數。ENV 預設 local。
ci-pat-store:
	@FOR=$(call shq,$(FOR)); ENV=$(call shq,$(or $(ENV),local)); INVENTORIES_DIR=$(call shq,$(INVENTORIES_DIR)); \
	if [ -z "$$FOR" ]; then echo "要指定 FOR=<listener|probe|both>：make ci-pat-store FOR=both"; exit 1; fi; \
	$(SECRETS_TOOL) pat-store --for "$$FOR" --env "$$ENV" --inventories-dir "$$INVENTORIES_DIR"

check: format-check test hygiene-check shellcheck go-check rulesync-check docs-check ansible-check
