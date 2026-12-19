#!/usr/bin/env bash
# Governance for docs/adr/: history is immutable, file names, contiguous numbering, required
# frontmatter fields, then regenerate the index dashboards in README.md and README.zh-TW.md.
#
# Every ADR is `NNNN-slug.md` (English) plus an optional `NNNN-slug.zh-TW.md` translation. The
# translation does not count as a separate ADR number; its status and date must equal the English file's.
#
# Usage:
#   bash scripts/docs-governance-adr.sh                  pre-commit pipeline: check + regenerate dashboards
#   bash scripts/docs-governance-adr.sh validate [<base>] check only, never write
#   bash scripts/docs-governance-adr.sh dashboard         only regenerate the dashboards
#   bash scripts/docs-governance-adr.sh check [<base>]    CI: check + dashboards are fresh, never write
#
# <base> is the starting point for "was an existing ADR deleted or renamed" (CI passes the PR
# base). When omitted, the closest merge-base with local dev/main/origin/dev/origin/main is used.
set -euo pipefail

ADR_DIR="docs/adr"
README_PATH="$ADR_DIR/README.md"
README_ZH_PATH="$ADR_DIR/README.zh-TW.md"
BEGIN_MARK="<!-- BEGIN_ADR_DASHBOARD -->"
END_MARK="<!-- END_ADR_DASHBOARD -->"

# All temp files live in one directory that is removed on EXIT (mktmp is often called inside
# a subshell, where an array of paths would not be visible to the parent).
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

# English ADRs only: translations are looked up through zh_of.
adr_files() {
    find "$ADR_DIR" -maxdepth 1 -type f -name '[0-9][0-9][0-9][0-9]-*.md' ! -name '*.zh-TW.md' | LC_ALL=C sort
}

zh_adr_files() {
    find "$ADR_DIR" -maxdepth 1 -type f -name '[0-9][0-9][0-9][0-9]-*.zh-TW.md' | LC_ALL=C sort
}

zh_of() { echo "${1%.md}.zh-TW.md"; }

# Read one frontmatter field. Only a `---` block starting on the first line counts; trims
# whitespace and outer quotes and restores \" escapes. No xargs: it would treat quotes in the
# value as syntax and silently blank the field when the value contains a double quote.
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

# Were existing ADRs (either language) deleted or renamed in the staged changes (pre-commit)?
# validate_adr compares committed history and cannot see what is still in the index.
lock_staged() {
    local altered
    altered=$(git diff --cached --name-status -M -- "$ADR_DIR" \
        | grep -E '^[DR]' | grep -E '[0-9]{4}-[a-z0-9-]+(\.zh-TW)?\.md' || true)
    if [ -n "$altered" ]; then
        echo "[error] This commit deletes or renames an existing ADR:"
        echo "$altered"
        echo "  If the decision changed, write a new ADR and set the old status to superseded by ADR-NNNN."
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
    local base="${1:-}" bad=0 f name ids id val expected st en

    [ -d "$ADR_DIR" ] || { echo "[error] Directory does not exist: $ADR_DIR"; return 1; }
    [ -f "$README_PATH" ] || { echo "[error] Index file does not exist: $README_PATH"; return 1; }

    # 1. Existing ADRs cannot be deleted or renamed. If the decision changed, write a new ADR
    #    and set the old status to superseded.
    [ -n "$base" ] || base=$(fork_point)
    if [ -n "$base" ]; then
        local altered
        altered=$(git diff --name-status -M "$base"...HEAD -- "$ADR_DIR" \
            | grep -E '^[DR]' | grep -E '[0-9]{4}-[a-z0-9-]+(\.zh-TW)?\.md' || true)
        if [ -n "$altered" ]; then
            echo "[error] An existing ADR was deleted or renamed:"
            echo "$altered"
            bad=1
        fi
    fi

    # 2. File names
    for f in "$ADR_DIR"/*.md; do
        [ -e "$f" ] || continue
        name=$(basename "$f")
        case "$name" in README.md|README.zh-TW.md|_template.md) continue ;; esac
        if [[ ! "$name" =~ ^[0-9]{4}-[a-z0-9][a-z0-9-]*(\.zh-TW)?\.md$ ]]; then
            echo "[error] File name does not match NNNN-kebab-case.md or NNNN-kebab-case.zh-TW.md: $name"
            bad=1
        fi
    done

    # 3. Numbers start at 0001, are contiguous and unique (English files only)
    ids=$(adr_files | sed 's|.*/\([0-9]\{4\}\)-.*|\1|')
    expected=1
    for id in $ids; do
        val=$((10#$id))
        if [ "$val" -ne "$expected" ]; then
            echo "[error] ADR numbers are not contiguous or are duplicated: expected $(printf '%04d' "$expected"), found $id"
            bad=1
            expected=$val
        fi
        expected=$((expected + 1))
    done

    # 4. frontmatter: line 1 is ---, status is valid, date is YYYY-MM-DD, outcome and notes are not empty
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        if [ "$(head -n1 "$f")" != "---" ]; then
            echo "[error] The first line of $f is not --- (nothing may precede the frontmatter, not even an HTML comment)"
            bad=1
            continue
        fi
        st=$(fm_field "$f" status)
        if [[ ! "$st" =~ ^(proposed|accepted|rejected|deprecated|superseded\ by\ ADR-[0-9]{4})$ ]]; then
            echo "[error] The status of $f is invalid: '${st}'"
            bad=1
        elif [[ "$st" == superseded* ]]; then
            local target="${st##*ADR-}"
            if [ -z "$(find "$ADR_DIR" -maxdepth 1 -name "${target}-*.md")" ]; then
                echo "[error] $f points to ADR-${target}, which does not exist"
                bad=1
            fi
        fi
        if [[ ! "$(fm_field "$f" date)" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
            echo "[error] The date of $f is not YYYY-MM-DD"
            bad=1
        fi
        [ -n "$(fm_field "$f" outcome)" ] || { echo "[error] outcome is empty in $f"; bad=1; }
        [ -n "$(fm_field "$f" notes)" ] || { echo "[error] notes is empty in $f"; bad=1; }
    done < <(adr_files)

    # 5. Translations: an English file must exist; status and date equal the English file's;
    #    outcome and notes are translated, so they only need to be non-empty.
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        en="${f%.zh-TW.md}.md"
        if [ ! -f "$en" ]; then
            echo "[error] $f has no English counterpart $en"
            bad=1
            continue
        fi
        if [ "$(head -n1 "$f")" != "---" ]; then
            echo "[error] The first line of $f is not --- (nothing may precede the frontmatter, not even an HTML comment)"
            bad=1
            continue
        fi
        if [ "$(fm_field "$f" status)" != "$(fm_field "$en" status)" ]; then
            echo "[error] The status differs from the English file: $f"
            bad=1
        fi
        if [ "$(fm_field "$f" date)" != "$(fm_field "$en" date)" ]; then
            echo "[error] The date differs from the English file: $f"
            bad=1
        fi
        [ -n "$(fm_field "$f" outcome)" ] || { echo "[error] outcome is empty in $f"; bad=1; }
        [ -n "$(fm_field "$f" notes)" ] || { echo "[error] notes is empty in $f"; bad=1; }
    done < <(zh_adr_files)

    return "$bad"
}

# make_table <lang> <outfile>: the index table for one language. A missing translation falls
# back to the English file so that the row never links to a dead page.
make_table() {
    local lang="$1" table="$2" f src name id title st outcome notes
    if [ -n "$(adr_files)" ]; then
        {
            if [ "$lang" = zh ]; then
                echo "| ADR | 標題 | 狀態 | 結論 | 影響與備註 |"
            else
                echo "| ADR | Title | Status | Outcome | Consequences |"
            fi
            echo "|---|---|---|---|---|"
        } >> "$table"
        while IFS= read -r f; do
            src="$f"
            if [ "$lang" = zh ] && [ -f "$(zh_of "$f")" ]; then src=$(zh_of "$f"); fi
            name=$(basename "$src")
            id="${name%%-*}"
            title=$(grep -m1 '^# ' "$src" | sed 's/^#[[:space:]]*//' || true)
            [ -n "$title" ] || title="Untitled"
            st=$(fm_field "$f" status); [ -n "$st" ] || st="proposed"
            [[ "$st" =~ ^(proposed|accepted|rejected|deprecated)$ ]] && st="\`$st\`"
            outcome=$(fm_field "$src" outcome | sed 's/|/\\|/g')
            notes=$(fm_field "$src" notes | sed 's/|/\\|/g')
            echo "| [$id](./$name) | $title | $st | $outcome | $notes |" >> "$table"
        done < <(adr_files | LC_ALL=C sort -r)
    elif [ "$lang" = zh ]; then
        echo "目前還沒有 ADR。" >> "$table"
    else
        echo "No ADRs yet." >> "$table"
    fi
}

# render_readme <readme> <lang>: print the README with a fresh dashboard.
render_readme() {
    local readme="$1" table
    table=$(mktmp)
    make_table "$2" "$table"

    if ! grep -qF "$BEGIN_MARK" "$readme" || ! grep -qF "$END_MARK" "$readme"; then
        echo "[error] $readme is missing the ${BEGIN_MARK} / $END_MARK anchors" >&2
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
    done < "$readme"
}

# "path:lang" for every README that carries a dashboard. The zh-TW README is optional.
readmes() {
    echo "$README_PATH:en"
    if [ -f "$README_ZH_PATH" ]; then echo "$README_ZH_PATH:zh"; fi
}

write_dashboard() {
    local out entry readme
    for entry in $(readmes); do
        readme="${entry%:*}"
        out=$(mktmp)
        render_readme "$readme" "${entry##*:}" > "$out"
        if cmp -s "$out" "$readme"; then
            echo "ADR dashboard in $readme is unchanged."
        else
            cat "$out" > "$readme"
            echo "Updated the dashboard in $readme."
        fi
    done
}

check_dashboard_fresh() {
    local out entry readme bad=0
    for entry in $(readmes); do
        readme="${entry%:*}"
        out=$(mktmp)
        render_readme "$readme" "${entry##*:}" > "$out"
        if ! cmp -s "$out" "$readme"; then
            echo "[error] The dashboard in $readme is stale. Run bash scripts/docs-governance-adr.sh dashboard and commit the result."
            diff -u "$readme" "$out" | head -40 || true
            bad=1
        else
            echo "[pass] ADR dashboard in $readme is up to date."
        fi
    done
    return "$bad"
}

main() {
    case "${1:-all}" in
        validate)
            validate_adr "${2:-}" || { echo "[failed] ADR check"; exit 1; }
            echo "[pass] ADR check"
            ;;
        dashboard)
            write_dashboard
            ;;
        check)
            local bad=0
            validate_adr "${2:-}" || bad=1
            check_dashboard_fresh || bad=1
            [ "$bad" = 0 ] && echo "[pass] ADR check"
            exit "$bad"
            ;;
        all)
            lock_staged || exit 1
            validate_adr || { echo "[failed] ADR check, dashboards not regenerated."; exit 1; }
            write_dashboard
            ;;
        -h|--help)
            sed -n '2,14p' "$0"
            ;;
        *)
            echo "Unknown subcommand: $1 (available: validate / dashboard / check)" >&2
            exit 2
            ;;
    esac
}

main "$@"
