#!/usr/bin/env bash
# Scan the tracked (including staged) files for strings that look like real keys or credentials.
#
# This is only a last safety net and does not replace secret management: once a key is pushed, treat it
# as leaked and rotate it immediately; deleting it from history is too late. For example values, use the
# fake values from official documentation and put the word EXAMPLE on that line.
#
# The output is only "file name" or "file name:line number" and never the matched content; otherwise the CI log would leak the token again.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

# One name and ERE per line, separated by a TAB.
PATTERNS="AWS access key	AKIA[0-9A-Z]{16}
private key	-----BEGIN ([A-Z]+ )?PRIVATE KEY-----
GitHub token	gh[pousr]_[A-Za-z0-9]{36}
GitHub fine-grained PAT	github_pat_[A-Za-z0-9_]{22,}
Slack token	xox[abpors]-[A-Za-z0-9-]{10,}
Google API key	AIza[0-9A-Za-z_-]{35}
Anthropic API key	sk-ant-[A-Za-z0-9_-]{20,}
OpenAI API key	sk-(proj-)?[A-Za-z0-9]{32,}"

bad=0
while IFS="$(printf '\t')" read -r name regex; do
    [ -n "$regex" ] || continue
    # -e: a pattern may start with - (the private key one); without it, it would be read as an option.
    # Exit code 1 means no match; any other non-zero code is git grep itself failing, which must fail the check and not count as a pass.
    status=0
    raw=$(git grep --cached -nIE -e "$regex" -- . ':!scripts/hygiene-check.sh') || status=$?
    if [ "$status" -gt 1 ]; then
        echo "[error] git grep failed (exit code ${status}), pattern: $name"
        bad=1
        continue
    fi
    # The EXAMPLE test needs the content, so filter first and then keep only "file name:line number"
    hits=$(printf '%s\n' "$raw" | grep -v 'EXAMPLE' | grep -v '^$' | cut -d: -f1,2 || true)
    if [ -n "$hits" ]; then
        echo "[error] Suspected ${name} (locations only, content not printed):"
        # shellcheck disable=SC2001  # indent the multi-line output line by line
        echo "$hits" | sed 's/^/  /'
        bad=1
    fi
done <<< "$PATTERNS"

# Encrypted files never go into version control (the repo is public, and a public encrypted file can be brute-forced offline).
# .gitignore already blocks inventories/*/ci-runner.vault; this also blocks files forced in with git add -f
# and any file whose first line is a vault header.
# It reads the git index (only staged files get committed) and prints file names only, never content.
# shellcheck disable=SC2016  # the header itself contains $ and must be matched literally
VAULT_HEADER='$ANSIBLE_VAULT;'
vault_files=$(git ls-files -- ':(glob)inventories/*/ci-runner.vault' ':(glob)**/*.vault')
while IFS= read -r f; do
    [ -n "$f" ] || continue
    echo "[error] Encrypted file must not be committed (content not printed): $f"
    bad=1
done <<< "$vault_files"
status=0
headed=$(git grep --cached -lIF -e "$VAULT_HEADER" -- . ':!scripts/hygiene-check.sh') || status=$?
if [ "$status" -gt 1 ]; then
    echo "[error] git grep failed (exit code ${status}) during the vault header check"
    bad=1
fi
while IFS= read -r f; do
    [ -n "$f" ] || continue
    if [ "$(git show ":$f" | sed -n 1p | cut -c1-${#VAULT_HEADER})" = "$VAULT_HEADER" ]; then
        echo "[error] File is ansible-vault encrypted and must not be committed (content not printed): $f"
        bad=1
    fi
done <<< "$headed"

if [ "$bad" = 0 ]; then
    echo "[ok] No suspected keys or credentials found."
else
    echo "If it is a fake value, put the word EXAMPLE on that line. If it is real, rotate the key first, then remove it from the file."
fi
exit "$bad"
