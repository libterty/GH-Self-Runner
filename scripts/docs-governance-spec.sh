#!/usr/bin/env bash
# docs/spec/ 的治理：檢查施工標籤 `[待實作: YYYY-MM-DD-slug]` 指向的 PRD，重產看板。
#
# 用法：
#   bash scripts/docs-governance-spec.sh          pre-commit 管線：檢查、自動拔掉「已實作」PRD 的標籤、重產看板
#   bash scripts/docs-governance-spec.sh check    CI 用：只檢查，不改檔；有該拔的標籤或看板過時就失敗
#
# 標籤格式固定，由下面的 grep 比對。align-spec、prd-to-spec 兩支 skill 與
# docs/spec/_template.md 都照這個格式寫；改了格式，看板與檢查會一起靜默失效。
set -euo pipefail

SPEC_DIR="docs/spec"
PRD_DIR="docs/PRD"
README_PATH="$SPEC_DIR/README.md"
BEGIN_MARK="<!-- BEGIN_SPEC_DASHBOARD -->"
END_MARK="<!-- END_SPEC_DASHBOARD -->"
# shellcheck disable=SC2016  # 反引號是標籤的一部分，要照字面比對
TAG_RE='`\[待實作: [0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\]`'

MODE="${1:-fix}"
case "$MODE" in fix|check) ;; -h|--help) sed -n '2,9p' "$0"; exit 0 ;; *) echo "未知的模式：$MODE" >&2; exit 2 ;; esac

# 暫存檔都放在同一個目錄，EXIT 時整個刪掉（mktmp 常在子 shell 裡呼叫，陣列記不到）。
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

[ -d "$SPEC_DIR" ] || { echo "[錯誤] 目錄不存在：$SPEC_DIR"; exit 1; }

ROWS=$(mktmp)
BAD=0
HEALED=()

while IFS= read -r file; do
    rel="${file#"$SPEC_DIR"/}"
    case "$rel" in README.md|_template.md) continue ;; esac

    # shellcheck disable=SC2016  # 同上，sed 的反引號是字面
    slugs=$(grep -oE "$TAG_RE" "$file" | sed -E 's/`\[待實作: (.*)\]`/\1/' | sort -u || true)

    # 格式寫錯的標籤（全形冒號、大寫、少了反引號）不會被上面的比對抓到，看板會顯示「無」而且不報錯。
    # 寬鬆地找出每個「[待實作」，凡是不符合嚴格格式的都擋下。
    malformed=$(perl -Mutf8 -CSD -ne 'my $n = () = /\[待實作/g; my $ok = () = /`\[待實作: \d{4}-\d{2}-\d{2}-[a-z0-9-]+\]`/g; print "$.:$_" if $n > $ok' "$file")
    if [ -n "$malformed" ]; then
        echo "[錯誤] $file 有格式不對的施工標籤，正確格式是 \`[待實作: YYYY-MM-DD-slug]\`（半形冒號加一個空格、slug 全小寫、前後有反引號）："
        # shellcheck disable=SC2001  # 多行輸出逐行縮排
        echo "$malformed" | sed 's/^/  /'
        BAD=1
    fi
    pending=""

    while IFS= read -r slug; do
        [ -n "$slug" ] || continue

        prd=""
        if [ -f "$PRD_DIR/$slug.md" ]; then
            prd="$PRD_DIR/$slug.md"
        elif [ -f "$PRD_DIR/__ARCHIVED__/$slug.md" ]; then
            prd="$PRD_DIR/__ARCHIVED__/$slug.md"
        fi
        if [ -z "$prd" ]; then
            echo "[錯誤] $file 的標籤指向不存在的 PRD：$slug.md"
            BAD=1
            continue
        fi

        status=$(awk -F': ' '/^status:/{gsub(/["'\''\r]/, "", $2); sub(/[[:space:]]+$/, "", $2); print $2; exit}' "$prd" || true)
        case "$status" in
            已廢止)
                echo "[錯誤] PRD $slug 已廢止，$file 還留著它的標籤。刪掉那段不會實作的行為與標籤後再 commit。"
                BAD=1
                ;;
            已實作)
                if [ "$MODE" = check ]; then
                    echo "[錯誤] PRD $slug 已實作，$file 還留著它的標籤。跑 bash scripts/docs-governance-spec.sh 拔掉後一起 commit。"
                    BAD=1
                else
                    perl -pi -e "s/ ?\`\[待實作: \Q${slug}\E\]\`//g" "$file"
                    echo "已從 $file 拔掉 PRD $slug 的標籤（PRD 已實作）。"
                    HEALED+=("$file")
                fi
                ;;
            *)
                link="[\`$slug\`](../${prd#docs/})"
                if [ -z "$pending" ]; then pending="$link"; else pending="$pending, $link"; fi
                ;;
        esac
    done <<< "$slugs"

    title=$(awk '/^# /{sub(/^#[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$file" || true)
    [ -n "$title" ] || title="無標題"
    [ -n "$pending" ] || pending="無"
    printf '%s\t%s\t%s\n' "$rel" "$title" "$pending" >> "$ROWS"
done < <(find "$SPEC_DIR" -type f -name '*.md' | LC_ALL=C sort)

render_readme() {
    local dash
    dash=$(mktmp)
    if [ -s "$ROWS" ]; then
        {
            echo "| 領域檔案 | 標題 | 施工中的 PRD |"
            echo "|---|---|---|"
            while IFS="$(printf '\t')" read -r rel title pending; do
                echo "| [\`$rel\`](./$rel) | $title | $pending |"
            done < "$ROWS"
        } >> "$dash"
    else
        echo "目前還沒有任何領域規格。" >> "$dash"
    fi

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

OUT=$(mktmp)
render_readme > "$OUT"

if [ "$MODE" = check ]; then
    if ! cmp -s "$OUT" "$README_PATH"; then
        echo "[錯誤] $README_PATH 的看板不是最新的。跑 bash scripts/docs-governance-spec.sh 後一起 commit。"
        diff -u "$README_PATH" "$OUT" | head -40 || true
        BAD=1
    else
        echo "[通過] spec 看板是最新的。"
    fi
    [ "$BAD" = 0 ] && echo "[通過] spec 施工標籤檢查。"
    exit "$BAD"
fi

[ "$BAD" = 0 ] || exit 1
if cmp -s "$OUT" "$README_PATH"; then
    echo "spec 看板沒有變動。"
else
    cat "$OUT" > "$README_PATH"
    echo "已更新 $README_PATH 的看板。"
fi

# 拔掉標籤的檔案不自動 git add：那些檔案可能還有使用者沒打算 commit 的改動。
if [ ${#HEALED[@]} -gt 0 ]; then
    echo "以下檔案的標籤被拔掉了，確認內容後自己 git add："
    printf '  %s\n' "${HEALED[@]}"
    exit 3
fi
