#!/usr/bin/env bash
# 掃 git 追蹤（含已暫存）的檔案，找看起來像真實金鑰或憑證的字串。
#
# 只是最後一道網，不取代 secret 管理：金鑰一旦 push 出去就要當成外洩、立刻輪替，
# 從歷史裡刪掉也來不及。範例值請用官方文件的假值，並讓那一行帶 EXAMPLE 字樣。
#
# 檢查的輸出只有「檔名」或「檔名:行號」，絕不印命中的內容，否則 CI 記錄會把 token 再洩漏一次。
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

# 名稱與 ERE 一行一組，以 TAB 分隔。
PATTERNS="AWS access key	AKIA[0-9A-Z]{16}
私鑰	-----BEGIN ([A-Z]+ )?PRIVATE KEY-----
GitHub token	gh[pousr]_[A-Za-z0-9]{36}
GitHub fine-grained PAT	github_pat_[A-Za-z0-9_]{22,}
Slack token	xox[abpors]-[A-Za-z0-9-]{10,}
Google API key	AIza[0-9A-Za-z_-]{35}
Anthropic API key	sk-ant-[A-Za-z0-9_-]{20,}
OpenAI API key	sk-(proj-)?[A-Za-z0-9]{32,}"

bad=0
while IFS="$(printf '\t')" read -r name regex; do
    [ -n "$regex" ] || continue
    # -e：pattern 可能以 - 開頭（私鑰那條），不加會被當成選項。
    # 結束碼 1 是沒找到；其他非 0 是 git grep 本身出錯，要讓檢查失敗，不能當成通過。
    status=0
    raw=$(git grep --cached -nIE -e "$regex" -- . ':!scripts/hygiene-check.sh') || status=$?
    if [ "$status" -gt 1 ]; then
        echo "[錯誤] git grep 執行失敗（結束碼 ${status}），pattern：$name"
        bad=1
        continue
    fi
    # EXAMPLE 的判斷要看內容，所以先過濾再只留「檔名:行號」
    hits=$(printf '%s\n' "$raw" | grep -v 'EXAMPLE' | grep -v '^$' | cut -d: -f1,2 || true)
    if [ -n "$hits" ]; then
        echo "[錯誤] 疑似 ${name}（只列位置，不印內容）："
        # shellcheck disable=SC2001  # 多行輸出逐行縮排
        echo "$hits" | sed 's/^/  /'
        bad=1
    fi
done <<< "$PATTERNS"

# 加密檔一律不進版控（repo 會公開，公開的加密檔可以被離線暴力破解）。.gitignore 已經擋住
# inventories/*/ci-runner.vault，這裡再擋 git add -f 硬加進來的，以及任何第一行是 vault 標頭的檔案。
# 看 git index（已暫存的才是會被 commit 的），只印檔名，不印內容。
# shellcheck disable=SC2016  # 標頭本身含 $，要照字面比對
VAULT_HEADER='$ANSIBLE_VAULT;'
vault_files=$(git ls-files -- ':(glob)inventories/*/ci-runner.vault' ':(glob)**/*.vault')
while IFS= read -r f; do
    [ -n "$f" ] || continue
    echo "[錯誤] 加密檔不進版控（不印內容）：$f"
    bad=1
done <<< "$vault_files"
status=0
headed=$(git grep --cached -lIF -e "$VAULT_HEADER" -- . ':!scripts/hygiene-check.sh') || status=$?
if [ "$status" -gt 1 ]; then
    echo "[錯誤] git grep 執行失敗（結束碼 ${status}），vault 標頭的檢查"
    bad=1
fi
while IFS= read -r f; do
    [ -n "$f" ] || continue
    if [ "$(git show ":$f" | sed -n 1p | cut -c1-${#VAULT_HEADER})" = "$VAULT_HEADER" ]; then
        echo "[錯誤] 檔案是 ansible-vault 的加密檔，不進版控（不印內容）：$f"
        bad=1
    fi
done <<< "$headed"

if [ "$bad" = 0 ]; then
    echo "[通過] 沒有找到疑似金鑰或憑證。"
else
    echo "確認是假值的話，讓那一行帶 EXAMPLE 字樣；是真的就先輪替金鑰，再從檔案移除。"
fi
exit "$bad"
