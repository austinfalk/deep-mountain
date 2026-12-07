#!/bin/sh
# The lines of a PR body a merge decision rests on, word for word: its
# "## Tradeoffs" section, then every line anywhere in the body that says
# a word that starts "pending", "inferred", "not measured", "floor" or
# "provisional", in any case, outside HTML comments. Read it before deciding; it
# adds nothing of its own.
#
#     sh scripts/decision-card.sh PR     # a PR number or URL, read with gh
#     sh scripts/decision-card.sh -      # a body on stdin
set -eu
[ $# -eq 1 ] || { echo "usage: sh scripts/decision-card.sh PR|-" >&2; exit 2; }
if [ "$1" = - ]; then
	body=$(cat)
else
	body=$(gh pr view "$1" --json body -q .body)
fi
# HTML comments, such as the PR template's, are not part of the body anyone reads; a comment opener or a
# "## " line inside a code block is text.
read=$(printf '%s\n' "$body" | tr -d '\r' | awk '
/^[[:space:]]*(```|~~~)/ && !c { fence = !fence; print; next }
fence { print; next }
{
	line = $0
	if (c) { if (i = index(line, "-->")) { line = substr(line, i + 3); c = 0 } else next }
	while (i = index(line, "<!--")) {
		rest = substr(line, i + 4)
		if (j = index(rest, "-->")) line = substr(line, 1, i - 1) substr(rest, j + 3)
		else { line = substr(line, 1, i - 1); c = 1 }
	}
	print line
}')
printf '%s\n' "$read" | awk '
/^[[:space:]]*(```|~~~)/ { fence = !fence }
/^## / && !fence { t = ($0 ~ /^## Tradeoffs([[:space:]:]|$)/) }
t { print; shown = 1 }
END { if (!shown) print "(no \"## Tradeoffs\" section)" }'
echo
echo "## Caveats"
printf '%s\n' "$read" | grep -v -E '^[[:space:]]*$' \
	| grep -i -E '(^|[^[:alpha:]])(pending|inferred|not measured|floor|provisional)' || echo "(none)"
