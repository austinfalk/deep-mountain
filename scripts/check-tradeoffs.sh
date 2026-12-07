#!/bin/sh
# Fails unless the PR body on stdin has a "## Tradeoffs" section with text in
# it ("None" counts); HTML comments, such as the template's, do not. Also fails
# when an item of "## Verification" opens with "Pending" and Tradeoffs does not
# repeat its text after the label within one of its items, so what is still
# unmeasured shows where the change's cost is read. An item is a bullet, a numbered or task-list item, or
# a line, in any case and emphasis; its indented sub-bullets are part of it.
#
#     printf '%s\n' "$PR_BODY" | sh scripts/check-tradeoffs.sh
awk '
function squash(s) { gsub(/[[:space:]]+/, " ", s); sub(/^ /, "", s); sub(/ $/, "", s); return s }
function close_item() {
	if (open) { pending[++np] = squash(item); if (pending[np] == "") empty = 1 }
	open = 0; item = ""
}
# The text of a Pending item opening this line, or "" with open unset when the line opens none.
function opener(line,    low, p, after) {
	low = tolower(line)
	if (!match(low, /^[[:space:]]*([-*+]|[0-9]+[.)])?[[:space:]]*(\[[ x]\][[:space:]]*)?[*_]*pending/)) return ""
	p = RSTART + RLENGTH
	if (substr(low, p, 1) ~ /[a-z0-9]/) return ""
	after = substr(line, p)
	sub(/^[*_]*[[:space:]]*:?[[:space:]]*[*_]*[[:space:]]*:?/, "", after)
	open = 1
	return after
}
{ sub(/\r$/, "") }
/^[[:space:]]*(```|~~~)/ { fence = !fence; next }
# A section is a ## heading; a deeper heading named Verification alone is one too. Any other deeper heading
# (such as "### Verification notes") stays inside its section.
!fence && (/^## / || tolower($0) ~ /^###+[[:space:]]+verification[[:space:]]*:?[[:space:]]*$/) {
	close_item(); t = 0; v = 0; para = 1
	if ($0 ~ /^## Tradeoffs([[:space:]:]|$)/) { t = 1; found = 1; sub(/^## Tradeoffs[[:space:]:]*/, ""); if ($0 ~ /[^[:space:]]/) text = 1; ti = 1; trade[ti] = $0; next }
	if (tolower($0) ~ /^## verification([[:space:]:]|$)/ || tolower($0) ~ /^###+[[:space:]]+verification[[:space:]]*:?[[:space:]]*$/) { v = 1; next }
}
{
	line = $0
	# A comment opener inside a code block opens no comment; the text of the block still counts as Tradeoffs text.
	if (fence) { if (t && line ~ /[^[:space:]]/) text = 1; next }
	if (c) { if (i = index(line, "-->")) { line = substr(line, i + 3); c = 0 } else line = "" }
	while (i = index(line, "<!--")) {
		rest = substr(line, i + 4)
		if (j = index(rest, "-->")) line = substr(line, 1, i - 1) substr(rest, j + 3)
		else { line = substr(line, 1, i - 1); c = 1 }
	}
}
v && !fence {
	blank = line ~ /^[[:space:]]*$/
	bullet = line ~ /^[[:space:]]*([-*+]|[0-9]+[.)])[[:space:]]/
	# A blank line ends an item once it has text; a new top-level bullet always does.
	if (blank && squash(item) != "" || line ~ /^([-*+]|[0-9]+[.)])[[:space:]]/) close_item()
	if (open) { sub(/^[[:space:]]*([-*+]|[0-9]+[.)])[[:space:]]+/, "", line); item = item " " line }
	# A bare line opens an item where a paragraph starts, or mid-paragraph when its label has a colon ("Pending:"),
	# which wrapped prose ("pending review elsewhere.") does not.
	else if (bullet || para || tolower(line) ~ /^[[:space:]]*[*_]*pending[*_]*[[:space:]]*:/) item = " " opener(line)
	para = blank
}
t && line ~ /[^[:space:]]/ { text = 1 }
# A Tradeoffs item ends at a blank line or a new top-level bullet; a wrapped or indented line joins it.
t && (line ~ /^[[:space:]]*$/ || line ~ /^([-*+]|[0-9]+[.)])[[:space:]]/) { ti++ }
t { trade[ti] = trade[ti] " " line }
END {
	close_item()
	if (!found) { print "FAIL: the PR body has no \"## Tradeoffs\" section"; exit 1 }
	if (!text) { print "FAIL: the \"## Tradeoffs\" section is empty; write what the change costs, or \"None\""; exit 1 }
	if (empty) { print "FAIL: a pending verification item has no text: write what is pending after the label"; exit 1 }
	for (k = 1; k <= np; k++) {
		ok = 0
		for (i = 1; i <= ti; i++) if (index(squash(trade[i]), pending[k])) ok = 1
		if (!ok) {
			print "FAIL: \"## Tradeoffs\" does not repeat this pending verification item: " pending[k]
			bad = 1
		}
	}
	if (bad) exit 1
	print "ok   the PR body states its tradeoffs" (np ? ", pending items included" : "")
}'
