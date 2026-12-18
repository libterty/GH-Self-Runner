#!/usr/bin/env bash
# docs/adr/ 的治理：歷史不可改、檔名格式、流水號連續、frontmatter 必填欄位，然後重產索引看板。
#
# 用法：
#   bash scripts/docs-governance-adr.sh                  pre-commit 管線：檢查＋重產看板
#   bash scripts/docs-governance-adr.sh validate [<base>] 只檢查，不改檔
#   bash scripts/docs-governance-adr.sh dashboard         只重產 docs/adr/README.md 的看板
#   bash scripts/docs-governance-adr.sh check [<base>]    CI 用：檢查＋看板是否最新，不改檔
#
# <base> 是拿來比對「有沒有刪改既有 ADR」的起點（CI 傳 PR 的 base）。沒給時自動找
# 本機 dev／main／origin/dev／origin/main 裡離 HEAD 最近的 merge-base。
set -euo pipefail

ADR_DIR="docs/adr"
README_PATH="$ADR_DIR/README.md"
BEGIN_MARK="<!-- BEGIN_ADR_DASHBOARD -->"
END_MARK="<!-- END_ADR_DASHBOARD -->"

# 暫存檔都放在同一個目錄，EXIT 時整個刪掉（mktmp 常在子 shell 裡呼叫，陣列記不到）。
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

adr_files() {
    find "$ADR_DIR" -maxdepth 1 -type f -name '[0-9][0-9][0-9][0-9]-*.md' | LC_ALL=C sort
}

# 讀 frontmatter 的單一欄位。只認檔案第一行開始的 `---` 區塊；去掉首尾空白與外層引號，
# 還原 \" 跳脫。不用 xargs：xargs 會把值裡的引號當成語法，值帶雙引號時整列變空白而不報錯。
fm_field() {
    awk -v key="$2" '
        NR == 1 { if ($0 != "---") exit; next }
        /^---[[:space:]]*$/ { exit }
        index($0, key ":") == 1 {
            v = substr($0, length(key) + 2)
            sub(/^[[:space:]]+/, "", v); sub(/[[:space:]]+$/, "", v)
            if (v ~ /^".*"$/ || v ~ /^'\''.*'\''$/) v = substr(v, 2, length(v) - 2)
            gsub(/\\"/, "\"", v)
            print v
            exit
        }
    ' "$1"
}

# 這次暫存的變更裡，既有 ADR 有沒有被刪除或改名（pre-commit 用）。
# validate_adr 比對的是已經 commit 的歷史，看不到還在暫存區的這一筆。
lock_staged() {
    local altered
    altered=$(git diff --cached --name-status -M -- "$ADR_DIR" \
        | grep -E '^[DR]' | grep -E '[0-9]{4}-[a-z0-9-]+\.md' || true)
    if [ -n "$altered" ]; then
        echo "[錯誤] 這次 commit 刪除或改名了既有的 ADR："
        echo "$altered"
        echo "  決策改了就寫一份新的 ADR，舊的把 status 改成 superseded by ADR-NNNN。"
        return 1
    fi
}

fork_point() {
    local best="" best_dist=999999 cand mb dist
    for cand in dev main origin/dev origin/main; do
        git rev-parse -q --verify "$cand" >/dev/null 2>&1 || continue
        mb=$(git merge-base "$cand" HEAD 2>/dev/null || true)
        [ -n "$mb" ] || continue
        dist=$(git rev-list --count "$mb"..HEAD 2>/dev/null || echo 999999)
        if [ "$dist" -lt "$best_dist" ]; then best="$mb"; best_dist="$dist"; fi
    done
    echo "$best"
}

validate_adr() {
    local base="${1:-}" bad=0 f name ids id val expected st

    [ -d "$ADR_DIR" ] || { echo "[錯誤] 目錄不存在：$ADR_DIR"; return 1; }
    [ -f "$README_PATH" ] || { echo "[錯誤] 索引檔不存在：$README_PATH"; return 1; }

    # 1. 已存在的 ADR 不能刪除或改名。決策改了就寫一份新的，舊的把 status 改成 superseded。
    [ -n "$base" ] || base=$(fork_point)
    if [ -n "$base" ]; then
        local altered
        altered=$(git diff --name-status -M "$base"...HEAD -- "$ADR_DIR" \
            | grep -E '^[DR]' | grep -E '[0-9]{4}-[a-z0-9-]+\.md' || true)
        if [ -n "$altered" ]; then
            echo "[錯誤] 既有的 ADR 被刪除或改名："
            echo "$altered"
            bad=1
        fi
    fi

    # 2. 檔名格式
    for f in "$ADR_DIR"/*.md; do
        [ -e "$f" ] || continue
        name=$(basename "$f")
        case "$name" in README.md|_template.md) continue ;; esac
        if [[ ! "$name" =~ ^[0-9]{4}-[a-z0-9][a-z0-9-]*\.md$ ]]; then
            echo "[錯誤] 檔名不符合 NNNN-kebab-case.md：$name"
            bad=1
        fi
    done

    # 3. 流水號從 0001 起連續、不重複
    ids=$(adr_files | sed 's|.*/\([0-9]\{4\}\)-.*|\1|')
    expected=1
    for id in $ids; do
        val=$((10#$id))
        if [ "$val" -ne "$expected" ]; then
            echo "[錯誤] ADR 流水號不連續或重複：預期 $(printf '%04d' "$expected")，實際 $id"
            bad=1
            expected=$val
        fi
        expected=$((expected + 1))
    done

    # 4. frontmatter：第一行就要是 ---，status 合法，date 是 YYYY-MM-DD，outcome 與 notes 不能空
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        if [ "$(head -n1 "$f")" != "---" ]; then
            echo "[錯誤] $f 的第一行不是 ---（frontmatter 前面不能有任何東西，包含 HTML 註解）"
            bad=1
            continue
        fi
        st=$(fm_field "$f" status)
        if [[ ! "$st" =~ ^(proposed|accepted|rejected|deprecated|superseded\ by\ ADR-[0-9]{4})$ ]]; then
            echo "[錯誤] $f 的 status 不合法：'${st}'"
            bad=1
        elif [[ "$st" == superseded* ]]; then
            local target="${st##*ADR-}"
            if [ -z "$(find "$ADR_DIR" -maxdepth 1 -name "${target}-*.md")" ]; then
                echo "[錯誤] $f 指向不存在的 ADR-${target}"
                bad=1
            fi
        fi
        if [[ ! "$(fm_field "$f" date)" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
            echo "[錯誤] $f 的 date 不是 YYYY-MM-DD"
            bad=1
        fi
        [ -n "$(fm_field "$f" outcome)" ] || { echo "[錯誤] $f 的 outcome 是空的"; bad=1; }
        [ -n "$(fm_field "$f" notes)" ] || { echo "[錯誤] $f 的 notes 是空的"; bad=1; }
    done < <(adr_files)

    return "$bad"
}

render_readme() {
    local table f name id title st outcome notes
    table=$(mktmp)
    if [ -n "$(adr_files)" ]; then
        {
            echo "| ADR | 標題 | 狀態 | 結論 | 影響與備註 |"
            echo "|---|---|---|---|---|"
        } >> "$table"
        while IFS= read -r f; do
            name=$(basename "$f")
            id="${name%%-*}"
            title=$(grep -m1 '^# ' "$f" | sed 's/^#[[:space:]]*//' || true)
            [ -n "$title" ] || title="無標題"
            st=$(fm_field "$f" status); [ -n "$st" ] || st="proposed"
            [[ "$st" =~ ^(proposed|accepted|rejected|deprecated)$ ]] && st="\`$st\`"
            outcome=$(fm_field "$f" outcome | sed 's/|/\\|/g')
            notes=$(fm_field "$f" notes | sed 's/|/\\|/g')
            echo "| [$id](./$name) | $title | $st | $outcome | $notes |" >> "$table"
        done < <(adr_files | LC_ALL=C sort -r)
    else
        echo "目前還沒有 ADR。" >> "$table"
    fi

    if ! grep -qF "$BEGIN_MARK" "$README_PATH" || ! grep -qF "$END_MARK" "$README_PATH"; then
        echo "[錯誤] $README_PATH 缺少 ${BEGIN_MARK}／$END_MARK 錨點" >&2
        return 1
    fi

    local in_dash=0 line
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" == *"$BEGIN_MARK"* ]]; then
            echo "$line"; cat "$table"; in_dash=1
        elif [[ "$line" == *"$END_MARK"* ]]; then
            in_dash=0; echo "$line"
        elif [ "$in_dash" -eq 0 ]; then
            echo "$line"
        fi
    done < "$README_PATH"
}

write_dashboard() {
    local out
    out=$(mktmp)
    render_readme > "$out"
    if cmp -s "$out" "$README_PATH"; then
        echo "ADR 看板沒有變動。"
    else
        cat "$out" > "$README_PATH"
        echo "已更新 $README_PATH 的看板。"
    fi
}

check_dashboard_fresh() {
    local out
    out=$(mktmp)
    render_readme > "$out"
    if ! cmp -s "$out" "$README_PATH"; then
        echo "[錯誤] $README_PATH 的看板不是最新的。跑 bash scripts/docs-governance-adr.sh dashboard 後一起 commit。"
        diff -u "$README_PATH" "$out" | head -40 || true
        return 1
    fi
    echo "[通過] ADR 看板是最新的。"
}

main() {
    case "${1:-all}" in
        validate)
            validate_adr "${2:-}" || { echo "[未通過] ADR 檢查"; exit 1; }
            echo "[通過] ADR 檢查"
            ;;
        dashboard)
            write_dashboard
            ;;
        check)
            local bad=0
            validate_adr "${2:-}" || bad=1
            check_dashboard_fresh || bad=1
            [ "$bad" = 0 ] && echo "[通過] ADR 檢查"
            exit "$bad"
            ;;
        all)
            lock_staged || exit 1
            validate_adr || { echo "[未通過] ADR 檢查，看板沒有重產。"; exit 1; }
            write_dashboard
            ;;
        -h|--help)
            sed -n '2,11p' "$0"
            ;;
        *)
            echo "未知的子命令：$1（可用：validate／dashboard／check）" >&2
            exit 2
            ;;
    esac
}

main "$@"
