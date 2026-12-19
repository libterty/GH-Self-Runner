#!/usr/bin/env bash
# Governance for docs/spec/: check the planned tags `[planned: YYYY-MM-DD-slug]` against their
# PRDs and regenerate the dashboards in README.md and README.zh-TW.md.
#
# Usage:
#   bash scripts/docs-governance-spec.sh          pre-commit pipeline: check, strip tags of implemented PRDs, regenerate dashboards
#   bash scripts/docs-governance-spec.sh check    CI: check only, never write; fails on removable tags or stale dashboards
#
# Every page is `page.md` (English) plus an optional `page.zh-TW.md`. Both languages carry the
# exact same English tags. The tag format is matched by the regexes below; align-spec, prd-to-spec
# and docs/spec/_template.md all write this format. Change it and the dashboard and the checks
# silently stop working.
set -euo pipefail

SPEC_DIR="docs/spec"
PRD_DIR="docs/prd"
README_PATH="$SPEC_DIR/README.md"
README_ZH_PATH="$SPEC_DIR/README.zh-TW.md"
BEGIN_MARK="<!-- BEGIN_SPEC_DASHBOARD -->"
END_MARK="<!-- END_SPEC_DASHBOARD -->"
# shellcheck disable=SC2016  # the backticks are part of the tag and must match literally
TAG_RE='`\[planned: [0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\]`'

MODE="${1:-fix}"
case "$MODE" in fix|check) ;; -h|--help) sed -n '2,11p' "$0"; exit 0 ;; *) echo "Unknown mode: $MODE" >&2; exit 2 ;; esac

# All temp files live in one directory that is removed on EXIT (mktmp is often called inside
# a subshell, where an array of paths would not be visible to the parent).
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
mktmp() { mktemp "$TMPD/tmp.XXXXXX"; }

[ -d "$SPEC_DIR" ] || { echo "[error] Directory does not exist: $SPEC_DIR"; exit 1; }

# Transition list: pages (named by their English path) that still wait for a counterpart.
PENDING_LIST="docs/.i18n-pending"
is_pending() { [ -f "$PENDING_LIST" ] && grep -qxF "$1" "$PENDING_LIST"; }

ROWS=$(mktmp)
BAD=0
HEALED=()

# slugs_of <file>: the distinct, sorted tag slugs of one file.
slugs_of() {
    # shellcheck disable=SC2016  # same as above, the backticks in sed are literal
    grep -oE "$TAG_RE" "$1" | sed -E 's/`\[planned: (.*)\]`/\1/' | sort -u || true
}

# check_tags <file>: validate one page (either language). Sets PENDING to the slugs that are
# still planned, and may set BAD and append to HEALED.
check_tags() {
    local file="$1" slug prd status link malformed in_heading title
    PENDING=""

    title=$(awk '/^# /{sub(/^#[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$file" || true)
    if [ -z "$title" ]; then
        echo "[error] $file has no H1 heading."
        BAD=1
    fi

    # A mistyped tag (full-width colon, capital letter, missing backticks, the old `[待實作`
    # form) is not matched by TAG_RE, so the dashboard would say "None" without any error.
    # Find every loose `[planned` / `[待實作` and reject the ones that are not strictly valid.
    malformed=$(perl -Mutf8 -CSD -ne 'my $n = () = /\[(?:planned|待實作)/g; my $ok = () = /`\[planned: \d{4}-\d{2}-\d{2}-[a-z0-9-]+\]`/g; print "$.:$_" if $n > $ok' "$file")
    if [ -n "$malformed" ]; then
        echo "[error] $file has a malformed planned tag. The format is \`[planned: YYYY-MM-DD-slug]\` (ASCII colon and one space, lowercase slug, backticks on both sides):"
        # shellcheck disable=SC2001  # indent multi-line output line by line
        echo "$malformed" | sed 's/^/  /'
        BAD=1
    fi

    # A tag in a heading changes the heading's anchor when the tag is removed later.
    in_heading=$(grep -nE '^#{1,6} .*\[planned' "$file" || true)
    if [ -n "$in_heading" ]; then
        echo "[error] $file has a planned tag in a heading. Put it on the first line of the section body instead:"
        # shellcheck disable=SC2001
        echo "$in_heading" | sed 's/^/  /'
        BAD=1
    fi

    while IFS= read -r slug; do
        [ -n "$slug" ] || continue

        prd=""
        if [ -f "$PRD_DIR/$slug.md" ]; then
            prd="$PRD_DIR/$slug.md"
        elif [ -f "$PRD_DIR/__ARCHIVED__/$slug.md" ]; then
            prd="$PRD_DIR/__ARCHIVED__/$slug.md"
        fi
        if [ -z "$prd" ]; then
            echo "[error] A tag in $file points to a PRD that does not exist: $slug.md"
            BAD=1
            continue
        fi

        status=$(awk -F': ' '/^status:/{gsub(/["'\''\r]/, "", $2); sub(/[[:space:]]+$/, "", $2); print $2; exit}' "$prd" || true)
        case "$status" in
            withdrawn)
                echo "[error] PRD $slug is withdrawn but $file still has its tag. Delete the behavior that will not be built and the tag, then commit."
                BAD=1
                ;;
            implemented)
                if [ "$MODE" = check ]; then
                    echo "[error] PRD $slug is implemented but $file still has its tag. Run bash scripts/docs-governance-spec.sh to remove it and commit the result."
                    BAD=1
                else
                    perl -pi -e "s/ ?\`\[planned: \Q${slug}\E\]\`//g" "$file"
                    echo "Removed the tag of PRD $slug from $file (the PRD is implemented)."
                    HEALED+=("$file")
                fi
                ;;
            *)
                link="[\`$slug\`](../${prd#docs/})"
                if [ -z "$PENDING" ]; then PENDING="$link"; else PENDING="$PENDING, $link"; fi
                ;;
        esac
    done <<< "$(slugs_of "$file")"
}

while IFS= read -r file; do
    rel="${file#"$SPEC_DIR"/}"
    case "$rel" in README.md|README.zh-TW.md|_template.md|_template.zh-TW.md) continue ;; esac
    case "$rel" in
        *.zh-TW.md)
            # A translation is checked together with its English page below. Without one, its
            # tags would never be checked and it would not appear on the dashboards, except
            # during the transition: a page whose English counterpart is listed in
            # docs/.i18n-pending is checked and listed here on its own.
            if [ ! -f "${file%.zh-TW.md}.md" ]; then
                if is_pending "${file%.zh-TW.md}.md"; then
                    check_tags "$file"
                    title=$(awk '/^# /{sub(/^#[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$file" || true)
                    [ -n "$title" ] || title="Untitled"
                    [ -n "$PENDING" ] || PENDING="-"
                    printf '%s\t%s\t%s\t%s\t%s\n' "$rel" "$title" "$PENDING" "$rel" "$title" >> "$ROWS"
                else
                    echo "[error] $file has no English page ${file%.zh-TW.md}.md. Rename or delete it together with the English page."
                    BAD=1
                fi
            fi
            continue
            ;;
    esac

    en_slugs=$(slugs_of "$file")
    check_tags "$file"
    pending_en="$PENDING"
    title=$(awk '/^# /{sub(/^#[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$file" || true)
    [ -n "$title" ] || title="Untitled"
    [ -n "$pending_en" ] || pending_en="-"

    zh_file="${file%.md}.zh-TW.md"
    zh_rel="${rel%.md}.zh-TW.md"
    zh_title="$title"
    zh_link="$rel"
    if [ -f "$zh_file" ]; then
        # The tag sets of the two languages must be identical.
        if [ "$en_slugs" != "$(slugs_of "$zh_file")" ]; then
            echo "[error] The planned tag sets differ between $file and $zh_file. Both languages carry the same tags."
            BAD=1
        fi
        check_tags "$zh_file"
        zh_title=$(awk '/^# /{sub(/^#[ \t]*/, ""); gsub(/\r/, ""); print; exit}' "$zh_file" || true)
        [ -n "$zh_title" ] || zh_title="$title"
        zh_link="$zh_rel"
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$rel" "$title" "$pending_en" "$zh_link" "$zh_title" >> "$ROWS"
done < <(find "$SPEC_DIR" -type f -name '*.md' | LC_ALL=C sort)

# make_dashboard <lang> <outfile>
make_dashboard() {
    local lang="$1" out="$2" rel title pending zh_link zh_title none head1 head2 empty
    if [ "$lang" = zh ]; then
        head1="| 領域檔案 | 標題 | 施工中的 PRD |"; none="無"; empty="目前還沒有任何領域規格。"
    else
        head1="| Domain file | Title | PRDs in progress |"; none="None"; empty="No domain specs yet."
    fi
    head2="|---|---|---|"
    if [ -s "$ROWS" ]; then
        {
            echo "$head1"
            echo "$head2"
            while IFS="$(printf '\t')" read -r rel title pending zh_link zh_title; do
                [ "$pending" != "-" ] || pending="$none"
                if [ "$lang" = zh ]; then
                    echo "| [\`$zh_link\`](./$zh_link) | $zh_title | $pending |"
                else
                    echo "| [\`$rel\`](./$rel) | $title | $pending |"
                fi
            done < "$ROWS"
        } >> "$out"
    else
        echo "$empty" >> "$out"
    fi
}

# render_readme <readme> <lang>: print the README with a fresh dashboard.
render_readme() {
    local readme="$1" dash
    dash=$(mktmp)
    make_dashboard "$2" "$dash"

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

# The zh-TW README is optional: it appears when the page pair is created.
READMES=("$README_PATH:en")
[ ! -f "$README_ZH_PATH" ] || READMES+=("$README_ZH_PATH:zh")

if [ "$MODE" = check ]; then
    for entry in "${READMES[@]}"; do
        readme="${entry%:*}"
        OUT=$(mktmp)
        render_readme "$readme" "${entry##*:}" > "$OUT"
        if ! cmp -s "$OUT" "$readme"; then
            echo "[error] The dashboard in $readme is stale. Run bash scripts/docs-governance-spec.sh and commit the result."
            diff -u "$readme" "$OUT" | head -40 || true
            BAD=1
        else
            echo "[pass] Spec dashboard in $readme is up to date."
        fi
    done
    [ "$BAD" = 0 ] && echo "[pass] Spec planned-tag check."
    exit "$BAD"
fi

[ "$BAD" = 0 ] || exit 1
for entry in "${READMES[@]}"; do
    readme="${entry%:*}"
    OUT=$(mktmp)
    render_readme "$readme" "${entry##*:}" > "$OUT"
    if cmp -s "$OUT" "$readme"; then
        echo "Spec dashboard in $readme is unchanged."
    else
        cat "$OUT" > "$readme"
        echo "Updated the dashboard in $readme."
    fi
done

# Files whose tags were removed are not staged automatically: they may hold other changes
# the user did not mean to commit.
if [ ${#HEALED[@]} -gt 0 ]; then
    echo "Tags were removed from these files. Review them and git add them yourself:"
    printf '  %s\n' "${HEALED[@]}"
    exit 3
fi
