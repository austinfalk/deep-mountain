#!/bin/sh
# app_build.py supplies the verified engine on stdin and a private working directory.
set -eu
H=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/engine.sh
. "$H/../scripts/engine.sh"
# shellcheck source=scripts/gpu-lock.sh
. "$H/../scripts/gpu-lock.sh"

gpu_lock() {
	take_gpu_lock || die "another GPU job holds $LOCK"
	info "took $LOCK"
}

[ "$#" -eq 1 ] || die "expected a build version"
case $1 in
'' | . | .. | *[!A-Za-z0-9._+-]*) die "invalid build version" ;;
esac
src=$PWD/src
bin=$PWD/$1/mlx-serve
for path in "$src" "$PWD/$1" "$PWD/$1.staging" "$PWD/$1.log"; do
	[ ! -e "$path" ] && [ ! -L "$path" ] || die "build path already exists: $path"
done
read_engine
build_pinned
