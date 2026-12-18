#!/usr/bin/env bash
# docs/PRD/ 的治理：檔名鎖、清範本註解、格式驗證、重產看板。
#
# 用法：
#   bash scripts/docs-governance-prd.sh <file...>        pre-commit 管線（.githooks/pre-commit 呼叫）
#   bash scripts/docs-governance-prd.sh validate <f...>  只驗證，不改任何東西
#   bash scripts/docs-governance-prd.sh dashboard        只重產 docs/PRD/README.md 的看板
#   bash scripts/docs-governance-prd.sh lock [<base>]    只跑檔名鎖；沒給 base 時看 git 暫存區
#   bash scripts/docs-governance-prd.sh check [<base>]   CI 用：檔名鎖＋驗證根目錄每份 PRD＋看板是否最新，不改檔
#
# 相容 macOS 內建的 bash 3.2：不用關聯陣列、mapfile、${var,,}。
set -euo pipefail

PRD_DIR="docs/PRD"
README_PATH="$PRD_DIR/README.md"
BEGIN_MARK="<!-- BEGIN_PRD_DASHBOARD -->"
END_MARK="<!-- END_PRD_DASHBOARD -->"
STATUSES="草稿 已確認 部分已實作 已實作 已廢止"

# 暫存檔都放在同一個目錄，EXIT 時整個刪掉。mktmp 常在 $(...) 子 shell 裡被呼叫，
# 用陣列記暫存檔的話父行程看不到、清不掉。也不要改成函式裡的 `trap ... RETURN`：
# 它在函式回傳之後才執行，local 變數已經不在作用域，set -u 會讓整支以非零結束。
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

is_meta_file() {
    case "$(basename "$1")" in README.md|_template.md|playbook.md) return 0 ;; esac
    return 1
}

# ==============================================================================
# 檔名鎖：檔名是 PRD 的主鍵
# ==============================================================================
# spec、ADR、其他 PRD 都用檔名指向 PRD。改名或刪除不會報錯，只會讓那些連結變成死連結。
# 唯一放行的搬法是「同名搬進 __ARCHIVED__/」（align-spec 的封存步驟），檔名沒變，主鍵就沒變。
# 封存時內容常一起改（例如 status 改成已實作），改得多時 git 的改名偵測會把它當成
# 「刪除 docs/PRD/<名>.md」加「新增 docs/PRD/__ARCHIVED__/<名>.md」兩筆，所以同一份變更裡
# 這一對 D＋A 也算合法封存。
# 仍然擋下：改名、封存時順手改名、刪除（含已封存的）、從 __ARCHIVED__/ 搬回來、搬出
# PRD 目錄、從外面搬進來、搬進 __ARCHIVED__/ 底下更深的目錄。
lock_filenames() {
    local base="${1:-}" changes violations
    if [ -n "$base" ]; then
        changes=$(git diff --name-status -M "$base"...HEAD)
    else
        changes=$(git diff --cached --name-status -M)
    fi

    # 兩輪：先記下所有新增的路徑，才能在 END 判斷每一筆刪除有沒有對應的同名封存。
    violations=$(printf '%s\n' "$changes" | awk -F'\t' '
        function archived_of(path,    a) {
            a = path
            sub(/^docs\/PRD\//, "docs/PRD/__ARCHIVED__/", a)
            return a
        }
        function is_prd(path) {
            return path ~ /^docs\/PRD\/.*\.md$/ && path !~ /(_template|README|playbook)\.md$/
        }
        function is_root_prd(path) { return path ~ /^docs\/PRD\/[^\/]+\.md$/ }
        {
            n++; st[n] = $1; src[n] = $2; dst[n] = $3; line[n] = $0
            if ($1 ~ /^A/) added[$2] = 1
        }
        END {
            for (i = 1; i <= n; i++) {
                if (st[i] ~ /^R/ && is_root_prd(src[i]) && dst[i] == archived_of(src[i])) continue
                if (st[i] ~ /^D/ && is_root_prd(src[i]) && (archived_of(src[i]) in added)) continue
                if ((st[i] ~ /^R/ && (is_prd(src[i]) || is_prd(dst[i]))) ||
                    (st[i] ~ /^D/ && is_prd(src[i])))
                    print line[i]
            }
        }
    ')

    if [ -n "$violations" ]; then
        echo "[錯誤] PRD 的檔名是主鍵，不能改名或刪除："
        echo "$violations"
        echo "  寫錯要作廢：把 frontmatter 的 status 改成「已廢止」，檔案留著。"
        echo "  開發完成要封存：git mv docs/PRD/<名>.md docs/PRD/__ARCHIVED__/<名>.md（檔名一模一樣）。"
        return 1
    fi
}

# ==============================================================================
# 清範本留下的 HTML 註解（只在 pre-commit 管線跑，會改檔並重新 git add）
# ==============================================================================
strip_comments() {
    local file="$1"
    # 檔案還有沒暫存的改動時不碰它：清完再 git add 會把那些改動一起暫存進去，
    # 使用者用 `git add -p` 只暫存一部分時就會被整檔帶進 commit。
    if ! git diff --quiet -- "$file"; then
        echo "[錯誤] $file 還有沒暫存的改動。先 git add（或 stash）再 commit，hook 才能安全地清掉範本註解。"
        return 1
    fi
    # perl 而不是 sed -i：macOS 與 Linux 的 sed -i 參數不相容。只處理單行註解。
    perl -pi -e 's/<!--.*?-->//g' "$file"
    git add "$file"
}

# ==============================================================================
# 驗證一份 PRD 可不可以送出
# ==============================================================================
validate_one() {
    local f="$1" bad=0 sec body placeholders filename
    [ -f "$f" ] || { echo "[錯誤] 檔案不存在：$f"; return 1; }

    # 區塊內容：空行、整行註解、只有「標籤：」而冒號後面沒東西的條列（範本的「- 痛點：」）都不算。
    for sec in "背景與目標" "非目標" "需求邏輯" "影響範圍" "驗收條件"; do
        body=$(perl -Mutf8 -CSDA -ne 'BEGIN { $s = shift } if (/^## /) { $f = /\Q$s\E/ ? 1 : 0; next } next unless $f; next if /^\s*$/ || /^\s*<!--.*-->\s*$/ || /^\s*[-*]\s*[^：:]*[：:]\s*$/; print' "$sec" "$f")
        [ -n "$body" ] || { echo "  區塊沒有內容：${sec}"; bad=1; }
    done

    grep -qE '\|.*Given.*\|.*When.*\|.*Then.*\|' "$f" \
        || { echo "  缺少 Given-When-Then 決策表"; bad=1; }

    grep -qE '^status: "?(草稿|已確認|部分已實作|已實作|已廢止)"?[[:space:]]*$' "$f" \
        || { echo "  frontmatter 的 status 缺少或不合法（可用：${STATUSES// /／}）"; bad=1; }

    grep -qE '^- \[[ x]\] .*[^[:space:]]' "$f" \
        || { echo "  驗收條件沒有 checkbox 項目"; bad=1; }

    # 範本的佔位字樣是含中文的 <…> 或 […]（後面不接 ( 的才算，接 ( 的是連結），以及 YYYY-MM-DD 這類字樣。
    placeholders=$(perl -CSD -ne 'next if /^\s*<!--.*-->\s*$/; print "$.:$_" if /<[^<>\n]*\p{Han}[^<>\n]*>|\[[^\]\n]*\p{Han}[^\]\n]*\](?!\()|YYYY-MM-DD|\bTODO\b|\bTBD\b|\bFIXME\b/' "$f")
    # shellcheck disable=SC2001  # 多行輸出逐行縮排，參數展開做不到
    [ -z "$placeholders" ] || { echo "  範本的佔位文字沒清掉："; echo "$placeholders" | sed 's/^/    /'; bad=1; }

    filename=$(basename "$f")
    if [[ ! "$filename" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9][a-z0-9-]*\.md$ ]]; then
        echo "  檔名不符合 YYYY-MM-DD-<kebab-case>.md：$filename"
        bad=1
    fi

    if [ "$bad" = 0 ]; then echo "[通過] $f"; else echo "[未通過] $f"; fi
    return "$bad"
}

validate_files() {
    local bad=0 f
    for f in "$@"; do validate_one "$f" || bad=1; done
    return "$bad"
}

# ==============================================================================
# 看板：掃 docs/PRD/ 根目錄，依 status 分組
# ==============================================================================
status_of() {
    awk -F': ' '/^status:/{gsub(/["'\''\r]/, "", $2); sub(/[[:space:]]+$/, "", $2); print $2; exit}' "$1" || true
}

title_of() {
    awk '/^# PRD:/{sub(/^# PRD:[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$1" || true
}

# 把新的 README 內容印到 stdout，dashboard 與 check 共用。
render_readme() {
    local rows dash file name st dt ti target matches others
    rows=$(mktmp)
    dash=$(mktmp)

    for file in "$PRD_DIR"/*.md; do
        [ -e "$file" ] || continue
        is_meta_file "$file" && continue
        name=$(basename "$file")
        st=$(status_of "$file"); [ -n "$st" ] || st="未知"
        dt=$(echo "$name" | grep -oE '^[0-9]{4}-[0-9]{2}-[0-9]{2}' || true); [ -n "$dt" ] || dt="未知"
        ti=$(title_of "$file"); [ -n "$ti" ] || ti="無標題"
        printf '%s\t%s\t%s\t%s\n' "$st" "$dt" "$ti" "$name" >> "$rows"
    done

    # 狀態比對用 grep，不用 awk：macOS 內建的 BSD awk 比較多位元組字串時恆為真，
    # 每個區塊都會收到全部 PRD，而 CI 的 GNU awk 正常，所以只有本機會壞。
    # `|| true`：零命中時 grep 回 1，在 set -e 下會中斷整支。
    for target in $STATUSES; do
        matches=$(grep "^${target}$(printf '\t')" "$rows" | sort -t"$(printf '\t')" -k2,2r -k4,4 || true)
        [ -n "$matches" ] || continue
        {
            echo "### $target"
            echo "| 日期 | 標題 | 檔案 |"
            echo "|---|---|---|"
            while IFS="$(printf '\t')" read -r _ dt ti name; do
                echo "| $dt | $ti | [\`$name\`](./$name) |"
            done <<< "$matches"
            echo
        } >> "$dash"
    done

    others=$(grep -vE "^(${STATUSES// /|})$(printf '\t')" "$rows" | sort -t"$(printf '\t')" -k2,2r -k4,4 || true)
    if [ -n "$others" ]; then
        {
            echo "### 狀態不合法"
            echo "| 日期 | 標題 | 檔案 | status |"
            echo "|---|---|---|---|"
            while IFS="$(printf '\t')" read -r st dt ti name; do
                echo "| $dt | $ti | [\`$name\`](./$name) | $st |"
            done <<< "$others"
            echo
        } >> "$dash"
    fi
    [ -s "$dash" ] || echo "目前沒有進行中的 PRD。" >> "$dash"

    # 錨點不在時原樣複製會「成功」卻什麼都沒換，所以先擋。
    if ! grep -qF "$BEGIN_MARK" "$README_PATH" || ! grep -qF "$END_MARK" "$README_PATH"; then
        echo "[錯誤] $README_PATH 缺少 ${BEGIN_MARK}／$END_MARK 錨點" >&2
        return 1
    fi

    local in_dash=0 line
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" == *"$BEGIN_MARK"* ]]; then
            echo "$line"; cat "$dash"; in_dash=1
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
        echo "PRD 看板沒有變動。"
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
        echo "[錯誤] $README_PATH 的看板不是最新的。跑 bash scripts/docs-governance-prd.sh dashboard 後一起 commit。"
        diff -u "$README_PATH" "$out" | head -40 || true
        return 1
    fi
    echo "[通過] PRD 看板是最新的。"
}

active_prds() {
    local file
    for file in "$PRD_DIR"/*.md; do
        [ -e "$file" ] || continue
        is_meta_file "$file" && continue
        echo "$file"
    done
}

# ==============================================================================
main() {
    case "${1:-}" in
        validate)
            shift
            [ $# -gt 0 ] || { echo "用法：$0 validate <prd.md...>" >&2; exit 2; }
            validate_files "$@"
            ;;
        dashboard)
            write_dashboard
            ;;
        lock)
            lock_filenames "${2:-}"
            ;;
        check)
            local bad=0 files=()
            if [ -n "${2:-}" ]; then lock_filenames "$2" || bad=1; fi
            while IFS= read -r f; do files+=("$f"); done < <(active_prds)
            if [ ${#files[@]} -gt 0 ]; then validate_files "${files[@]}" || bad=1; fi
            check_dashboard_fresh || bad=1
            exit "$bad"
            ;;
        -h|--help)
            sed -n '2,11p' "$0"
            ;;
        *)
            lock_filenames || exit 1
            local f
            for f in "$@"; do
                [[ "$f" == "$PRD_DIR"/*.md ]] || continue
                [[ "$f" == "$PRD_DIR"/__ARCHIVED__/* ]] && continue
                is_meta_file "$f" && continue
                [ -f "$f" ] || continue
                strip_comments "$f"
                validate_one "$f" || { echo "[錯誤] $f 沒有通過 PRD 格式驗證。"; exit 1; }
            done
            write_dashboard
            ;;
    esac
}

main "$@"
