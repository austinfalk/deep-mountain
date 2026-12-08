#!/bin/sh
# Each source the model repo pins against its newest revision upstream, then
# mlx-serve's commits since the pinned one whose subject the model watches
# for. It reads public APIs and changes nothing, so it runs during a window.
# Run it at the start of a session, from the model repo's top level:
#
#   sh deep-mountain/bench/watch.sh
#
# The pins are the recipe's: each Hugging Face repo in weights (source,
# adapter, draft, and the pack when it is one), with how many of the files
# its manifest lists changed since the pin, and the engine's tag and commit.
# settings.json's optional watch adds what the recipe does not pin:
#
#   "watch": {"match": "fix|m1|spec",            what a commit subject must match, an awk
#                                                regular expression on its lowercase; all when absent
#             "hf": {"OWNER/NAME": "COMMIT"},    other Hugging Face repos, at a pinned commit
#             "commits": {"OWNER/NAME": "SHA"},  GitHub repos whose newest commit is pinned
#             "releases": ["OWNER/NAME"]}        GitHub repos with no pin: their latest release
#
# A line marked NEW is a candidate to measure, and ??? one that did not
# answer. Needs gh and curl.
set -u
H=$(cd "$(dirname "$0")" && pwd) || exit 1
# shellcheck source=bench/lib.sh
. "$H/lib.sh"
R=$(model_repo) || {
	echo "$NO_REPO"
	exit 1
}

# line NAME PINNED LATEST [NOTE]. Two commit hashes match on a common prefix.
line() {
	if [ -z "$3" ]; then
		state='??? '
	elif [ "$2" = "$3" ]; then
		state='    '
	else
		state='NEW '
		case $2$3 in
		*[!0-9a-f]*) ;;
		*) case $2 in "$3"*) state='    ' ;; esac; case $3 in "$2"*) state='    ' ;; esac ;;
		esac
	fi
	printf '%s%-52s pinned %-12.12s latest %-12.12s %s\n' "$state" "$1" "$2" "$3" "${4:-}"
}
hf_line() { # REPO PINNED-REVISION: the repo's current revision against the pin
	got=$(curl -fsS -m 30 "https://huggingface.co/api/models/$1" 2>/dev/null |
		python3 -c 'import json, sys; j = json.load(sys.stdin); print(j["sha"], j.get("lastModified", ""))' 2>/dev/null)
	line "$1" "$2" "${got%% *}" "${got#* }"
}
files_line() { # REPO PINNED-REVISION MANIFEST: how many of MANIFEST's files differ between the pin and main
	n=$(for rev in "$2" main; do
		curl -fsS -m 30 "https://huggingface.co/api/models/$1/revision/$rev?blobs=true" 2>/dev/null | python3 -c '
import json, sys
want = {l.split()[2] for l in open(sys.argv[1]) if l.strip() and not l.startswith("#")}
for e in json.load(sys.stdin)["siblings"]:
    if e["rfilename"] in want:
        print(e["rfilename"], (e.get("lfs") or {}).get("sha256") or e.get("blobId"))
' "$3" 2>/dev/null | sort
	done | sort | uniq -u | awk '{print $1}' | sort -u | wc -l | tr -d ' ')
	got=$(awk '!/^#/ && NF {n++} END {print n}' "$3")
	printf '%s%-52s %s of %s downloaded files changed\n' "$([ "$n" = 0 ] && echo '    ' || echo 'NEW ')" "  its files" "$n" "$got"
}
release_line() { # REPO PINNED-TAG
	line "$1 release" "$2" "$(gh release list -R "$1" -L 1 --json tagName --jq '.[0].tagName' 2>/dev/null)"
}
commit_line() { # REPO PINNED-COMMIT: the repo's newest commit against the pin
	got=$(gh api "repos/$1/commits" --jq '.[0] | "\(.sha) \(.commit.committer.date[:10])"' 2>/dev/null)
	line "$1" "$2" "${got%% *}" "${got#* }"
}
latest_line() { # REPO
	got=$(gh release list -R "$1" -L 1 --json tagName,publishedAt --jq '.[0] | "\(.tagName) \(.publishedAt[:10])"' 2>/dev/null)
	printf '    %-52s latest %s (no pin)\n' "$1" "${got:-none}"
}
since() { # REPO COMMIT MATCH: the commits on REPO's main since COMMIT whose subject matches
	echo
	echo "$1 main since ${2%"${2#????????}"}, commits that match ${3:-anything}:"
	gh api "repos/$1/compare/$2...main" \
		--jq '"\(.ahead_by) commits ahead of the pin in all", (.commits[] | "\(.sha[:8]) \(.commit.committer.date[:10]) \(.commit.message | split("\n")[0])")' |
		awk -v m="$3" 'NR == 1 || tolower($0) ~ m { print "  " $0 }'
}

# What to check, in order, as calls of the functions above.
calls=$(python3 - "$R" <<'EOF'
import json, re, shlex, sys
from pathlib import Path
repo = Path(sys.argv[1])
call = lambda *a: print(" ".join(shlex.quote(str(x)) for x in a))
try:
    recipe = json.loads((repo / "recipe.json").read_text())
    watch = json.loads((repo / recipe["bench"]["settings"]).read_text()).get("watch") or {}
    for part in ("source", "adapter", "draft", "pack"):
        w = recipe["weights"].get(part) or {}
        if "ref" in w:
            name, rev = w["ref"].split("@")
            call("hf_line", name, rev)
            call("files_line", name, rev, repo / w["manifest"])
    for name, rev in (watch.get("hf") or {}).items():
        call("hf_line", name, rev)
    engine = recipe["engine"]
    gh = re.sub(r"^https://github\.com/|\.git$", "", engine["git"])
    call("release_line", gh, engine["tag"])
    for name, sha in (watch.get("commits") or {}).items():
        call("commit_line", name, sha)
    for name in watch.get("releases") or []:
        call("latest_line", name)
    call("since", gh, engine["commit"], watch.get("match") or "")
except KeyError as x:
    sys.exit(f"{repo}: recipe.json or its bench settings have no {x}")
except (OSError, ValueError, TypeError, AttributeError) as x:
    sys.exit(f"{repo}: recipe.json or its bench settings: {x}")
EOF
) || exit 1
eval "$calls"
