# Entry point for development and checks. Requires: uv, git, bash, shellcheck, Go, Node.js (rulesync runs through npx); ansible-check runs ansible-core and ansible-lint through uvx.
# CI (.github/workflows/ci.yml) runs every item of make check; run make check locally before committing as well.
SHELL := bash
# pipefail: in a recipe, the exit code of `command | filter` must be the first command's, otherwise a failure is swallowed.
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# Pin the rulesync version: different versions produce different files, and unpinned they overwrite each other across machines.
# To upgrade, change it here, rerun `make rulesync`, and commit the output together.
RULESYNC_VERSION := 16.21.0
# CI passes the PR base (for example origin/main) so the docs file-name lock compares the whole PR; leave empty locally.
DOCS_BASE ?=

# The Ansible tools run pinned versions through uvx (not installed into the project environment). When upgrading, confirm together that ansible-lint supports that ansible-core.
ANSIBLE_CORE_VERSION := 2.22.1
ANSIBLE_LINT_VERSION := 26.11.1
ANSIBLE_ARGS ?=
# Deploying always needs ENV=<env> (a directory name under inventories/); there is no default, to avoid hitting the wrong host.
# INVENTORIES_DIR is overridden only by tests.
ENV ?=
INVENTORIES_DIR ?= inventories
INVENTORY = $(INVENTORIES_DIR)/$(ENV)/hosts.yml
ANSIBLE_PLAYBOOK ?= uvx --from ansible-core==$(ANSIBLE_CORE_VERSION) ansible-playbook
# The ci-pat-store tool runs ansible-core's VaultLib in a temporary uv environment (ansible-core 2.22 needs Python 3.13 or later).
SECRETS_PYTHON := >=3.13
PYYAML_VERSION := 6.0.4
SECRETS_TOOL ?= uv run --no-project --python '$(SECRETS_PYTHON)' --with ansible-core==$(ANSIBLE_CORE_VERSION) --with pyyaml==$(PYYAML_VERSION) python scripts/secrets_vault.py
# Which PAT ci-pat-store stores: listener, probe (the reconcile job's PAT, which keeps the probe name) or both.
FOR ?=
# deploy-runner and deploy-site: ask for the vault password only when this environment has an encrypted PAT file (without one, fall back to environment variables and a prompt).
# remove-runner does not use it: removal does not read the encrypted file
CI_PAT_VAULT = $(INVENTORIES_DIR)/$(ENV)/ci-runner.vault
CI_PAT_VAULT_ARGS = $(if $(wildcard $(CI_PAT_VAULT)),--ask-vault-pass)
# The syntax check runs on every playbook that exists; deploy_*.yml, bundle.yml and site.yml added later are picked up automatically.
PLAYBOOKS := $(wildcard site.yml deploy_*.yml bundle.yml)

.PHONY: help doctor install format format-check test hygiene-check shellcheck go-check \
	rulesync rulesync-check docs docs-check ansible-check deploy-inventory \
	deploy-bundle deploy-k3s deploy-k3s-check deploy-observability deploy-observability-check \
	deploy-runner deploy-runner-check remove-runner deploy-site deploy-site-check ci-pat-store check

help:
	@echo "Setup"
	@echo "  make doctor          check that the needed tools are installed and print the install command for anything missing (checks only, installs nothing)"
	@echo "  make install         install dependencies (uv sync) and enable the pre-commit hook in .githooks/"
	@echo ""
	@echo "Daily"
	@echo "  make format          ruff auto-fix and formatting"
	@echo "  make test            run pytest"
	@echo "  make rulesync        regenerate CLAUDE.md, AGENTS.md, .agents/, .claude/ and .cursor/ from .rulesync/"
	@echo "  make docs            regenerate the PRD, spec and ADR dashboards (removes the in-progress tags of implemented PRDs)"
	@echo ""
	@echo "Before committing"
	@echo "  make check           format-check test hygiene-check shellcheck go-check rulesync-check docs-check ansible-check"
	@echo "  make ansible-check   run syntax-check on every playbook with the example inventories, then ansible-lint"
	@echo "  make format-check    ruff lint and format check, no file changes"
	@echo "  make hygiene-check   scan tracked files for keys and credentials"
	@echo "  make shellcheck      check the shell scripts in scripts/, .githooks/ and images/"
	@echo "  make go-check        gofmt, go vet and go test for ci-scheduler (with -race when cgo is available)"
	@echo "  make rulesync-check  regenerate the AI config and confirm it matches the working tree"
	@echo "  make docs-check      format and dashboard checks for PRDs, specs and ADRs, plus Markdown relative link and anchor checks and bilingual page pairing and sync checks"
	@echo ""
	@echo "Deploy (run on the Mac and reach hosts over SSH; always needs ENV=<env>, and without it the available environments are listed; pass extra arguments with ANSIBLE_ARGS=-K)"
	@echo "  make deploy-bundle                   bundle.yml: package what airgap needs on the Mac (no ENV needed; k3s and helm are bundled for both amd64 and arm64; needs skopeo, docker buildx and helm)"
	@echo "  make deploy-site ENV=local           site.yml: after preflight, run k3s, the observability stack and the shared pool in order (PATs are read the same way as deploy-runner)"
	@echo "  make deploy-site-check ENV=local     site.yml --check --diff (no PAT prompt, no Secret created)"
	@echo "  make deploy-k3s ENV=local            deploy_k3s.yml: install k3s and helm"
	@echo "  make deploy-k3s-check ENV=local      deploy_k3s.yml --check --diff"
	@echo "  make deploy-observability ENV=local          deploy_observability.yml: install Loki, Grafana and Alloy"
	@echo "  make deploy-observability-check ENV=local    deploy_observability.yml --check --diff"
	@echo "  make deploy-runner ENV=local         deploy_runner.yml: deploy or upgrade the shared pool (PATs are read from inventories/<env>/ci-runner.vault and the vault password is asked for; without an encrypted file, CI_LISTENER_PAT and CI_PROBE_PAT are read, or you are prompted)"
	@echo "  make deploy-runner-check ENV=local   deploy_runner.yml --check --diff (no PAT prompt, no Secret created)"
	@echo "  make remove-runner ENV=local         deploy_runner.yml -e github_runner_state=absent: remove the shared pool (no PAT needed, the encrypted file is not read, no vault password asked)"
	@echo "  make ci-pat-store FOR=<listener|probe|both> [ENV=local]  read one GitHub PAT (probe is the reconcile job's) without echo and encrypt it into inventories/<env>/ci-runner.vault (not committed; back it up separately)"

doctor:
	@bash scripts/doctor.sh

install:
	uv sync --locked
	git config core.hooksPath .githooks
	@echo "Enabled .githooks/pre-commit (docs governance)."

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
	@command -v shellcheck >/dev/null || { echo "shellcheck: not installed. On macOS use brew install shellcheck."; exit 1; }
	git ls-files -z 'scripts/*.sh' '.githooks/*' 'images/*.sh' | xargs -0 shellcheck

# The CI runner listener and reconcile job (ci-scheduler/). Any output from gofmt -l means unformatted files, and the target fails.
go-check:
	@command -v go >/dev/null || { echo "go: not installed. On macOS use brew install go."; exit 1; }
	@cd ci-scheduler && unformatted="$$(gofmt -l .)" && if [ -n "$$unformatted" ]; then echo "Not formatted: $$unformatted (run gofmt -w ci-scheduler)"; exit 1; fi
	cd ci-scheduler && go vet ./...
	@# -race needs cgo: the self-hosted runner image has no C compiler (CGO_ENABLED=0), so there the tests run without -race
	@cd ci-scheduler && if [ "$$(go env CGO_ENABLED)" = 1 ]; then \
		echo 'go test -race ./...'; go test -race ./...; \
	else \
		echo 'go-check: no C compiler (CGO_ENABLED=0), running go test ./... without -race'; go test ./...; \
	fi

rulesync:
	npx -y rulesync@$(RULESYNC_VERSION) generate

# The output must match what is committed, and there must be no files without a source in .rulesync/.
# Note: rulesync deletes skills in .claude/skills/ that have no source; put personal skills in ~/.claude/skills/.
rulesync-check:
	npx -y rulesync@$(RULESYNC_VERSION) generate
	@if ! git diff --quiet -- CLAUDE.md AGENTS.md .agents .claude .cursor \
		|| [ -n "$$(git ls-files --others --exclude-standard -- CLAUDE.md AGENTS.md .agents .claude .cursor)" ]; then \
		git status --short -- CLAUDE.md AGENTS.md .agents .claude .cursor; \
		echo "rulesync-check: the generated output does not match the working tree. After changing .rulesync/, run make rulesync and git add the output to commit it together; do not edit CLAUDE.md, AGENTS.md or the copies under .claude/ and .agents/ directly."; \
		exit 1; \
	fi

# The spec script returns 3 when it removes the tags of implemented PRDs (git add the files it changed yourself); that is not a failure, so continue regenerating the ADR dashboard.
docs:
	bash scripts/docs-governance-prd.sh dashboard
	rc=0; bash scripts/docs-governance-spec.sh || rc=$$?; [ $$rc -eq 0 ] || [ $$rc -eq 3 ]
	bash scripts/docs-governance-adr.sh dashboard

docs-check:
	bash scripts/docs-governance-prd.sh check $(DOCS_BASE)
	bash scripts/docs-governance-spec.sh check
	bash scripts/docs-governance-adr.sh check $(DOCS_BASE)
	python3 scripts/docs_i18n.py links
	python3 scripts/docs_i18n.py check $(DOCS_BASE)

# Syntax and lint only; connects to no host. Every environment's example inventory must pass: each playbook runs once per example.
ansible-check:
	@test -n "$(PLAYBOOKS)" || { echo "ansible-check: no playbook found."; exit 1; }
	@for inventory in $(INVENTORIES_DIR)/*/hosts.example.yml; do \
		for playbook in $(PLAYBOOKS); do \
			echo "syntax-check $$playbook ($$inventory)"; \
			uvx --from ansible-core==$(ANSIBLE_CORE_VERSION) ansible-playbook \
				--syntax-check --inventory "$$inventory" "$$playbook" || exit 1; \
		done; \
	done
	uvx --from ansible-lint==$(ANSIBLE_LINT_VERSION) --with ansible-core==$(ANSIBLE_CORE_VERSION) \
		ansible-lint --profile production

# Common pre-deploy checks: environment name, hosts.yml, host_vars. The real files are not in git and must be copied from the examples.
deploy-inventory:
	@envs=$$(ls -1 $(INVENTORIES_DIR) | tr '\n' ' '); \
	if [ -z "$(ENV)" ]; then \
		echo "Specify an environment: make $(MAKECMDGOALS) ENV=<env>. Available environments: $$envs"; exit 1; \
	fi; \
	if [ ! -d "$(INVENTORIES_DIR)/$(ENV)" ]; then \
		echo "Environment $(ENV) not found. Available environments: $$envs"; exit 1; \
	fi; \
	if [ ! -f "$(INVENTORY)" ]; then \
		echo "$(INVENTORY) not found: first copy $(INVENTORIES_DIR)/$(ENV)/hosts.example.yml to hosts.yml, then copy host_vars/<host>.example.yml to host_vars/<host>.yml and fill it in."; exit 1; \
	fi; \
	if ! ls $(INVENTORIES_DIR)/$(ENV)/host_vars/*.yml 2>/dev/null | grep -qv '\.example\.yml$$'; then \
		echo "$(INVENTORIES_DIR)/$(ENV)/host_vars/ has no filled-in <host>.yml: copy host_vars/<host>.example.yml to host_vars/<host>.yml and fill it in (not committed to git)."; exit 1; \
	fi

# Bundling runs locally on the Mac (localhost) and needs no ENV or inventory. --check cannot be used: --check skips every command, so nothing would be bundled.
# Without reading an inventory the host architecture is unknown, so it is not specified: k3s and helm are bundled for every host architecture (bundle_host_archs),
# and deploy picks the one matching the inventory's host_arch; images are always image_arch (amd64).
deploy-bundle:
	$(ANSIBLE_PLAYBOOK) --inventory localhost, bundle.yml $(ANSIBLE_ARGS)

# The real deploy. Run make deploy-bundle first, then dry-run with the matching -check target, and run for real only when it looks fine.
deploy-k3s: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_k3s.yml $(ANSIBLE_ARGS)

deploy-k3s-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_k3s.yml --check --diff $(ANSIBLE_ARGS)

deploy-observability: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_observability.yml $(ANSIBLE_ARGS)

deploy-observability-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_observability.yml --check --diff $(ANSIBLE_ARGS)

# Everything: site.yml imports the three deploy playbooks in order, and the last one is deploy_runner.yml, so the vault arguments are the same as deploy-runner.
# --ask-vault-pass asks for the password at the very start of the playbook, not after k3s and the observability stack are installed.
deploy-site: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) site.yml $(CI_PAT_VAULT_ARGS) $(ANSIBLE_ARGS)

deploy-site-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) site.yml --check --diff $(ANSIBLE_ARGS)

# Shared pool: deploy_runner.yml reads the PATs on the Mac from inventories/<env>/ci-runner.vault (--ask-vault-pass is added when this file exists);
# without an encrypted file it reads the CI_LISTENER_PAT and CI_PROBE_PAT environment variables or prompts (the playbook reads them itself, and they never reach the command line).
# --check never reads the encrypted file, never asks, and never creates a Secret.
deploy-runner: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml $(CI_PAT_VAULT_ARGS) $(ANSIBLE_ARGS)

deploy-runner-check: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml --check --diff $(ANSIBLE_ARGS)

# Remove the shared pool: no PAT is needed, so --ask-vault-pass is not passed (deploy_runner.yml does not read the encrypted file when absent either)
remove-runner: deploy-inventory
	$(ANSIBLE_PLAYBOOK) --inventory $(INVENTORY) deploy_runner.yml -e github_runner_state=absent $(ANSIBLE_ARGS)

# Values are never substituted into the shell as code: shq wraps each value in a single-quoted string (an embedded ' becomes '\''), it is assigned to a shell variable, and only "$$VAR" is referenced afterwards.
shq = '$(subst ','\'',$(1))'

# Runs on the Mac. The tool asks for the PAT and vault password with non-echoing prompts, never through environment variables or arguments. ENV defaults to local.
ci-pat-store:
	@FOR=$(call shq,$(FOR)); ENV=$(call shq,$(or $(ENV),local)); INVENTORIES_DIR=$(call shq,$(INVENTORIES_DIR)); \
	if [ -z "$$FOR" ]; then echo "Specify FOR=<listener|probe|both>: make ci-pat-store FOR=both"; exit 1; fi; \
	$(SECRETS_TOOL) pat-store --for "$$FOR" --env "$$ENV" --inventories-dir "$$INVENTORIES_DIR"

check: format-check test hygiene-check shellcheck go-check rulesync-check docs-check ansible-check
