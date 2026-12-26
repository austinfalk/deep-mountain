# shellcheck shell=sh disable=SC2034
#
# Shared by everything in scripts/. Callers set LLM_REPO first:
#
#     LLM_REPO=$(cd "$(dirname "$0")/.." && pwd)
#     . "$LLM_REPO/scripts/lib.sh"
#
# A setup script is idempotent: a second run changes nothing and says so. It
# checks its own result before it reports success.

: "${LLM_REPO:?set LLM_REPO before sourcing lib.sh}"

# The machine's setup, shared by both recipes: PATH, config.env, the user,
# output and curl_hdr. ../../serve/ installs and runs the server, and
# ../../bench/build.sh builds the engine; scripts/ makes the pack.
SERVE=$LLM_REPO/../../serve
[ -f "$SERVE/lib.sh" ] || { printf '\nERROR: %s\n' "Missing shared serve library" >&2; exit 1; }
# shellcheck source=serve/lib.sh
. "$SERVE/lib.sh"
# shellcheck source=recipes/inkling-2-mini/scripts/pins.sh
. "$LLM_REPO/scripts/pins.sh"

# Where ../../bench/build.sh checks out mlx-serve: the converter is
# upstream's, in its tests/.
MLX_SERVE_HOME=$LLM_HOME/.mlx-serve/builds
MLX_SERVE_SRC=$MLX_SERVE_HOME/src
# The release as downloaded, and the plain 8-bit pack 1-install.sh converts
# from it. Only a pack belongs under ~/.mlx-serve/models: production serves
# with --model-dir ~/.mlx-serve/served, serve/'s folder of links, but a bench
# launch points --model-dir at the pack folder itself, and then anything in it
# lists as a model. So the release and the drafter live in sibling folders,
# named for their repo.
LLM_SOURCE_DIR=$LLM_HOME/.mlx-serve/sources/${LLM_SOURCE_REPO#*/}
LLM_MODEL_ID=Inkling-2-Mini-8bit
LLM_MODEL_DIR=$LLM_HOME/.mlx-serve/models/$LLM_MODEL_ID
# The DFlash 2 draft model, as released; the pack links to it.
LLM_DRAFT_DIR=$LLM_HOME/.mlx-serve/drafters/${LLM_DRAFT_REPO#*/}
# What the pack was converted from and with: a change converts it again.
LLM_MODEL_PIN=$LLM_SOURCE_REVISION-$MLX_SERVE_COMMIT
