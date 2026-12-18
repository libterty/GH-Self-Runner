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

# vault 檔（CI runner 的 PAT）：看 git index 的內容（已暫存的才是會被 commit 的），第一行必須是 vault 標頭。
# shellcheck disable=SC2016  # 標頭本身含 $，要照字面比對
VAULT_HEADER='$ANSIBLE_VAULT;1.1;AES256'
vault_files=$(git ls-files -- ':(glob)inventories/*/ci-runner.vault')
while IFS= read -r f; do
    [ -n "$f" ] || continue
    first=$(git show ":$f" | sed -n 1p)
    if [ "$first" != "$VAULT_HEADER" ]; then
        echo "[錯誤] 不是加密檔（第一行不是 ${VAULT_HEADER}），不印內容：$f"
        bad=1
    fi
done <<< "$vault_files"

if [ "$bad" = 0 ]; then
    echo "[通過] 沒有找到疑似金鑰或憑證。"
else
    echo "確認是假值的話，讓那一行帶 EXAMPLE 字樣；是真的就先輪替金鑰，再從檔案移除。"
fi
exit "$bad"
