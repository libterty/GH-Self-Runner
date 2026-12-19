#!/usr/bin/env bash
# Governance for docs/prd/: filename lock, template comment cleanup, format validation, dashboards.
#
# PRDs are English-only (no `.zh-TW.md` twins); only README and playbook have a zh-TW page.
#
# Usage:
#   bash scripts/docs-governance-prd.sh <file...>        pre-commit pipeline (called by .githooks/pre-commit)
#   bash scripts/docs-governance-prd.sh validate <f...>  validate only, never write
#   bash scripts/docs-governance-prd.sh dashboard        only regenerate the dashboards in README.md and README.zh-TW.md
#   bash scripts/docs-governance-prd.sh lock [<base>]    filename lock only; looks at the git index when no base is given
#   bash scripts/docs-governance-prd.sh check [<base>]   CI: filename lock + validate every open PRD + English-only + fresh dashboards, never write
#
# Compatible with the bash 3.2 that ships with macOS: no associative arrays, mapfile, ${var,,}.
set -euo pipefail

PRD_DIR="docs/prd"
README_PATH="$PRD_DIR/README.md"
README_ZH_PATH="$PRD_DIR/README.zh-TW.md"
BEGIN_MARK="<!-- BEGIN_PRD_DASHBOARD -->"
END_MARK="<!-- END_PRD_DASHBOARD -->"
STATUSES="draft confirmed partially-implemented implemented withdrawn"

# All temp files live in one directory that is removed on EXIT. mktmp is often called inside a
# $(...) subshell, so an array of paths would be invisible to the parent. Do not turn this into a
# `trap ... RETURN` inside the function either: it runs after the function returns, when the
# locals are out of scope, and set -u would make the whole script exit non-zero.
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

is_meta_file() {
    case "$(basename "$1")" in README.md|README.zh-TW.md|_template.md|playbook.md|playbook.zh-TW.md) return 0 ;; esac
    return 1
}

# PRDs are English-only. Only README and playbook may have a zh-TW page.
reject_zh_tw_prds() {
    local f bad=0
    while IFS= read -r f; do
        case "$(basename "$f")" in README.zh-TW.md|playbook.zh-TW.md) continue ;; esac
        echo "[error] PRDs are English-only, remove the translation: $f"
        bad=1
    done < <(find "$PRD_DIR" -type f -name '*.zh-TW.md' | LC_ALL=C sort)
    return "$bad"
}

# ==============================================================================
# Filename lock: the file name is the PRD's primary key
# ==============================================================================
# Specs, ADRs and other PRDs point to a PRD by its file name. Renaming or deleting it raises no
# error, it just leaves dead links behind. The only move allowed is "same name into __ARCHIVED__/"
# (the archive step of align-spec): the name is unchanged, so the key is too. Archiving often
# edits the content as well (for example status -> implemented); when the edit is large, git's
# rename detection reports "delete docs/prd/<name>.md" plus "add docs/prd/__ARCHIVED__/<name>.md",
# so that D+A pair in the same change also counts as a valid archive.
# Still blocked: renames, renaming while archiving, deletes (archived ones too), moving back out
# of __ARCHIVED__/, moving out of the PRD dir, moving in from outside, and moving into a deeper
# directory under __ARCHIVED__/.
lock_filenames() {
    local base="${1:-}" changes violations
    if [ -n "$base" ]; then
        changes=$(git diff --name-status -M "$base"...HEAD)
    else
        changes=$(git diff --cached --name-status -M)
    fi

    # Two passes: first remember every added path, so END can tell whether each delete has a same-name archive.
    violations=$(printf '%s\n' "$changes" | awk -F'\t' '
        function archived_of(path,    a) {
            a = path
            sub(/^docs\/prd\//, "docs/prd/__ARCHIVED__/", a)
            return a
        }
        function is_prd(path) {
            return path ~ /^docs\/prd\/.*\.md$/ && path !~ /(_template|README|README\.zh-TW|playbook|playbook\.zh-TW)\.md$/
        }
        function is_root_prd(path) { return path ~ /^docs\/prd\/[^\/]+\.md$/ }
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
        echo "[error] A PRD file name is its primary key and cannot be renamed or deleted:"
        echo "$violations"
        echo "  To retract a PRD, set the frontmatter status to withdrawn and keep the file."
        echo "  To archive a finished PRD: git mv docs/prd/<name>.md docs/prd/__ARCHIVED__/<name>.md (same file name)."
        return 1
    fi
}

# ==============================================================================
# Strip the HTML comments left by the template (pre-commit pipeline only; edits the file and re-adds it)
# ==============================================================================
strip_comments() {
    local file="$1"
    # Do not touch a file that still has unstaged changes: git add afterwards would stage them too,
    # and a user who staged only part of it with `git add -p` would get the whole file committed.
    if ! git diff --quiet -- "$file"; then
        echo "[error] $file has unstaged changes. git add (or stash) it before committing so the hook can clean the template comments safely."
        return 1
    fi
    # perl instead of sed -i: macOS and Linux disagree on the sed -i arguments. Single-line comments only.
    perl -pi -e 's/<!--.*?-->//g' "$file"
    git add "$file"
}

# ==============================================================================
# Validate whether a PRD can be submitted
# ==============================================================================
validate_one() {
    local f="$1" bad=0 sec body placeholders filename
    [ -f "$f" ] || { echo "[error] File does not exist: $f"; return 1; }

    case "$f" in
        *.zh-TW.md)
            echo "[error] PRDs are English-only, remove the translation: $f"
            echo "[failed] $f"
            return 1
            ;;
    esac

    # Section content: blank lines, whole-line comments, and bullets that are only "label:" with
    # nothing after the colon (the template's "- Pain point:") do not count.
    for sec in "Background and goals" "Non-goals" "Requirements" "Scope of change" "Acceptance criteria"; do
        body=$(perl -Mutf8 -CSDA -ne 'BEGIN { $s = shift } if (/^## /) { $f = /\Q$s\E/ ? 1 : 0; next } next unless $f; next if /^\s*$/ || /^\s*<!--.*-->\s*$/ || /^\s*[-*]\s*[^：:]*[：:]\s*$/; print' "$sec" "$f")
        [ -n "$body" ] || { echo "  Section has no content: ${sec}"; bad=1; }
    done

    grep -qE '\|.*Given.*\|.*When.*\|.*Then.*\|' "$f" \
        || { echo "  Missing the Given-When-Then decision table"; bad=1; }

    grep -qE '^status: "?(draft|confirmed|partially-implemented|implemented|withdrawn)"?[[:space:]]*$' "$f" \
        || { echo "  The frontmatter status is missing or invalid (allowed: ${STATUSES// /, })"; bad=1; }

    grep -qE '^- \[[ x]\] .*[^[:space:]]' "$f" \
        || { echo "  Acceptance criteria has no checkbox item"; bad=1; }

    # Placeholders left by the template: `TODO:`, TBD, FIXME and YYYY-MM-DD.
    placeholders=$(perl -CSD -ne 'next if /^\s*<!--.*-->\s*$/; print "$.:$_" if /\bTODO:|\bTBD\b|\bFIXME\b|YYYY-MM-DD/' "$f")
    # shellcheck disable=SC2001  # indent multi-line output line by line, parameter expansion cannot
    [ -z "$placeholders" ] || { echo "  Template placeholder text was not cleared:"; echo "$placeholders" | sed 's/^/    /'; bad=1; }

    filename=$(basename "$f")
    if [[ ! "$filename" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9][a-z0-9-]*\.md$ ]]; then
        echo "  File name does not match YYYY-MM-DD-<kebab-case>.md: $filename"
        bad=1
    fi

    if [ "$bad" = 0 ]; then echo "[pass] $f"; else echo "[failed] $f"; fi
    return "$bad"
}

validate_files() {
    local bad=0 f
    for f in "$@"; do validate_one "$f" || bad=1; done
    return "$bad"
}

# ==============================================================================
# Dashboard: scan the top level of docs/prd/ and group by status
# ==============================================================================
status_of() {
    awk -F': ' '/^status:/{gsub(/["'\''\r]/, "", $2); sub(/[[:space:]]+$/, "", $2); print $2; exit}' "$1" || true
}

title_of() {
    awk '/^# PRD:/{sub(/^# PRD:[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$1" || true
}

# render_readme <readme> <lang>: print the README with a fresh dashboard on stdout.
# Shared by dashboard and check. The PRDs themselves are English-only, so both languages list
# the same rows; only the column headers and the empty message are translated.
render_readme() {
    local readme="$1" lang="$2" rows dash file name st dt ti target matches others
    local h_date="Date" h_title="Title" h_file="File" empty="No PRDs in progress." bad_status="Invalid status"
    if [ "$lang" = zh ]; then
        h_date="日期"; h_title="標題"; h_file="檔案"; empty="目前沒有進行中的 PRD。"; bad_status="狀態不合法"
    fi
    rows=$(mktmp)
    dash=$(mktmp)

    for file in "$PRD_DIR"/*.md; do
        [ -e "$file" ] || continue
        is_meta_file "$file" && continue
        case "$file" in *.zh-TW.md) continue ;; esac
        name=$(basename "$file")
        st=$(status_of "$file"); [ -n "$st" ] || st="unknown"
        dt=$(echo "$name" | grep -oE '^[0-9]{4}-[0-9]{2}-[0-9]{2}' || true); [ -n "$dt" ] || dt="unknown"
        ti=$(title_of "$file"); [ -n "$ti" ] || ti="Untitled"
        printf '%s\t%s\t%s\t%s\n' "$st" "$dt" "$ti" "$name" >> "$rows"
    done

    # Match the status with grep, not awk: the BSD awk shipped with macOS always evaluates
    # multibyte string comparisons as true, so every group would receive every PRD locally
    # while CI's GNU awk behaves. `|| true`: grep returns 1 on zero matches, which set -e
    # would turn into a script abort.
    for target in $STATUSES; do
        matches=$(grep "^${target}$(printf '\t')" "$rows" | sort -t"$(printf '\t')" -k2,2r -k4,4 || true)
        [ -n "$matches" ] || continue
        {
            echo "### $target"
            echo "| $h_date | $h_title | $h_file |"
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
            echo "### $bad_status"
            echo "| $h_date | $h_title | $h_file | status |"
            echo "|---|---|---|---|"
            while IFS="$(printf '\t')" read -r st dt ti name; do
                echo "| $dt | $ti | [\`$name\`](./$name) | $st |"
            done <<< "$others"
            echo
        } >> "$dash"
    fi
    [ -s "$dash" ] || echo "$empty" >> "$dash"

    # Copying verbatim when the anchors are missing would "succeed" and replace nothing, so block it first.
    if ! grep -qF "$BEGIN_MARK" "$readme" || ! grep -qF "$END_MARK" "$readme"; then
        echo "[error] $readme is missing the ${BEGIN_MARK} / $END_MARK anchors" >&2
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
            echo "PRD dashboard in $readme is unchanged."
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
            echo "[error] The dashboard in $readme is stale. Run bash scripts/docs-governance-prd.sh dashboard and commit the result."
            diff -u "$readme" "$out" | head -40 || true
            bad=1
        else
            echo "[pass] PRD dashboard in $readme is up to date."
        fi
    done
    return "$bad"
}

active_prds() {
    local file
    for file in "$PRD_DIR"/*.md; do
        [ -e "$file" ] || continue
        is_meta_file "$file" && continue
        case "$file" in *.zh-TW.md) continue ;; esac
        echo "$file"
    done
}

# ==============================================================================
main() {
    case "${1:-}" in
        validate)
            shift
            [ $# -gt 0 ] || { echo "Usage: $0 validate <prd.md...>" >&2; exit 2; }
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
            reject_zh_tw_prds || bad=1
            while IFS= read -r f; do files+=("$f"); done < <(active_prds)
            if [ ${#files[@]} -gt 0 ]; then validate_files "${files[@]}" || bad=1; fi
            check_dashboard_fresh || bad=1
            exit "$bad"
            ;;
        -h|--help)
            sed -n '2,12p' "$0"
            ;;
        *)
            lock_filenames || exit 1
            reject_zh_tw_prds || exit 1
            local f
            for f in "$@"; do
                [[ "$f" == "$PRD_DIR"/*.md ]] || continue
                [[ "$f" == "$PRD_DIR"/__ARCHIVED__/* ]] && continue
                is_meta_file "$f" && continue
                [ -f "$f" ] || continue
                strip_comments "$f"
                validate_one "$f" || { echo "[error] $f did not pass the PRD format validation."; exit 1; }
            done
            write_dashboard
            ;;
    esac
}

main "$@"
