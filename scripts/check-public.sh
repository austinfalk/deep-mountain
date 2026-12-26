#!/bin/sh
# Fail if a tracked file carries a detail that identifies the owner's machines
# or accounts. The repository is public, so docs and scripts use placeholders
# (`<machine>.<tailnet>.ts.net`, `100.64.0.0/10`, `alice@example.com`).
#
#     sh scripts/check-public.sh
#     git log --format=%B main..HEAD | sh scripts/check-public.sh --stdin
#
# Checks, in tracked text files, or with --stdin in the text it reads (commit
# messages, a PR's title and body):
#   - a home directory path, `/Users/` or `/home/` and then a name (`/Users/$VAR` is fine)
#   - a Hugging Face, OpenAI-style or GitHub token (`hf_`, `sk-`, `ghp_` and kin)
#   - a `.ts.net` name other than `<machine>.<tailnet>.ts.net`
#   - an IPv4 address in 100.64.0.0/10 other than that literal range
#   - a Tailscale IPv6 address under fd7a:115c:a1e0: other than the `::/48` range
#   - a private LAN IPv4 address (10/8, 172.16/12, 192.168/16)
#   - an email address other than `*@users.noreply.github.com`, `support@github.com` (Dependabot's sign-off),
#     `noreply@anthropic.com` and `*@example.com`. `alice@github`, Tailscale's
#     user form, has no domain and is not an email address.
#
# POSIX sh, and it sources nothing, so it also runs on Linux.
set -u
# Byte-wise: in a UTF-8 locale grep misses a match on a line with an invalid byte.
export LC_ALL=C
cd "$(git rev-parse --show-toplevel)" || exit 1

out=$(mktemp) || exit 1
text=$(mktemp) || exit 1
trap 'rm -f "$out" "$text"' EXIT

# search GREP-FLAGS... -e PATTERN: `file:line:match` lines, from the tracked
# files or, with --stdin, from the text read.
if [ "${1:-}" = --stdin ]; then
	cat >"$text"
	search() { grep -a -n -o "$@" "$text" | sed 's/^/stdin:/'; }
	what="the text read"
else
	search() { git grep -I -n -o "$@"; }
	what="$(git ls-files | wc -l | tr -d ' ') tracked files"
fi

# Reads `file:line:match` lines and appends `FAIL file:line: label match`.
add() {
	awk -F: -v label="$1" '{
		tok = $0
		sub(/^[^:]*:[^:]*:/, "", tok)
		printf "FAIL %s:%s: %s %s\n", $1, $2, label, tok
	}' >>"$out"
}

# One immutable prompt uses a synthetic home. Exempt only that match on that line.
search -E -e '/(Users|home)/[A-Za-z0-9][A-Za-z0-9._-]*' \
	| grep -v -E '^recipes/inkling-2-mini/bench/frozen/754d87d/scripts/test-variant\.sh\.txt:6:/home[/]someone$' \
	| add "home directory path"

# Hugging Face and OpenAI-style token shapes (as a public recipe kit's validator
# rejects them) and GitHub's token prefixes. Only the prefix is printed, never the
# token. check-recipe.py scans for the same shapes.
search -E -e '(^|[^A-Za-z0-9_-])(hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{20,}|sk-(proj|ant|svcacct|admin)-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})' \
	| sed -E 's/^([^:]*:[^:]*:).*(hf_|sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]*$/\1\2.../' | add "token"

search -i -E -e '[A-Za-z0-9<>._-]+\.ts\.net' \
	| grep -v ':<machine>\.<tailnet>\.ts\.net$' | add "tailnet name"

# Every dotted quad, optionally with a prefix length, classified by awk.
ipv4=$(search -E -e '[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(/[0-9]{1,2})?')
printf '%s\n' "$ipv4" | awk -F: '
	{
		n = split($3, p, /[.\/]/)
		if (n < 4 || p[1] > 255 || p[2] > 255 || p[3] > 255 || p[4] > 255) next
		if (p[1] == 100 && p[2] >= 64 && p[2] <= 127 && $3 != "100.64.0.0/10") print
	}' | add "tailnet IPv4 address"
printf '%s\n' "$ipv4" | awk -F: '
	{
		n = split($3, p, /[.\/]/)
		if (n < 4 || p[1] > 255 || p[2] > 255 || p[3] > 255 || p[4] > 255) next
		if (p[1] == 10 || (p[1] == 172 && p[2] >= 16 && p[2] <= 31) || (p[1] == 192 && p[2] == 168)) print
	}' | add "private LAN address"

search -i -E -e 'fd7a:115c:a1e0:[0-9a-f]{1,4}:[0-9a-f:]*' | add "tailnet IPv6 address"

search -i -E -e '[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}' \
	| grep -v -i -e '@users\.noreply\.github\.com$' -e ':noreply@anthropic\.com$' -e ':support@github\.com$' -e '@example\.com$' \
	| add "email address"

problems=$(wc -l <"$out" | tr -d ' ')
if [ "$problems" -gt 0 ]; then
	cat "$out"
	printf '\n%s problem(s). Use placeholders, such as <machine> or ~/.\n' "$problems"
	exit 1
fi
printf 'ok   %s: no identifying details\n' "$what"
