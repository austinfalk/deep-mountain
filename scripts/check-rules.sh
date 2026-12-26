#!/bin/sh
# Guard credentials and launchd ownership in model scripts.
# POSIX sh, and it sources nothing, so it also runs on Linux.
set -u
cd "$(git rev-parse --show-toplevel)" || exit 1

out=$(mktemp) || exit 1
trap 'rm -f "$out"' EXIT

fail() { printf 'FAIL %s\n' "$1" >>"$out"; }

# code FLAGS... -e PATTERN -- PATHS: `file:line:text` matches outside comment
# lines and outside this file, whose comments and patterns name what it bans.
code() { git grep -n -I "$@" ':!scripts/check-rules.sh' | grep -v -E '^[^:]+:[0-9]+:[[:space:]]*#'; }

code -e 'Authorization' -- 'recipes/*.sh' | grep -v 'curl_hdr "Authorization' \
	| while IFS= read -r l; do fail "$l: send the header with curl_hdr"; done

# shellcheck disable=SC2016 # the pattern names shell variables, unexpanded
code -E -e '(^|[^A-Za-z0-9_])(echo|printf)[^|]*(\$KEY([^A-Za-z0-9_]|$)|\$\{KEY\}|\$\(key\)|\$\(head -1 "?\$\{?KEY_FILE)' -- 'recipes/*.sh' \
	| while IFS= read -r l; do fail "$l: prints the API key"; done
# No script here reads the key file; a redirect into it writes, not reads.
code -E -e '(^|[^A-Za-z0-9_])(cat|head|tail|less|more)[[:space:]]([^|>]*[[:space:]])?"?\$\{?KEY_FILE' -- 'recipes/*.sh' \
	| while IFS= read -r l; do fail "$l: reads the API key: serve's key() and curl_hdr read it"; done
# The Hugging Face token is read only into a curl_hdr header.
code -E -e '(cat|head|tail|less|more)[[:space:]]([^|>]*[[:space:]])?"?\$\{?HF_TOKEN_FILE' -- 'recipes/*.sh' | grep -v 'curl_hdr "Authorization' \
	| while IFS= read -r l; do fail "$l: reads the Hugging Face token outside a curl_hdr header"; done

code -E -e '(^|[;&|({!]|\$\(|(then|do|else|if|until|while)[[:space:]])[[:space:]]*(/bin/)?launchctl[[:space:]]+(bootout|bootstrap)' -- 'recipes/*/scripts/*.sh' \
	| while IFS= read -r l; do fail "$l: the server's LaunchAgent is serve's: run its install.sh"; done

if git ls-files -s -- recipes patches serve/patches | grep -Eq '^(120000|160000) '; then
	fail 'recipes and patches must contain regular files only'
fi
if [ $# -gt 0 ]; then
	python3 scripts/check-scope.py "$1" || fail 'harness PR scope'
fi
if [ -s "$out" ]; then
	cat "$out"
	exit 1
fi
echo 'ok   rules: key handling, launchd, recipe files and harness scope'
